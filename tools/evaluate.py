"""Score the pipeline on any dataset under several price sheets (no LLM calls).

    python tools/evaluate.py                         # dev data, the 3 extreme price sheets
    python tools/evaluate.py --data /tmp/synth --answers /tmp/synth/answers.json

Reuses run.py's scorer so the numbers match the official ones.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from run import DEFAULT_PRICES, score  # noqa: E402

from recon.pipeline import Pipeline  # noqa: E402

PRICE_SHEETS = {
    "default": {},
    "lenient": {"wrong_match": -1000, "review": -50, "llm_inr_multiplier": 30},
    "harsh": {"wrong_match": -5000, "review": -300, "llm_inr_multiplier": 300},
    "mixed": {"wrong_match": -5000, "review": -50, "llm_inr_multiplier": 100},
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(HERE, "data"))
    ap.add_argument("--answers", default=os.path.join(HERE, "answers_dev.json"))
    ap.add_argument("--misses", action="store_true")
    a = ap.parse_args()
    answers = json.load(open(a.answers))
    for name, sheet in PRICE_SHEETS.items():
        prices = {**DEFAULT_PRICES, **sheet}
        t0 = time.perf_counter()
        report = Pipeline().run(a.data, prices)
        elapsed = time.perf_counter() - t0
        s, tags, misses = score(report.result(), answers, prices, 0.0)
        print(f"{name:8s} score {s['score_pct']:6.1f}%  correct {s['correct']:4d}  wrong {s['wrong']:3d}  "
              f"review {s['review_right']}/{s['review_right'] + s['review_wrong']}  "
              f"truth {len(answers['groups'])}  {elapsed:5.1f}s  stages {report.timings}")
        if a.misses and name == "default":
            print("  per tag (matched / total, reviewed):")
            for t, (c, n, r) in sorted(tags.items()):
                print(f"    {t:18s} {c:4d} / {n:4d}  ({r})")
            for m in misses[:40]:
                print("   ", *m)


if __name__ == "__main__":
    main()
