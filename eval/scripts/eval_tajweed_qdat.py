#!/usr/bin/env python3
"""Stage A3 (docs/CTC_PLAN.md): tajweed ceiling of phoneme CTC models on obadx/qdat_bench.

qdat_bench holds 159 reciters reading 5:109 (قالوا لا علم لنا إنك أنت علام الغيوب), each with
annotated lengths for the madd / ghunnah / qalqalah places of that ayah, and the matching
transcript in the Quran Phonetic Script, where length is written by repeating the letter
(e.g. لَنَااا). Phoneme models of the Muaalem family output the same script, so for each rule
we compare the repeat count in the predicted word with the count in the annotated word.

Rules (word index in the 8-word ayah, letter counted):
  qalo_alif_len 0 ا · qalo_waw_len 0 ۥ · laa_alif_len 1 ا · separate_madd 3 ا (munfasil)
  noon_moshaddadah_len 4 ن · noon_mokhfah_len 5 ں (ikhfa ghunnah) · allam_alif_len 6 ا
  madd_aared_len 7 ۥ (madd 'arid at waqf) · qalqalah 7 ڇ present

Reported per model and rule: exact agreement of the count, agreement within one, Spearman
correlation between predicted and annotated counts, and the phoneme error rate of the whole
ayah. Models are loaded with the standard transformers Wav2Vec2BertForCTC class only.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import soundfile as sf

RULES = {
    "qalo_alif_len": (0, "ا"),
    "qalo_waw_len": (0, "ۥ"),
    "laa_alif_len": (1, "ا"),
    "separate_madd": (3, "ا"),
    "noon_moshaddadah_len": (4, "ن"),
    "noon_mokhfah_len": (5, "ں"),
    "allam_alif_len": (6, "ا"),
    "madd_aared_len": (7, "ۥ"),
    "qalqalah": (7, "ڇ"),
}


def edit_distance(a, b) -> int:
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cur[j] = min(cur[j - 1] + 1, prev[j] + 1, prev[j - 1] + (a[i - 1] != b[j - 1]))
        prev = cur
    return prev[-1]


def spearman(x, y) -> float:
    x, y = np.asarray(x, float), np.asarray(y, float)
    if len(x) < 3 or x.std() == 0 or y.std() == 0:
        return float("nan")
    rx = np.argsort(np.argsort(x)).astype(float)
    ry = np.argsort(np.argsort(y)).astype(float)
    return float(np.corrcoef(rx, ry)[0, 1])


def word_spans(ref_words: list[str]) -> list[int]:
    """Word index of every character of the reference written without spaces."""
    out = []
    for wi, w in enumerate(ref_words):
        out += [wi] * len(w)
    return out


def align_to_reference(pred: str, ref: str) -> list[int]:
    """Map each predicted character to a reference character position (Levenshtein path).
    Inserted characters are attached to the previous reference position."""
    n, m = len(pred), len(ref)
    dp = np.zeros((n + 1, m + 1), dtype=np.int32)
    dp[:, 0] = np.arange(n + 1)
    dp[0, :] = np.arange(m + 1)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            dp[i, j] = min(dp[i - 1, j] + 1, dp[i, j - 1] + 1, dp[i - 1, j - 1] + (pred[i - 1] != ref[j - 1]))
    pos = [0] * n
    i, j = n, m
    while i > 0:
        if j > 0 and dp[i, j] == dp[i - 1, j - 1] + (pred[i - 1] != ref[j - 1]):
            pos[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif j > 0 and dp[i, j] == dp[i, j - 1] + 1:
            j -= 1
        else:
            pos[i - 1] = max(0, j - 1)
            i -= 1
    return pos


def rule_counts(pred: str, ref_transcript: str) -> tuple[dict, dict]:
    """Counts of each rule's letter in its word, for the reference and for the prediction
    (prediction characters are assigned to words by alignment, as the model emits no spaces)."""
    ref_words = ref_transcript.split()
    if len(ref_words) != 8:
        return {}, {}
    ref = "".join(ref_words)
    spans = word_spans(ref_words)
    pred = pred.replace(" ", "")
    pos = align_to_reference(pred, ref)
    pred_words = [""] * 8
    for ch, p in zip(pred, pos):
        pred_words[spans[p]] += ch
    rc, pc = {}, {}
    for rule, (wi, letter) in RULES.items():
        rc[rule] = ref_words[wi].count(letter)
        pc[rule] = pred_words[wi].count(letter)
    return rc, pc


class PhonemeModel:
    """Loads a w2v-BERT CTC phoneme model with the standard transformers class only. For the
    Muaalem multi-level checkpoints, the shared encoder and the `phonemes` head are loaded into
    Wav2Vec2BertForCTC (the sifat heads are not used here)."""

    def __init__(self, path: Path, feature_extractor_dir: Path):
        import torch
        from safetensors.torch import load_file
        from transformers import AutoFeatureExtractor, Wav2Vec2BertConfig, Wav2Vec2BertForCTC

        torch.set_num_threads(4)
        self.torch = torch
        self.fe = AutoFeatureExtractor.from_pretrained(feature_extractor_dir)
        cfg = json.loads((path / "config.json").read_text(encoding="utf-8"))
        vocab = json.loads((path / "vocab.json").read_text(encoding="utf-8"))["phonemes"]
        state = load_file(str(path / "model.safetensors"))
        if "level_to_lm_head.phonemes.weight" in state:
            state = {("lm_head." + k.split(".")[-1]) if k.startswith("level_to_lm_head.phonemes.") else k: v
                     for k, v in state.items() if not k.startswith("level_to_lm_head.") or ".phonemes." in k}
        keep = {k: v for k, v in cfg.items() if k not in ("architectures", "model_type", "level_to_vocab_size", "auto_map")}
        keep["vocab_size"] = len(vocab)
        config = Wav2Vec2BertConfig(**keep)
        self.model = Wav2Vec2BertForCTC(config)
        missing, unexpected = self.model.load_state_dict(state, strict=False)
        missing = [k for k in missing if "masked_spec_embed" not in k]
        if missing or unexpected:
            raise SystemExit(f"weights do not match: missing={missing[:5]} unexpected={unexpected[:5]}")
        self.model.eval()
        self.id2tok = {i: t for t, i in vocab.items()}
        self.blank = vocab.get("[PAD]", 0)

    def transcribe(self, wav: np.ndarray) -> str:
        feats = self.fe(wav, sampling_rate=16000, return_tensors="pt")
        with self.torch.inference_mode():
            logits = self.model(**feats).logits[0]
        out, prev = [], None
        for i in logits.argmax(-1).tolist():
            if i != prev and i != self.blank:
                out.append(self.id2tok.get(i, ""))
            prev = i
        return "".join(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True, help="evalset dir with qdat.jsonl and wav/")
    ap.add_argument("--model", type=Path, action="append", required=True)
    ap.add_argument("--feature-extractor", type=Path, required=True,
                    help="dir with the w2v-BERT 2.0 preprocessor_config.json")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    items = [json.loads(l) for l in (a.eval / "qdat.jsonl").read_text(encoding="utf-8").splitlines()]

    report = {"n": len(items), "models": {}}
    for mp in a.model:
        m = PhonemeModel(mp, a.feature_extractor)
        rows, t_total, dur_total = [], 0.0, 0.0
        for it in items:
            wav, _ = sf.read(a.eval / it["wav"], dtype="float32")
            t0 = time.perf_counter()
            pred = m.transcribe(wav)
            t_total += time.perf_counter() - t0
            dur_total += len(wav) / 16000
            rows.append({"id": it["id"], "pred": pred, "ref": it["phonetic_transcript"],
                         **{k: it[k] for k in RULES}})
        per_rule = {rule: ([], []) for rule in RULES}
        for r in rows:
            rc, pc = rule_counts(r["pred"], r["ref"])
            for rule in rc:
                p, q = pc[rule], rc[rule]
                if rule == "qalqalah":
                    p, q = int(p > 0), int(q > 0)
                per_rule[rule][0].append(p)
                per_rule[rule][1].append(q)
        for rule, (pc, rc) in list(per_rule.items()):
            n = len(pc)
            per_rule[rule] = {
                "n_compared": n,
                "exact": round(sum(p == q for p, q in zip(pc, rc)) / n, 3) if n else None,
                "within_1": round(sum(abs(p - q) <= 1 for p, q in zip(pc, rc)) / n, 3) if n else None,
                "spearman_pred_vs_annotated": round(spearman(pc, rc), 3) if n else None,
                "annotated_counts": dict(sorted({str(v): rc.count(v) for v in set(rc)}.items())),
            }
        per = [edit_distance(r["pred"].replace(" ", ""), r["ref"].replace(" ", "")) / max(1, len(r["ref"].replace(" ", "")))
               for r in rows]
        report["models"][mp.name] = {
            "phoneme_error_rate_mean": round(float(np.mean(per)), 4),
            "realtime_factor_cpu4": round(t_total / dur_total, 3),
            "rules": per_rule,
            "examples": rows[:5],
        }
        print(json.dumps({k: v for k, v in report["models"][mp.name].items() if k != "examples"}, ensure_ascii=False), flush=True)
        a.out.write_text(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
