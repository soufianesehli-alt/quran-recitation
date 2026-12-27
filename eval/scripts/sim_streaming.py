#!/usr/bin/env python3
"""Stage A4 (docs/CTC_PLAN.md): simulate live word following with a CTC model.

A CTC model emits one output per frame, so "live" can be done by re-running it on the audio
heard so far every `tick` seconds (pseudo-streaming, no special streaming training). For each
recitation this script replays the audio tick by tick and records:
  tick_ms      compute time of one tick (must stay well under the tick interval)
  stable_share share of ticks whose already-shown words are not changed later (no flicker:
               the words of tick t are a prefix of the final transcript's words)
  final_match  whether the last tick equals a full-audio run (sanity)
Audio longer than `max_window` seconds is processed on the last `max_window` seconds only.

Usage: python sim_streaming.py --eval <evalset> --models <models> --n 120 --out sim.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_word_models import FastConf, letters_words  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--models", type=Path, required=True)
    ap.add_argument("--n", type=int, default=120)
    ap.add_argument("--tick", type=float, default=0.5)
    ap.add_argument("--max-window", type=float, default=20.0)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()

    model = FastConf(a.models / "fastconf")
    items = [json.loads(l) for l in (a.eval / "retasy.jsonl").read_text(encoding="utf-8").splitlines()]
    items = sorted([i for i in items if i["label"] == "correct"], key=lambda i: -i["duration_s"])[: a.n]

    tick_ms, stable, finals, longest = [], [], [], 0.0
    for it in items:
        wav, _ = sf.read(a.eval / it["wav"], dtype="float32")
        longest = max(longest, len(wav) / 16000)
        step = int(a.tick * 16000)
        partials = []
        for end in range(step, len(wav) + step, step):
            end = min(end, len(wav))
            start = max(0, end - int(a.max_window * 16000))
            t0 = time.perf_counter()
            r = model.run(wav[start:end], "")
            tick_ms.append((time.perf_counter() - t0) * 1000)
            partials.append(letters_words(r["text_letters"]))
        final = letters_words(model.run(wav, "")["text_letters"])
        finals.append(partials[-1] == final)
        for p in partials[:-1]:
            shown = p[:-1]  # the last word may still be in progress: only earlier words count
            stable.append(final[: len(shown)] == shown)
    res = {
        "n_recitations": len(items),
        "tick_s": a.tick,
        "longest_recitation_s": round(longest, 1),
        "tick_ms_p50": round(float(np.percentile(tick_ms, 50)), 1),
        "tick_ms_p95": round(float(np.percentile(tick_ms, 95)), 1),
        "tick_ms_max": round(float(np.max(tick_ms)), 1),
        "stable_share": round(float(np.mean(stable)), 3) if stable else None,
        "final_matches_full_run": round(float(np.mean(finals)), 3),
    }
    print(json.dumps(res, ensure_ascii=False))
    a.out.write_text(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
