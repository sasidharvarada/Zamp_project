"""A read-only view of one candidate group with the derived numbers every rule needs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from functools import cached_property

from .context import Context
from .models import Adjustment, BankFacts, Candidate, Invoice, RemittanceLink


@dataclass
class GroupView:
    ctx: Context
    candidate: Candidate

    @cached_property
    def lines(self) -> list[BankFacts]:
        return [self.ctx.facts[b] for b in self.candidate.bank_ids]

    @cached_property
    def invoices(self) -> list[Invoice]:
        return [self.ctx.invoices[i] for i in self.candidate.invoice_ids]

    @cached_property
    def received(self) -> float:
        return sum(f.line.amount for f in self.lines)

    @cached_property
    def paid_on(self) -> date:
        """The date the group was fully paid: the last of its bank lines."""
        return max(f.line.date for f in self.lines)

    @cached_property
    def owners(self) -> set[str]:
        return {i.customer_id for i in self.invoices}

    @cached_property
    def owner(self) -> str | None:
        return next(iter(self.owners)) if len(self.owners) == 1 else None

    @cached_property
    def expected(self) -> tuple[float, float] | None:
        """INR the invoices are worth on the payment date(s): (low, high)."""
        lo = hi = 0.0
        for inv in self.invoices:
            rng = self.ctx.inr_range(inv, self.paid_on)
            if rng is None:
                return None
            lo, hi = lo + rng[0], hi + rng[1]
        return lo, hi

    @cached_property
    def links(self) -> list[RemittanceLink]:
        """Remittances that describe these bank lines and come from the invoices' owner
        (or from a payer known to pay on its behalf)."""
        out = []
        for f in self.lines:
            for link in self.ctx.links_for(f.line.id):
                rem = link.remittance
                payer = rem.customer_id
                if payer is None or self.owner is None:
                    continue
                if (rem.on_behalf_of or payer) == self.owner or self.ctx.payer_may_pay_for(payer, self.owner):
                    out.append(link)
        return out

    @cached_property
    def adjustments(self) -> list[Adjustment]:
        """Deductions that may explain a short payment: stated in linked remittances, or
        standing terms from the customer's contract notes."""
        adj = [a for link in self.links for a in link.remittance.adjustments]
        if self.owner:
            adj += self.ctx.standing_adjustments.get(self.owner, [])
        return adj

    @cached_property
    def serials(self) -> set[int]:
        return {i.serial for i in self.invoices if i.serial is not None}

    def lag_days(self, inv: Invoice) -> int:
        return (self.paid_on - inv.due_date).days
