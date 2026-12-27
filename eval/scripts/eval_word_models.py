#!/usr/bin/env python3
"""Stage A (docs/CTC_PLAN.md): compare word-level recognisers on real learner recitations.

Question answered: given a recitation and the ayah it should be, how well does each model's
score separate recitations judged `in_correct` from those judged `correct` (RetaSy), and how
many correct recitations would it wrongly flag?

Models (all run on CPU, 4 threads):
  whisper   tarteel-ai/whisper-base-ar-quran (the current app engine), with and without the
            expected text as prompt, beam 5
  fastconf  mrmuminov/quran-fastconformer-ctc-ar, ONNX int8, char CTC (Uthmani + harakat)
  ridlo     ridloabelian/quran-recitation-align-v2-onnx, ONNX int8, dual CTC (letters, harakat)

Scores per recitation (higher = more likely wrong):
  word_err  share of expected words not recognised exactly (letters only, normalised)
  diac_err  normalised edit distance on letters + short vowels
  gop       minus the per-frame log-likelihood of the expected text under the CTC model
            (forced alignment: "verify the expected ayah", the mode the app needs)

Usage:
  python eval_word_models.py --eval <evalset dir> --models <models dir> --hafs-db <hafs.sqlite>
      [--limit N] [--only whisper,fastconf,ridlo] --out results.json
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from quran_db.normalizer import normalize  # noqa: E402  (same rules as the app)

# ── Text forms ────────────────────────────────────────────────────────────────────────────

_HARAKAT = {"\u064b", "\u064c", "\u064d", "\u064e", "\u064f", "\u0650", "\u0651", "\u0652"}
_DIAC_MAP = {"\u06e1": "\u0652", "\u08f0": "\u064b", "\u08f1": "\u064c", "\u08f2": "\u064d"}


def letters_words(text: str) -> list[str]:
    return [k for k in (normalize(w) for w in text.split()) if k]


def diac_form(text: str) -> str:
    """Letters (app normaliser) + short vowels / shadda / sukun / tanween; all else dropped."""
    out = []
    for ch in text:
        ch = _DIAC_MAP.get(ch, ch)
        if ch in _HARAKAT:
            out.append(ch)
        elif ch.isspace():
            out.append(" ")
        else:
            k = normalize(ch)
            if k:
                out.append(k)
    return " ".join("".join(out).split())


def edit_distance(a, b) -> int:
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cur[j] = min(cur[j - 1] + 1, prev[j] + 1, prev[j - 1] + (a[i - 1] != b[j - 1]))
        prev = cur
    return prev[-1]


def word_error_share(expected: list[str], heard: list[str]) -> float:
    """Share of expected words without an exact match in an optimal word alignment."""
    if not expected:
        return 0.0
    n, m = len(expected), len(heard)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        dp[i][0] = i
    for j in range(m + 1):
        dp[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            dp[i][j] = min(dp[i - 1][j] + 1, dp[i][j - 1] + 1, dp[i - 1][j - 1] + (expected[i - 1] != heard[j - 1]) * 2)
    # count exact matches on the traceback
    i, j, matched = n, m, 0
    while i > 0 and j > 0:
        if dp[i][j] == dp[i - 1][j - 1] + (expected[i - 1] != heard[j - 1]) * 2:
            matched += expected[i - 1] == heard[j - 1]
            i, j = i - 1, j - 1
        elif dp[i][j] == dp[i - 1][j] + 1:
            i -= 1
        else:
            j -= 1
    return 1.0 - matched / n


# ── Expected Uthmani text from the bundled Hafs DB ────────────────────────────────────────


class HafsIndex:
    """Maps a recitation's expected text (any spelling) to Tanzil Uthmani ayah text."""

    def __init__(self, db: Path):
        con = sqlite3.connect(db)
        self.by_key: dict[str, str] = {}
        self.by_skel: dict[str, str] = {}
        for s, a in con.execute("SELECT surah, ayah FROM ayahs"):
            words = [w for (w,) in con.execute(
                "SELECT uthmani FROM words WHERE surah=? AND ayah=? ORDER BY word_index", (s, a))]
            keys = [k for (k,) in con.execute(
                "SELECT normalized FROM words WHERE surah=? AND ayah=? ORDER BY word_index", (s, a))]
            self.by_key.setdefault("".join(keys), " ".join(words))
            self.by_skel.setdefault(self.skeleton("".join(keys)), " ".join(words))

    @staticmethod
    def skeleton(key: str) -> str:
        """Consonant skeleton: imla'i and Uthmani spellings differ mostly in long vowels."""
        return "".join(c for c in key if c not in "اويء")

    def uthmani(self, text: str) -> str | None:
        key = "".join(letters_words(text))
        return self.by_key.get(key) or self.by_skel.get(self.skeleton(key))


