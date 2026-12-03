"""Pick a consistent set of groups and decide match / review / skip from the price sheet.

1. Assignment: strongest candidates first; a bank line or invoice is used at most once.
2. Competition: if other feasible explanations exist for the same bank line or invoice,
   the probability is shared between them (softmax over their scores). A line with two
   equally good explanations is a coin flip, whatever its absolute score.
3. Decision: choose the outcome with the highest expected rupee value under `prices`.
"""

from __future__ import annotations

import math
from collections import defaultdict

from .models import Candidate, Decision, Outcome

DEFAULT_PRICES = {"correct_match": 500, "wrong_match": -2000, "review": -100,
                  "review_was_right_bonus": 300, "llm_inr_multiplier": 100}


def assign(candidates: list[Candidate], temperature: float = 1.0) -> list[tuple[Candidate, int]]:
    """Greedy, competition-aware assignment. Returns (candidate, number of rivals)."""
    live = sorted((c for c in candidates if c.vetoed is None), key=lambda c: -c.score)
    by_item: dict[str, list[Candidate]] = defaultdict(list)
    for c in live:
        for item in (*c.bank_ids, *c.invoice_ids):
            by_item[item].append(c)
    taken: set[str] = set()
    chosen: list[tuple[Candidate, int]] = []
    for c in live:
        items = set(c.bank_ids) | set(c.invoice_ids)
        if items & taken:
            continue
        rivals = {id(r): r for item in items for r in by_item[item]
                  if r is not c and not (set(r.bank_ids) | set(r.invoice_ids)) & taken}
        top = c.score / temperature
        mass = sum(math.exp(r.score / temperature - top) for r in rivals.values())
        c.probability = c.raw_probability() * c.survival / (1.0 + mass)
        chosen.append((c, len(rivals)))
        taken |= items
    return chosen


def expected_values(p: float, prices: dict) -> dict[Outcome, float]:
    return {
        Outcome.MATCH: p * prices["correct_match"] + (1 - p) * prices["wrong_match"],
        Outcome.REVIEW: prices["review"] + p * prices.get("review_was_right_bonus", 0),
        Outcome.SKIP: 0.0,
    }


def decide(chosen: list[tuple[Candidate, int]], prices: dict) -> list[Decision]:
    prices = {**DEFAULT_PRICES, **(prices or {})}
    out = []
    for cand, rivals in chosen:
        ev = expected_values(cand.probability, prices)
        outcome = max(ev, key=ev.get)
        out.append(Decision(cand, outcome, ev[outcome], rivals))
    return out
