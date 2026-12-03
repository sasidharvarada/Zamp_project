"""Are the probabilities honest? Bucket every assigned group by its probability and compare
with how often it is actually right, on any labelled dataset.

    python tools/calibration.py --data DIR --answers FILE
"""

from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from recon.pipeline import Pipeline  # noqa: E402

BUCKETS = [0.0, 0.3, 0.5, 0.7, 0.8, 0.86, 0.9, 0.94, 0.97, 0.99, 1.01]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(HERE, "data"))
    ap.add_argument("--answers", default=os.path.join(HERE, "answers_dev.json"))
    a = ap.parse_args()
    truth = {(frozenset(g["bank_ids"]), frozenset(g["invoice_ids"])) for g in json.load(open(a.answers))["groups"]}
    report = Pipeline().run(a.data, {})
    rows = [(d.candidate.probability, d.candidate.key in truth) for d in report.decisions]
    print(f"{'p bucket':>14} {'groups':>7} {'right':>6} {'precision':>9}")
    for lo, hi in zip(BUCKETS, BUCKETS[1:]):
        hits = [ok for p, ok in rows if lo <= p < hi]
        if hits:
            print(f"{lo:5.2f} - {hi:4.2f}   {len(hits):7d} {sum(hits):6d} {sum(hits) / len(hits):9.3f}")


if __name__ == "__main__":
    main()
