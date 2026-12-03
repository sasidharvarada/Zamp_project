"""Sorted indexes that keep candidate generation O(n log n): invoices by amount and by due
date, payable bank lines by date. Generators ask narrow questions ("INR invoices worth
between X and Y", "lines in this date range") instead of scanning everything."""

from __future__ import annotations

import bisect
from datetime import date, timedelta

from ..context import Context
from ..models import BankFacts, Invoice, LineKind


class Index:
    def __init__(self, ctx: Context):
        self.ctx = ctx
        t = ctx.policy.tolerances
        self.lines: list[BankFacts] = sorted(
            (f for f in ctx.facts.values() if f.is_payment_candidate), key=lambda f: f.line.date)
        self._line_dates = [f.line.date for f in self.lines]
        self._by_due = sorted(ctx.invoices.values(), key=lambda i: i.due_date)
        self._due_dates = [i.due_date for i in self._by_due]
        inr = sorted((i for i in ctx.invoices.values() if i.currency == "INR"), key=lambda i: i.amount)
        self._inr = inr
        self._inr_amounts = [i.amount for i in inr]
        fx = []
        for inv in ctx.invoices.values():
            if inv.currency != "INR":
                approx = ctx.approx_inr(inv, inv.due_date)
                if approx is not None:
                    fx.append((approx, inv))
        fx.sort(key=lambda x: x[0])
        self._fx = [inv for _, inv in fx]
        self._fx_amounts = [a for a, _ in fx]
        standing = [self.standing_shrink(c) for c in ctx.standing_adjustments]
        self.max_standing_shrink = max(standing, default=0.0)
        self.fee = t.bank_fee_inr

    # ------------------------------------------------------------------ lines

    def lines_between(self, start: date, end: date) -> list[BankFacts]:
        lo = bisect.bisect_left(self._line_dates, start)
        hi = bisect.bisect_right(self._line_dates, end)
        return self.lines[lo:hi]

    def can_pay(self, f: BankFacts, owner: str) -> bool:
        """Could this line have come from (or on behalf of) `owner`?"""
        if f.kind == LineKind.CUSTOMER_NAMED:
            return any(self.ctx.payer_may_pay_for(p, owner) for p in f.customer_ids)
        return f.kind in (LineKind.REFERENCE_ONLY, LineKind.UNKNOWN_PARTY)

    # ------------------------------------------------------------------ invoices

    def invoices_due_between(self, start: date, end: date) -> list[Invoice]:
        lo = bisect.bisect_left(self._due_dates, start)
        hi = bisect.bisect_right(self._due_dates, end)
        return self._by_due[lo:hi]

    def invoices_worth(self, low_inr: float, high_inr: float) -> list[Invoice]:
        lo = bisect.bisect_left(self._inr_amounts, low_inr)
        hi = bisect.bisect_right(self._inr_amounts, high_inr)
        out = self._inr[lo:hi]
        lo = bisect.bisect_left(self._fx_amounts, low_inr * 0.9)
        hi = bisect.bisect_right(self._fx_amounts, high_inr * 1.1)
        return out + self._fx[lo:hi]

    # ------------------------------------------------------------------ plausibility

    def standing_shrink(self, customer_id: str) -> float:
        """Largest fraction a customer's standing deductions (e.g. TDS) can take off. An upper
        bound: the amount rules also try the rate on the full value, not only the pre-GST base."""
        return sum(a.rate for a in self.ctx.standing_adjustments.get(customer_id, []) if a.rate)

    def max_shrink(self, lines: list[BankFacts], owner: str | None) -> float:
        t = self.ctx.policy.tolerances
        shrink = t.gateway_fee_pct if any(f.gateway for f in lines) else 0.0
        shrink += t.fx_spread_pct
        shrink += self.standing_shrink(owner) if owner else self.max_standing_shrink
        return shrink

    def plausible(self, received: float, invoices: list[Invoice], lines: list[BankFacts],
                  extra_shrink: float = 0.0) -> bool:
        """Cheap pre-filter: could some amount rule possibly explain this group?"""
        on = max(f.line.date for f in lines)
        lo = hi = 0.0
        for inv in invoices:
            rng = self.ctx.inr_range(inv, on)
            if rng is None:
                return False
            lo, hi = lo + rng[0], hi + rng[1]
        t = self.ctx.policy.tolerances
        shrink = extra_shrink + self.standing_shrink(invoices[0].customer_id)
        if any(f.gateway for f in lines):
            shrink += t.gateway_fee_pct
        if lo != hi:  # the FX spread only exists when some invoice is in a foreign currency
            shrink += t.fx_spread_pct
        return lo * (1 - shrink) - self.fee * len(lines) - 2 <= received <= hi * 1.001 + 0.02

    @staticmethod
    def near(day: date, before: int, after: int) -> tuple[date, date]:
        return day - timedelta(days=before), day + timedelta(days=after)
