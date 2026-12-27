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


def count_in_word(transcript: str, word_index: int, letter: str) -> int | None:
    words = transcript.split()
    if len(words) != 8:
        return None
    return words[word_index].count(letter)


class PhonemeModel:
    def __init__(self, path: Path):
        import torch
        from transformers import AutoFeatureExtractor, Wav2Vec2BertForCTC

        torch.set_num_threads(4)
        self.torch = torch
        self.fe = AutoFeatureExtractor.from_pretrained(path)
        self.model = Wav2Vec2BertForCTC.from_pretrained(path).eval()
        vocab = json.loads((path / "vocab.json").read_text(encoding="utf-8"))
        self.id2tok = {i: t for t, i in vocab.items()}
        self.blank = self.model.config.pad_token_id

    def transcribe(self, wav: np.ndarray) -> str:
        feats = self.fe(wav, sampling_rate=16000, return_tensors="pt")
        with self.torch.inference_mode():
            logits = self.model(**feats).logits[0]
        ids = logits.argmax(-1).tolist()
        out, prev = [], None
        for i in ids:
            if i != prev and i != self.blank:
                tok = self.id2tok.get(i, "")
                out.append(" " if tok in ("|", "<space>") else tok)
            prev = i
        return " ".join("".join(out).split())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True, help="evalset dir with qdat.jsonl and wav/")
    ap.add_argument("--model", type=Path, action="append", required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    items = [json.loads(l) for l in (a.eval / "qdat.jsonl").read_text(encoding="utf-8").splitlines()]

    report = {"n": len(items), "models": {}}
    for mp in a.model:
        m = PhonemeModel(mp)
        rows, t_total, dur_total = [], 0.0, 0.0
        for it in items:
            wav, _ = sf.read(a.eval / it["wav"], dtype="float32")
            t0 = time.perf_counter()
            pred = m.transcribe(wav)
            t_total += time.perf_counter() - t0
            dur_total += len(wav) / 16000
            rows.append({"id": it["id"], "pred": pred, "ref": it["phonetic_transcript"],
                         **{k: it[k] for k in RULES}})
        per_rule = {}
        for rule, (wi, letter) in RULES.items():
            pc, rc = [], []
            for r in rows:
                p = count_in_word(r["pred"], wi, letter)
                q = count_in_word(r["ref"], wi, letter)
                if p is None or q is None:
                    continue
                if rule == "qalqalah":
                    p, q = int(p > 0), int(q > 0)
                pc.append(p)
                rc.append(q)
            n = len(pc)
            exact = sum(p == q for p, q in zip(pc, rc))
            near = sum(abs(p - q) <= 1 for p, q in zip(pc, rc))
            per_rule[rule] = {
                "n_compared": n,
                "exact": round(exact / n, 3) if n else None,
                "within_1": round(near / n, 3) if n else None,
                "spearman_pred_vs_annotated": round(spearman(pc, rc), 3) if n else None,
                "annotated_counts": dict(sorted({str(v): rc.count(v) for v in set(rc)}.items())),
            }
        per = [edit_distance(r["pred"].replace(" ", ""), r["ref"].replace(" ", "")) / max(1, len(r["ref"].replace(" ", "")))
               for r in rows]
        report["models"][mp.name] = {
            "phoneme_error_rate_mean": round(float(np.mean(per)), 4),
            "share_8_words": round(sum(len(r["pred"].split()) == 8 for r in rows) / len(rows), 3),
            "realtime_factor_cpu4": round(t_total / dur_total, 3),
            "rules": per_rule,
            "examples": rows[:5],
        }
        print(json.dumps({k: v for k, v in report["models"][mp.name].items() if k != "examples"}, ensure_ascii=False), flush=True)
        a.out.write_text(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
