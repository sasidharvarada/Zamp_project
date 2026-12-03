"""Candidate generators: each proposes possible (bank lines -> invoices) groups for one
payment pattern. They are deliberately generous; the evidence rules decide.

To support a new payment pattern, add a generator class with `name` and `generate()` and
list it in GENERATORS.
"""

from __future__ import annotations

import bisect
from collections import defaultdict
from datetime import timedelta
from itertools import combinations
from typing import Iterator, Protocol

from ..models import BankFacts, Invoice, LineKind, Remittance, SplitHint
from .index import Index

Proposal = tuple[tuple[str, ...], tuple[str, ...]]

# outer bounds on how far a due date may sit from the payment date; timing evidence scores
# anything outside the usual window, these only keep the search finite
OLDEST_DUE_DAYS = 150
EARLIEST_DUE_DAYS = 60


class Generator(Protocol):
    name: str

    def generate(self, ix: Index) -> Iterator[Proposal]: ...


def _ids(invoices: list[Invoice] | tuple[Invoice, ...]) -> tuple[str, ...]:
    return tuple(sorted(i.id for i in invoices))


class SingleInvoice:
    """One bank line pays one invoice."""

    name = "single"

    def generate(self, ix: Index) -> Iterator[Proposal]:
        for f in ix.lines:
            r = f.line.amount
            shrink = ix.max_shrink([f], None)
            start, end = ix.near(f.line.date, OLDEST_DUE_DAYS, EARLIEST_DUE_DAYS)
            for inv in ix.invoices_worth(r - 1, (r + ix.fee) / (1 - shrink) + 1):
                if not (start <= inv.due_date <= end) or not ix.can_pay(f, inv.customer_id):
                    continue
                if ix.plausible(r, [inv], [f]):
                    yield (f.line.id,), (inv.id,)


class BatchInvoices:
    """One bank line pays several invoices of the same customer: either the description
    lists them, or a small subset of the customer's open invoices adds up."""

    name = "batch"

    def generate(self, ix: Index) -> Iterator[Proposal]:
        max_n = ix.ctx.policy.tolerances.batch_max_invoices
        for f in ix.lines:
            yield from self._quoted(ix, f)
            named = f.kind == LineKind.CUSTOMER_NAMED
            # named lines may settle older invoices; anonymous ones only recent ones
            start, end = ix.near(f.line.date, 45, 5) if named else ix.near(f.line.date, 20, 3)
            by_customer: dict[str, list[Invoice]] = defaultdict(list)
            for inv in ix.invoices_due_between(start, end):
                if ix.can_pay(f, inv.customer_id):
                    by_customer[inv.customer_id].append(inv)
            for invoices in by_customer.values():
                if len(invoices) < 2:
                    continue
                invoices = sorted(invoices, key=lambda i: abs((i.due_date - f.line.date).days))[:12]
                for n in range(2, min(max_n, len(invoices)) + 1):
                    for combo in combinations(invoices, n):
                        if ix.plausible(f.line.amount, list(combo), [f]):
                            yield (f.line.id,), _ids(combo)

    @staticmethod
    def _quoted(ix: Index, f: BankFacts) -> Iterator[Proposal]:
        if len(f.invoice_serials) < 2:
            return
        by_customer: dict[str, list[Invoice]] = defaultdict(list)
        for s in f.invoice_serials:
            for inv in ix.ctx.invoices_with_serial(s, f.customer_ids):
                by_customer[inv.customer_id].append(inv)
        for invoices in by_customer.values():
            if len(invoices) >= 2:
                yield (f.line.id,), _ids(invoices)


