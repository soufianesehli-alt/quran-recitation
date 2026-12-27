#!/usr/bin/env python3
"""Stage A (docs/CTC_PLAN.md): build the evaluation manifests from public datasets.

Inputs (downloaded separately, never committed):
  <data>/retasy/*.parquet        RetaSy/quranic_audio_dataset (CC BY 4.0)
  <data>/qdat_bench/train.parquet obadx/qdat_bench (Apache-2.0)
Outputs in <out>: 16 kHz mono WAV files (git-ignored) and two manifests (JSON lines):
  retasy.jsonl  one Quran recitation judged correct / in_correct by the crowd + experts
  qdat.jsonl    one recitation of 5:109 with annotated madd / ghunnah / qalqalah lengths

RetaSy rows kept: final_label in {correct, in_correct}, Quran surahs only (the dataset also
holds the adhan, tashahhud and isti'adha, which are not Quran text). Each row keeps its
reciter_id so that any tuning split is made by reciter (docs/SPEC.md §8).
"""

import argparse
import glob
import io
import json
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import soundfile as sf

NOT_QURAN = {"Adhan", "At-Tahiyyat"}
ISTIADHA_PREFIX = "أَعُوذُ"


def to_16k_mono(raw: bytes) -> np.ndarray:
    audio, sr = sf.read(io.BytesIO(raw), dtype="float32", always_2d=True)
    audio = audio.mean(axis=1)
    if sr != 16000:
        import librosa

        audio = librosa.resample(audio, orig_sr=sr, target_sr=16000)
    return audio.astype(np.float32)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    wav_dir = a.out / "wav"
    wav_dir.mkdir(parents=True, exist_ok=True)

    n = 0
    with (a.out / "retasy.jsonl").open("w", encoding="utf-8") as f:
        for path in sorted(glob.glob(str(a.data / "retasy" / "*.parquet"))):
            table = pq.read_table(path)
            for r in table.to_pylist():
                if r["final_label"] not in ("correct", "in_correct"):
                    continue
                if r["Surah"] in NOT_QURAN or r["Aya"].startswith(ISTIADHA_PREFIX):
                    continue
                uid = Path(r["audio"]["path"]).stem
                audio = to_16k_mono(r["audio"]["bytes"])
                sf.write(wav_dir / f"retasy_{uid}.wav", audio, 16000, subtype="PCM_16")
                f.write(json.dumps({
                    "id": f"retasy_{uid}",
                    "wav": f"wav/retasy_{uid}.wav",
                    "label": r["final_label"],
                    "surah_name": r["Surah"],
                    "expected_text": r["Aya"],
                    "reciter_id": r["reciter_id"],
                    "duration_s": round(len(audio) / 16000, 2),
                }, ensure_ascii=False) + "\n")
                n += 1
    print("retasy rows:", n)

    q = pq.read_table(a.data / "qdat_bench" / "train.parquet").to_pylist()
    keys = ["qalo_alif_len", "qalo_waw_len", "laa_alif_len", "separate_madd", "noon_moshaddadah_len",
            "noon_mokhfah_len", "allam_alif_len", "madd_aared_len", "qalqalah"]
    with (a.out / "qdat.jsonl").open("w", encoding="utf-8") as f:
        for r in q:
            audio = to_16k_mono(r["audio"]["bytes"])
            sf.write(wav_dir / f"qdat_{r['id']}.wav", audio, 16000, subtype="PCM_16")
            f.write(json.dumps({
                "id": f"qdat_{r['id']}",
                "wav": f"wav/qdat_{r['id']}.wav",
                "reciter_id": r["id"],
                "gender": r["gender"],
                "age": r["age"],
                "phonetic_transcript": r["phonetic_transcript"],
                "duration_s": round(len(audio) / 16000, 2),
                **{k: r[k] for k in keys},
            }, ensure_ascii=False) + "\n")
    print("qdat rows:", len(q))


if __name__ == "__main__":
    main()
