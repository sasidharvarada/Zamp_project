"""Evidence rules beyond the amount: who paid, what they quoted, when, and what they told us.

Each rule appends weighted, human-readable `Evidence` to a candidate (or vetoes it).
Weights live in policy.Weights.
"""

from __future__ import annotations

from typing import Protocol

from ..group import GroupView
from ..models import Candidate, LineKind


class EvidenceRule(Protocol):
    name: str

    def assess(self, g: GroupView, cand: Candidate) -> None: ...


class PayerEvidence:
    """The bank line should come from the invoices' customer (or a known related payer)."""

    name = "payer"

    def assess(self, g: GroupView, cand: Candidate) -> None:
        w = g.ctx.policy.weights
        owner = g.owner
        if owner is None:
            cand.veto("invoices belong to different customers")
            return
        for f in g.lines:
            if f.kind == LineKind.CUSTOMER_NAMED:
                if owner in f.customer_ids:
                    share = 1.0 / len(f.customer_ids)  # 'ZENITH' could be any of three Zeniths
                    cand.add(self.name, w.payer_named * share ** 0.5,
                             f"{f.line.id} names {g.ctx.resolver.name(owner)}"
                             + (f" (or {len(f.customer_ids) - 1} others)" if share < 1 else ""))
                elif any(g.ctx.payer_may_pay_for(p, owner) for p in f.customer_ids):
                    cand.add(self.name, w.payer_named * 0.8,
                             f"{f.line.id} is from a payer known to pay for {g.ctx.resolver.name(owner)}")
                else:
                    cand.veto(f"{f.line.id} names a different customer")
                    return
            elif f.kind == LineKind.REFERENCE_ONLY:
                cand.add(self.name, w.payer_reference_only, f"{f.line.id} carries no payer name")
            elif f.kind == LineKind.UNKNOWN_PARTY:
                cand.add(self.name, w.payer_unknown_party, f"{f.line.id} is from someone who is not a customer")
            else:
                cand.veto(f"{f.line.id} is not a customer payment")
                return
            if f.bounce_chance:
                cand.survival *= 1 - f.bounce_chance
                cand.add(self.name, 0.0, f"{f.bounce_debit} returns the same amount: {f.bounce_chance:.0%} "
                                         f"chance this credit is the one that bounced")


class ReferenceEvidence:
    """Invoice numbers and PO numbers quoted in the bank description."""

    name = "reference"

    def assess(self, g: GroupView, cand: Candidate) -> None:
        w = g.ctx.policy.weights
        owner_invoices = {i.id for i in g.ctx.invoices_by_customer.get(g.owner or "", [])}
        quoted = {s for f in g.lines for s in f.invoice_serials}
        # only quotes that point at one of this customer's invoices are meaningful
        own_serials = {i.serial for i in g.ctx.invoices_by_customer.get(g.owner or "", [])}
        quoted_own = quoted & own_serials
        if quoted_own:
            if quoted_own == g.serials:
                cand.add(self.name, w.ref_invoice_all, f"bank quotes invoice(s) {sorted(quoted_own)}")
            elif quoted_own & g.serials:
                cand.add(self.name, w.ref_invoice_partial,
                         f"bank quotes {sorted(quoted_own)}, group has {sorted(g.serials)}")
            else:
                cand.add(self.name, w.ref_invoice_other, f"bank quotes other invoice(s) {sorted(quoted_own)}")
        po_hits = {i for f in g.lines for i in f.po_invoice_ids} & owner_invoices
        if po_hits:
            group = set(cand.invoice_ids)
            if po_hits <= group:
                cand.add(self.name, w.ref_po * len(po_hits & group) / len(group), "bank quotes the PO number")
            else:
                cand.add(self.name, w.ref_invoice_other, "bank quotes another invoice's PO number")

    @staticmethod
    def explains_identity(cand: Candidate) -> bool:
        return any(e.rule == "reference" and e.weight > 0 for e in cand.evidence)