# ── Models ────────────────────────────────────────────────────────────────────────────────


def log_softmax(x: np.ndarray) -> np.ndarray:
    m = x.max(axis=-1, keepdims=True)
    s = x - m
    return s - np.log(np.exp(s).sum(axis=-1, keepdims=True))


def ctc_loglik_per_frame(lp: np.ndarray, ids: list[int], blank: int) -> float:
    """CTC forward log-likelihood of `ids`, divided by the number of frames."""
    t_len = lp.shape[0]
    if t_len == 0 or not ids:
        return -50.0
    ext = [blank]
    for i in ids:
        ext += [i, blank]
    s_len = len(ext)
    alpha = np.full(s_len, -1e30)
    alpha[0] = lp[0, ext[0]]
    alpha[1] = lp[0, ext[1]]
    for t in range(1, t_len):
        prev = alpha
        nxt = prev.copy()
        nxt[1:] = np.logaddexp(prev[1:], prev[:-1])
        for s in range(3, s_len, 2):
            if ext[s] != ext[s - 2]:
                nxt[s] = np.logaddexp(nxt[s], prev[s - 2])
        alpha = nxt + lp[t, ext]
    return float(np.logaddexp(alpha[-1], alpha[-2]) / t_len)


class Ridlo:
    """ridloabelian/quran-recitation-align-v2-onnx. Front-end and decoding are reimplemented
    here from the model card's description (Whisper-style 80-bin log-mel, 20 ms frames, greedy
    CTC); no code downloaded with the model is executed."""

    name = "ridlo"
    _ALEF = {"\u0622": "ا", "\u0623": "ا", "\u0625": "ا", "\u0671": "ا", "\u0670": "ا",
             "\u0649": "ي", "\u0624": "و", "\u0626": "ي", "\u06e5": "و", "\u06e6": "ي",
             "\u06e1": "\u0652", "\u06cc": "ي"}

    def __init__(self, d: Path):
        import onnxruntime as ort

        self.cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
        so = ort.SessionOptions()
        so.intra_op_num_threads = 4
        self.sess = ort.InferenceSession(str(d / "onnx/quran-recitation-align-v2-int8.onnx"), so,
                                         providers=["CPUExecutionProvider"])
        self.vb, self.vh = self.cfg["vocab_base"], self.cfg["vocab_harakat"]
        self.fb = self._mel_fb()
        self.win = np.hanning(401)[:-1]

    @staticmethod
    def _hz_to_mel(f):
        f = np.asarray(f, dtype=np.float64)
        m = 3.0 * f / 200.0
        return np.where(f >= 1000.0, 15.0 + np.log(np.maximum(f, 1e-9) / 1000.0) * (27.0 / math.log(6.4)), m)

    @staticmethod
    def _mel_to_hz(m):
        m = np.asarray(m, dtype=np.float64)
        return np.where(m >= 15.0, 1000.0 * np.exp((math.log(6.4) / 27.0) * (m - 15.0)), 200.0 * m / 3.0)

    def _mel_fb(self) -> np.ndarray:
        """Slaney-scale 80-band filterbank, 0–8 kHz, n_fft 400 (as Whisper)."""
        mf = np.linspace(self._hz_to_mel(0.0), self._hz_to_mel(8000.0), 82)
        ff = self._mel_to_hz(mf)
        xf = np.linspace(0.0, 8000.0, 201)
        sl = ff[None, :] - xf[:, None]
        fb = np.maximum(0.0, np.minimum(-sl[:, :-2] / (ff[1:-1] - ff[:-2])[None, :],
                                        sl[:, 2:] / (ff[2:] - ff[1:-1])[None, :]))
        return fb * (2.0 / (ff[2:82] - ff[:80]))[None, :]

    def log_mel(self, w: np.ndarray) -> np.ndarray:
        padded = np.pad(w, (200, 200), mode="reflect")
        nf = 1 + (len(padded) - 400) // 160
        frames = np.lib.stride_tricks.as_strided(padded, (nf, 400), (padded.strides[0] * 160, padded.strides[0]))
        spec = np.fft.rfft(frames.astype(np.float64) * self.win[None, :], n=400, axis=1)
        pw = (spec.real ** 2 + spec.imag ** 2).T[:, :-1]
        ls = np.log10(np.maximum(self.fb.T @ pw, 1e-10))
        ls = np.maximum(ls, ls.max() - 8.0)
        return ((ls + 4.0) / 4.0).astype(np.float32)

    def _target(self, text: str, vocab: list[str], keep_marks: bool) -> list[int]:
        ids = {c: i for i, c in enumerate(vocab)}
        out = []
        for wi, word in enumerate(text.split()):
            if wi:
                out.append(ids[" "])
            for ch in word:
                ch = self._ALEF.get(ch, ch)
                if ch in _HARAKAT and not keep_marks:
                    continue
                if ch in ids and ids[ch] not in (0,):
                    out.append(ids[ch])
        return out

    @staticmethod
    def _greedy(logits: np.ndarray, vocab: list[str]) -> str:
        out, prev = [], -1
        for i in logits.argmax(-1):
            if i != prev and i != 0:
                out.append(vocab[i])
            prev = i
        return " ".join("".join(out).split())

    def run(self, wav: np.ndarray, expected_uthmani: str) -> dict:
        mel = self.log_mel(wav)[None]
        mask = np.ones((1, mel.shape[-1]), dtype=np.int64)
        base, har = self.sess.run(None, {"log_mel": mel, "mel_mask": mask})
        lb, lh = log_softmax(base[0]), log_softmax(har[0])
        return {
            "text_letters": self._greedy(base[0], self.vb),
            "text_diac": self._greedy(har[0], self.vh),
            "gop": -ctc_loglik_per_frame(lb, self._target(expected_uthmani, self.vb, False), 0),
            "gop_harakat": -ctc_loglik_per_frame(lh, self._target(expected_uthmani, self.vh, True), 0),
        }


