"""Does the money add up? Each `AmountRule` is one legitimate reason a payment can differ
from the invoice total. A candidate that no rule can explain is vetoed.

Add a rule (say, a new kind of withholding) by writing a class with `name` and `fit()` and
listing it in AMOUNT_RULES; nothing else changes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..group import GroupView
from ..models import Adjustment, Candidate

EPS = 0.011  # paise rounding


@dataclass(frozen=True)
class AmountFit:
    rule: str
    weight: float
    detail: str


class AmountRule(Protocol):
    name: str

    def fit(self, g: GroupView) -> AmountFit | None: ...


def _inr(x: float) -> str:
    return f"₹{x:,.2f}"


class ExactAmount:
    name = "exact"

    def fit(self, g: GroupView) -> AmountFit | None:
        lo, hi = g.expected
        if lo == hi and abs(g.received - lo) <= EPS * len(g.lines):
            w = g.ctx.policy.weights
            if is_distinctive(lo, g.ctx.policy.tolerances.gst_rate):
                return AmountFit(self.name, w.amount_exact + w.amount_distinctive,
                                 f"received exactly {_inr(lo)} (a distinctive amount)")
            return AmountFit(self.name, w.amount_exact, f"received exactly {_inr(lo)} (a round amount)")
        return None


def is_distinctive(amount: float, gst_rate: float) -> bool:
    """Round figures recur across invoices; ₹1,62,268.88 almost never does. A figure is
    round if it, or its pre-GST value (₹88,500 = ₹75,000 + 18%), is a whole hundred."""
    def round_hundred(x: float) -> bool:
        return abs(x / 100 - round(x / 100)) < 0.00005
    return not (round_hundred(amount) or round_hundred(amount / (1 + gst_rate)))


class BankFee:
    """Each transfer may arrive up to the bank's fee short."""

    name = "bank_fee"

    def fit(self, g: GroupView) -> AmountFit | None:
        lo, hi = g.expected
        if lo != hi:
            return None
        fee = g.ctx.policy.tolerances.bank_fee_inr * len(g.lines)
        gap = lo - g.received
        if -EPS <= gap <= fee:
            return AmountFit(self.name, g.ctx.policy.weights.amount_bank_fee,
                             f"{_inr(gap)} short of {_inr(lo)}: within bank fees")
        return None


class FxConversion:
    """Foreign-currency invoices: converted at the payment date's rate (+-window), less the
    bank's spread and fee."""

    name = "fx"

    def fit(self, g: GroupView) -> AmountFit | None:
        lo, hi = g.expected
        if lo == hi:
            return None
        t = g.ctx.policy.tolerances
        floor = lo * (1 - t.fx_spread_pct) - t.bank_fee_inr * len(g.lines)
        if floor - EPS <= g.received <= hi * 1.0005 + EPS:
            return AmountFit(self.name, g.ctx.policy.weights.amount_fx,
                             f"{_inr(g.received)} within FX range {_inr(floor)}-{_inr(hi)}")
        return None


class GatewayFee:
    """Payments collected by a gateway arrive net of its commission."""

    name = "gateway_fee"

    def fit(self, g: GroupView) -> AmountFit | None:
        gateways = {f.gateway for f in g.lines if f.gateway}
        if not gateways:
            return None
        lo, hi = g.expected
        t = g.ctx.policy.tolerances
        floor = lo * (1 - t.gateway_fee_pct) * (1 - (t.fx_spread_pct if lo != hi else 0))
        if floor - EPS <= g.received <= hi + EPS:
            pct = 100 * (hi - g.received) / hi
            return AmountFit(self.name, g.ctx.policy.weights.amount_gateway,
                             f"{', '.join(sorted(gateways))} kept {pct:.2f}% (limit {100 * t.gateway_fee_pct:.1f}%)")
        return None


class ExplainedDeduction:
    """Short by exactly what the customer said it deducted (discount, TDS, credit note ...),
    in a linked email/advice or in its standing contract terms."""

    name = "explained_deduction"

    def fit(self, g: GroupView) -> AmountFit | None:
        if not g.adjustments:
            return None
        lo, hi = g.expected
        t = g.ctx.policy.tolerances
        for variant, deduction, detail in self._variants(g, g.adjustments):
            if deduction <= 0:
                continue
            tol = 1.0 * len(g.invoices) + EPS  # deductions are often rounded to the rupee
            fee = t.bank_fee_inr * len(g.lines)
            if lo - deduction - fee - tol <= g.received <= hi - deduction + tol:
                weight = g.ctx.policy.weights.amount_explained
                if variant == "standing":
                    weight -= 0.5
                return AmountFit(self.name, weight, detail)
        return None

    @staticmethod
    def _variants(g: GroupView, adjustments: list[Adjustment]):
        gst = g.ctx.policy.tolerances.gst_rate
        serials = g.serials
        stated = [a for a in adjustments if a.invoice_serial is None or a.invoice_serial in serials]
        fixed = sum(a.amount for a in stated if a.amount is not None)
        rated = [a for a in stated if a.amount is None and a.rate]

        def rated_total(pre_tax: bool | None) -> float:
            total = 0.0
            for a in rated:
                invs = [i for i in g.invoices if a.invoice_serial in (None, i.serial)]
                base = sum((g.ctx.inr_range(i, g.paid_on) or (0, 0))[0] for i in invs)
                use_pre_tax = a.on_pre_tax_base if pre_tax is None else pre_tax
                total += a.rate * (base / (1 + gst) if use_pre_tax else base)
            return total

        kinds = ", ".join(sorted({a.kind.value for a in stated}))
        standing = all(a in g.ctx.standing_adjustments.get(g.owner or "", []) for a in stated)
        label = "standing" if standing else "stated"
        yield label, fixed + rated_total(None), f"short by {_inr(fixed + rated_total(None))} {kinds} ({label})"
        if rated:
            alt = fixed + rated_total(not rated[0].on_pre_tax_base)
            yield label, alt, f"short by {_inr(alt)} {kinds} ({label}, alternate base)"


AMOUNT_RULES: list[AmountRule] = [ExactAmount(), BankFee(), FxConversion(), GatewayFee(), ExplainedDeduction()]


class AmountEvidence:
    name = "amount"

    def __init__(self, rules: list[AmountRule] | None = None):
        self.rules = rules or AMOUNT_RULES

    def assess(self, g: GroupView, cand: Candidate) -> None:
        if g.expected is None:
            cand.veto("no FX rate for the payment date")
            return
        fits = [f for rule in self.rules if (f := rule.fit(g))]
        if not fits:
            lo, hi = g.expected
            cand.veto(f"amount {_inr(g.received)} not explained by invoices worth {_inr(lo)}-{_inr(hi)}")
            return
        best = max(fits, key=lambda f: f.weight)
        cand.add(f"amount.{best.rule}", best.weight, best.detail)
