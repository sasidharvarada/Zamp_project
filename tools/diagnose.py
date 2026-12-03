"""Explain every wrong and missed group on a labelled dataset: was the right candidate
generated, what vetoed it, what beat it, and with which evidence.

    python tools/diagnose.py --data DIR --answers FILE [--limit 20] [--kind wrong|missed|all]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from recon.models import Outcome  # noqa: E402
from recon.pipeline import Pipeline  # noqa: E402


def describe(ctx, cand) -> str:
    lines = "; ".join(f"{b} {ctx.bank[b].date} {ctx.bank[b].description} {ctx.bank[b].amount}" for b in cand.bank_ids)
    invs = "; ".join(f"{i} {ctx.invoices[i].customer_id} {ctx.invoices[i].number} {ctx.invoices[i].amount}"
                     f"{ctx.invoices[i].currency} due {ctx.invoices[i].due_date}" for i in cand.invoice_ids)
    return f"[{lines}] -> [{invs}]"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(HERE, "data"))
    ap.add_argument("--answers", default=os.path.join(HERE, "answers_dev.json"))
    ap.add_argument("--limit", type=int, default=15)
    ap.add_argument("--kind", default="all", choices=["wrong", "missed", "all"])
    a = ap.parse_args()
    pipe = Pipeline()
    report = pipe.run(a.data, {})
    ctx = pipe.ctx
    truth = {(frozenset(g["bank_ids"]), frozenset(g["invoice_ids"])): g["tags"]
             for g in json.load(open(a.answers))["groups"]}
    decided = {d.candidate.key: d for d in report.decisions}
    by_item = {}
    for d in report.decisions:
        for x in (*d.candidate.bank_ids, *d.candidate.invoice_ids):
            by_item[x] = d
    all_cands = {c.key: c for c in pipe.generate(ctx)}
    for c in all_cands.values():  # re-score so vetoes and evidence are visible
        pipe.assess(ctx, c)

    if a.kind in ("wrong", "all"):
        wrong = [d for d in report.decisions if d.outcome == Outcome.MATCH and d.candidate.key not in truth]
        print(f"=== WRONG matches: {len(wrong)}")
        for d in wrong[: a.limit]:
            print(f"\n{describe(ctx, d.candidate)}  p={d.candidate.probability:.3f}")
            for e in d.candidate.evidence:
                print(f"     {e.weight:+.2f} {e.rule}: {e.detail}")
            for b in d.candidate.bank_ids:
                t = next((k for k in truth if b in k[0]), None)
                print("   truth for", b, ":", sorted(t[1]) if t else "no group (not a payment / bounced)")

    if a.kind in ("missed", "all"):
        reasons = Counter()
        shown = 0
        print("\n=== MISSED (true group not matched)")
        for key, tags in truth.items():
            d = decided.get(key)
            if d and d.outcome == Outcome.MATCH:
                continue
            c = all_cands.get(key)
            if c is None:
                why = "not generated"
            elif c.vetoed:
                why = f"vetoed: {c.vetoed.split(':')[0][:60]}"
            elif d is not None:
                why = f"decided {d.outcome.value}"
            else:
                why = "lost to a rival"
            reasons[why.split(" ₹")[0]] += 1
            if shown < a.limit:
                shown += 1
                print(f"\n{tags} {why}")
                if c is not None:
                    print("   ", describe(ctx, c), f"score={c.score:.2f} p={c.probability:.3f}")
                    for e in c.evidence:
                        print(f"       {e.weight:+.2f} {e.rule}: {e.detail}")
                    rival = next((by_item[x] for x in (*c.bank_ids, *c.invoice_ids) if x in by_item), None)
                    if rival and rival.candidate.key != key:
                        print("    beaten by", describe(ctx, rival.candidate), f"score={rival.candidate.score:.2f}")
        print("\nmissed by reason:", dict(reasons.most_common()))


if __name__ == "__main__":
    main()