class FastConf:
    name = "fastconf"

    def __init__(self, d: Path):
        import onnxruntime as ort

        so = ort.SessionOptions()
        so.intra_op_num_threads = 4
        self.sess = ort.InferenceSession(str(d / "onnx/model_int8.onnx"), so, providers=["CPUExecutionProvider"])
        self.fb = np.fromfile(d / "onnx/fb.bin", dtype=np.float32).reshape(80, 257)
        self.vocab = json.loads((d / "vocab.json").read_text(encoding="utf-8"))
        self.blank = len(self.vocab)
        self.char_id = {c: i for i, c in enumerate(self.vocab)}
        n = 400
        self.win = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(n) / (n - 1))).astype(np.float32)  # periodic=False

    def features(self, wav: np.ndarray) -> np.ndarray:
        """NeMo AudioToMelSpectrogramPreprocessor (preemph 0.97, n_fft 512, win 400, hop 160,
        power 2, log(x + 2^-24), per-feature normalisation), reimplemented in numpy."""
        x = np.append(wav[0], wav[1:] - 0.97 * wav[:-1]).astype(np.float32)
        pad = 256
        x = np.pad(x, (pad, pad))
        hop, n_fft = 160, 512
        n_frames = 1 + (len(x) - n_fft) // hop
        win = np.zeros(n_fft, dtype=np.float32)
        win[56:456] = self.win  # centred 400-sample window in a 512 FFT frame
        frames = np.lib.stride_tricks.as_strided(x, (n_frames, n_fft), (x.strides[0] * hop, x.strides[0]))
        spec = np.abs(np.fft.rfft(frames * win, n=n_fft)) ** 2
        mel = np.log(spec @ self.fb.T + 2 ** -24).T  # (80, frames)
        mean = mel.mean(axis=1, keepdims=True)
        std = mel.std(axis=1, ddof=1, keepdims=True) + 1e-5
        return ((mel - mean) / std).astype(np.float32)

    def run(self, wav: np.ndarray, expected_uthmani: str) -> dict:
        f = self.features(wav)[None]
        lp, lens = self.sess.run(None, {"features": f, "lengths": np.array([f.shape[-1]], dtype=np.int64)})
        lp = lp[0][: int(lens[0])]
        ids = lp.argmax(-1)
        out, prev = [], -1
        for i in ids:
            if i != prev and i != self.blank:
                out.append(self.vocab[i])
            prev = i
        text = "".join(out)
        target = [self.char_id[c] for c in expected_uthmani if c in self.char_id]
        return {"text_letters": text, "text_diac": text, "gop": -ctc_loglik_per_frame(lp, target, self.blank)}