class SplitPayment:
    """Two bank lines, within the split window, together pay one invoice."""

    name = "split"

    def generate(self, ix: Index) -> Iterator[Proposal]:
        t = ix.ctx.policy.tolerances
        for inv in ix.ctx.invoices.values():
            start, end = ix.near(inv.due_date, t.window_before_due_days, t.window_after_due_days + t.split_max_days)
            lines = sorted((f for f in ix.lines_between(start, end) if ix.can_pay(f, inv.customer_id)),
                           key=lambda f: f.line.amount)
            if len(lines) < 2:
                continue
            amounts = [f.line.amount for f in lines]
            approx = ix.ctx.approx_inr(inv, inv.due_date)
            if approx is None:
                continue
            floor = approx * (1 - ix.max_shrink(lines, inv.customer_id)) - 2 * ix.fee  # loop-invariant
            for i, first in enumerate(lines):
                need_hi = approx * 1.01 - first.line.amount
                need_lo = floor - first.line.amount
                for j in range(max(i + 1, bisect.bisect_left(amounts, need_lo)), bisect.bisect_right(amounts, need_hi)):
                    second = lines[j]
                    if abs((first.line.date - second.line.date).days) > t.split_max_days:
                        continue
                    pair = [first, second]
                    if ix.plausible(first.line.amount + second.line.amount, [inv], pair):
                        yield tuple(sorted((first.line.id, second.line.id))), (inv.id,)


class FromRemittance:
    """Groups proposed by what a customer told us: the invoices an email names for the line
    it describes, the other half of a declared part payment, and short payments explained
    by stated deductions (TDS, discounts, credit notes)."""

    name = "remittance"

    def generate(self, ix: Index) -> Iterator[Proposal]:
        for line_id, links in ix.ctx.remittance_links.items():
            f = ix.ctx.facts[line_id]
            for link in links:
                rem = link.remittance
                owner = rem.on_behalf_of or rem.customer_id
                if owner is None:
                    continue
                named = self._named_invoices(ix, rem, owner)
                if named:
                    yield (line_id,), _ids(named)
                if rem.split:
                    yield from self._other_part(ix, f, rem, owner, named)
                if rem.adjustments:
                    yield from self._deducted(ix, f, rem, owner)

    @staticmethod
    def _named_invoices(ix: Index, rem: Remittance, owner: str) -> list[Invoice]:
        own = ix.ctx.invoices_by_customer.get(owner, [])
        ids = rem.po_invoice_ids | rem.described_invoice_ids
        return [i for i in own if i.serial in rem.invoice_serials or i.id in ids]

    @staticmethod
    def _other_part(ix: Index, f: BankFacts, rem: Remittance, owner: str, named: list[Invoice]
                    ) -> Iterator[Proposal]:
        t = ix.ctx.policy.tolerances
        targets = named or ix.ctx.invoices_by_customer.get(owner, [])
        span = timedelta(days=t.split_max_days)
        if rem.split == SplitHint.PART:
            start, end = f.line.date, f.line.date + span
        else:
            start, end = f.line.date - span, f.line.date
        partners = [p for p in ix.lines_between(start, end) if p.line.id != f.line.id and ix.can_pay(p, owner)]
        for inv in targets:
            if f.line.amount >= (ix.ctx.approx_inr(inv, f.line.date) or 0):
                continue
            for p in partners:
                if ix.plausible(f.line.amount + p.line.amount, [inv], [f, p]):
                    yield tuple(sorted((f.line.id, p.line.id))), (inv.id,)

    @staticmethod
    def _deducted(ix: Index, f: BankFacts, rem: Remittance, owner: str) -> Iterator[Proposal]:
        """Subsets of the customer's recent invoices that the stated deductions reconcile."""
        start, end = ix.near(f.line.date, 90, 10)
        invoices = [i for i in ix.ctx.invoices_by_customer.get(owner, []) if start <= i.due_date <= end]
        invoices = sorted(invoices, key=lambda i: abs((i.due_date - f.line.date).days))[:12]
        extra = sum(a.rate or 0 for a in rem.adjustments) + 0.15  # rough bound; amount rules verify
        for n in range(1, min(ix.ctx.policy.tolerances.batch_max_invoices, len(invoices)) + 1):
            for combo in combinations(invoices, n):
                if ix.plausible(f.line.amount, list(combo), [f], extra_shrink=extra):
                    yield (f.line.id,), _ids(combo)


GENERATORS: list[Generator] = [SingleInvoice(), BatchInvoices(), SplitPayment(), FromRemittance()]