class TimingEvidence:
    """Customers usually pay between a few days before and two weeks after the due date;
    later payments are normal only when a reference or an email explains them."""

    name = "timing"

    def assess(self, g: GroupView, cand: Candidate) -> None:
        t, w = g.ctx.policy.tolerances, g.ctx.policy.weights
        first_payment = min(f.line.date for f in g.lines)
        if any((inv.invoice_date - first_payment).days > 3 for inv in g.invoices):
            cand.veto("paid before the invoice was issued")
            return
        explained = ReferenceEvidence.explains_identity(cand) or bool(g.links)
        worst = 0
        for inv in g.invoices:
            lag = g.lag_days(inv)
            if lag < -t.window_before_due_days:
                worst = max(worst, -t.window_before_due_days - lag)
            elif lag > t.window_after_due_days:
                worst = max(worst, lag - t.window_after_due_days)
        if worst == 0:
            cand.add(self.name, w.in_window, "paid within the usual window")
            return
        penalty = min(w.late_cap, w.outside_window + w.late_per_day * worst)
        if explained:
            penalty /= 3
        cand.add(self.name, -penalty, f"{worst} day(s) outside the usual window"
                 + (" (explained by a reference/email)" if explained else ""))


class RemittanceEvidence:
    """What the customer told us in an email or payment advice."""

    name = "remittance"

    def assess(self, g: GroupView, cand: Candidate) -> None:
        w = g.ctx.policy.weights
        is_split = len(g.lines) > 1
        best: dict[str, tuple[float, str]] = {}

        def note(key: str, weight: float, detail: str) -> None:
            if key not in best or abs(weight) > abs(best[key][0]):
                best[key] = (weight, detail)

        for link in g.links:
            rem = link.remittance
            src = f"{rem.origin}:{rem.source_id}"
            if link.by_utr:
                note("utr", w.remit_utr, f"{src} quotes this bank line's UTR")
            elif link.by_amount:
                note("amount", w.remit_amount, f"{src} states this amount")
            refs = self._referenced(g, rem)
            if refs:
                group = set(cand.invoice_ids)
                if refs == group:
                    note("invoices", w.remit_invoice_ref, f"{src} names exactly these invoice(s)")
                elif refs & group:
                    note("invoices", w.remit_invoice_ref / 2, f"{src} names some of these invoice(s)")
                else:
                    note("invoices", w.remit_conflict, f"{src} names other invoice(s)")
            if rem.split and is_split:
                note("split", w.remit_split_hint, f"{src} says it is a part payment")
        for weight, detail in best.values():
            cand.add(self.name, weight, detail)

    @staticmethod
    def _referenced(g: GroupView, rem) -> set[str]:
        owner = g.owner
        own = g.ctx.invoices_by_customer.get(owner or "", [])
        by_serial = {i.id for i in own if i.serial in rem.invoice_serials}
        return by_serial | (rem.po_invoice_ids | rem.described_invoice_ids) & {i.id for i in own}


class StructureEvidence:
    """Batches found only by adding up amounts, and splits, are less certain than singles."""

    name = "structure"

    def assess(self, g: GroupView, cand: Candidate) -> None:
        w = g.ctx.policy.weights
        n_inv, n_lines = len(g.invoices), len(g.lines)
        referenced = ReferenceEvidence.explains_identity(cand) or any(
            e.rule == "remittance" and "names exactly" in e.detail for e in cand.evidence)
        if n_inv > 1 and not referenced:
            cand.add(self.name, w.batch_extra_invoice * (n_inv - 1),
                     f"{n_inv} invoices matched by sum alone")
        if n_lines > 1:
            days = (g.paid_on - min(f.line.date for f in g.lines)).days
            if days > g.ctx.policy.tolerances.split_max_days:
                cand.veto("split payments more than the allowed days apart")
                return
            hinted = any(l.remittance.split for l in g.links)
            cand.add(self.name, w.split_base / (2 if hinted else 1), f"paid in {n_lines} parts")


class Prior:
    name = "prior"

    def assess(self, g: GroupView, cand: Candidate) -> None:
        cand.add(self.name, g.ctx.policy.weights.prior, "base rate")