class Whisper:
    def __init__(self, prompt: bool, local_dir: Path):
        import torch
        from transformers import WhisperForConditionalGeneration, WhisperProcessor

        torch.set_num_threads(4)
        # Files of tarteel-ai/whisper-base-ar-quran at the pinned revision 5c3c53fd (same as
        # tools/convert_model.py), downloaded beforehand and sha256-checked.
        self.proc = WhisperProcessor.from_pretrained(local_dir)
        self.model = WhisperForConditionalGeneration.from_pretrained(local_dir, use_safetensors=False).eval()
        self.prompt = prompt
        self.name = "whisper_prompt" if prompt else "whisper"
        self.torch = torch

    def run(self, wav: np.ndarray, expected_uthmani: str) -> dict:
        feats = self.proc(wav, sampling_rate=16000, return_tensors="pt").input_features
        kw = dict(language="ar", task="transcribe", num_beams=5, max_new_tokens=200)
        if self.prompt:
            kw["prompt_ids"] = self.torch.tensor(self.proc.get_prompt_ids(expected_uthmani))
        with self.torch.inference_mode():
            ids = self.model.generate(feats, **kw)
        text = self.proc.batch_decode(ids, skip_special_tokens=True)[0]
        if self.prompt and text.startswith(expected_uthmani):
            text = text[len(expected_uthmani):]
        return {"text_letters": text, "text_diac": text}


# ── Metrics ───────────────────────────────────────────────────────────────────────────────


def auroc(scores_pos: list[float], scores_neg: list[float]) -> float:
    """P(score of an in_correct recitation > score of a correct one), ties count half."""
    if not scores_pos or not scores_neg:
        return float("nan")
    neg = np.sort(np.asarray(scores_neg))
    total = 0.0
    for s in scores_pos:
        lo = np.searchsorted(neg, s, side="left")
        hi = np.searchsorted(neg, s, side="right")
        total += lo + 0.5 * (hi - lo)
    return total / (len(scores_pos) * len(scores_neg))


def at_false_flag_rate(scores_pos, scores_neg, max_ffr: float) -> dict:
    """Threshold flagging at most `max_ffr` of correct recitations: recall and precision."""
    neg = sorted(scores_neg)
    k = int(math.floor(max_ffr * len(neg)))
    thr = neg[len(neg) - k - 1] if k < len(neg) else -math.inf  # flag strictly above thr
    tp = sum(s > thr for s in scores_pos)
    fp = sum(s > thr for s in scores_neg)
    return {"threshold": thr, "recall_in_correct": tp / len(scores_pos),
            "precision": tp / (tp + fp) if tp + fp else float("nan"), "false_flag_rate": fp / len(scores_neg)}


def summarise(rows: list[dict], model: str) -> dict:
    out: dict = {"model": model, "n": len(rows)}
    for key in ("word_err", "diac_err", "gop", "gop_harakat"):
        pos = [r[key] for r in rows if r["label"] == "in_correct" and r.get(key) is not None]
        neg = [r[key] for r in rows if r["label"] == "correct" and r.get(key) is not None]
        if not pos:
            continue
        out[key] = {
            "auroc": round(auroc(pos, neg), 4),
            "at_ffr_5pct": {k: round(v, 4) for k, v in at_false_flag_rate(pos, neg, 0.05).items()},
            "at_ffr_10pct": {k: round(v, 4) for k, v in at_false_flag_rate(pos, neg, 0.10).items()},
        }
    correct = [r for r in rows if r["label"] == "correct"]
    out["mean_word_err_on_correct"] = round(float(np.mean([r["word_err"] for r in correct])), 4)
    out["share_correct_with_any_word_error"] = round(float(np.mean([r["word_err"] > 0 for r in correct])), 4)
    out["ms_per_clip"] = round(float(np.mean([r["ms"] for r in rows])), 1)
    out["realtime_factor"] = round(float(np.sum([r["ms"] for r in rows]) / 1000 / np.sum([r["dur"] for r in rows])), 4)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--models", type=Path, required=True)
    ap.add_argument("--hafs-db", type=Path, default=ROOT / "app/assets/quran/hafs.sqlite")
    ap.add_argument("--only", default="ridlo,fastconf,whisper,whisper_prompt")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()

    idx = HafsIndex(a.hafs_db)
    items = [json.loads(l) for l in (a.eval / "retasy.jsonl").read_text(encoding="utf-8").splitlines()]
    mapped = []
    for it in items:
        u = idx.uthmani(it["expected_text"])
        if u:
            mapped.append({**it, "uthmani": u})
    print(f"mapped {len(mapped)}/{len(items)} recitations to a Hafs ayah", flush=True)
    if a.limit:
        mapped = mapped[: a.limit]

    builders = {
        "ridlo": lambda: Ridlo(a.models / "ridlo"),
        "fastconf": lambda: FastConf(a.models / "fastconf"),
        "whisper": lambda: Whisper(prompt=False, local_dir=a.models / "tarteel"),
        "whisper_prompt": lambda: Whisper(prompt=True, local_dir=a.models / "tarteel"),
    }
    results = {"n_items": len(items), "n_mapped": len(mapped), "models": {}, "per_clip": {}}
    for name in a.only.split(","):
        model = builders[name]()
        rows = []
        for i, it in enumerate(mapped):
            wav, sr = sf.read(a.eval / it["wav"], dtype="float32")
            t0 = time.perf_counter()
            r = model.run(wav, it["uthmani"])
            ms = (time.perf_counter() - t0) * 1000
            exp_words = letters_words(it["uthmani"])
            row = {
                "id": it["id"], "label": it["label"], "dur": len(wav) / 16000, "ms": ms,
                "word_err": word_error_share(exp_words, letters_words(r["text_letters"])),
                "diac_err": edit_distance(diac_form(it["uthmani"]), diac_form(r["text_diac"]))
                / max(1, len(diac_form(it["uthmani"]))),
                "gop": r.get("gop"), "gop_harakat": r.get("gop_harakat"),
                "heard": r["text_diac"],
            }
            rows.append(row)
            if (i + 1) % 100 == 0:
                print(f"  {name}: {i + 1}/{len(mapped)}", flush=True)
        results["models"][name] = summarise(rows, name)
        results["per_clip"][name] = rows
        print(json.dumps(results["models"][name], ensure_ascii=False), flush=True)
        a.out.write_text(json.dumps(results, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
