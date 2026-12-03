"""Attach each remittance to the bank line(s) it most likely describes.

A link needs a quoted UTR, or a stated amount that matches a line from a compatible payer
around the stated payment date. Promises ("will be released") never link.
"""

from __future__ import annotations

import bisect
from collections import defaultdict
from datetime import timedelta

from ..context import Context
from ..models import BankFacts, LineKind, Remittance, RemittanceLink


def link_remittances(ctx: Context) -> dict[str, list[RemittanceLink]]:
    lines = sorted((f for f in ctx.facts.values() if f.is_payment_candidate), key=lambda f: f.line.amount)
    amounts = [f.line.amount for f in lines]
    by_number: dict[str, list[BankFacts]] = defaultdict(list)
    for f in lines:
        for n in f.numbers:
            if len(n) >= 10:
                by_number[n].append(f)
    links: dict[str, list[RemittanceLink]] = defaultdict(list)
    t = ctx.policy.tolerances
    for rem in ctx.remittances:
        if rem.is_promise or rem.customer_id is None:
            continue
        payer = rem.customer_id
        found: dict[str, RemittanceLink] = {}
        for utr in rem.utrs:
            for f in by_number.get(utr, []):
                found[f.line.id] = RemittanceLink(rem, by_utr=True, by_amount=False)
        anchor = rem.paid_on or rem.sent
        before = 3 if rem.paid_on else t.remittance_link_days_before
        start, end = anchor - timedelta(days=before), anchor + timedelta(days=t.remittance_link_days_after)
        for money in rem.amounts:
            lo = bisect.bisect_left(amounts, money.value - money.tolerance - 0.005)
            hi = bisect.bisect_right(amounts, money.value + money.tolerance + 0.005)
            for f in lines[lo:hi]:
                if f.line.id in found or not (start <= f.line.date <= end):
                    continue
                if _compatible(ctx, f, payer):
                    found[f.line.id] = RemittanceLink(rem, by_utr=False, by_amount=True)
        if not found:
            found = _by_reference(ctx, rem, start, end)
        for line_id, link in _closest(ctx, found, payer, anchor).items():
            links[line_id].append(link)
    return {line_id: _unambiguous(lks) for line_id, lks in links.items()}


def _by_reference(ctx: Context, rem: Remittance, start, end) -> dict[str, RemittanceLink]:
    """No amount or UTR matched (e.g. the email states only a deduction): link to the payer's
    named lines in the window that quote, or could pay, the invoices the email names."""
    owner = rem.on_behalf_of or rem.customer_id
    named = [i for i in ctx.invoices_by_customer.get(owner, [])
             if i.serial in rem.invoice_serials or i.id in rem.po_invoice_ids]
    if not named:
        return {}
    ceiling = sum((ctx.inr_range(i, i.due_date) or (0, 0))[1] for i in named) * 1.01
    serials = {i.serial for i in named}
    out = {}
    for f in ctx.facts.values():
        if not f.is_payment_candidate or not (start <= f.line.date <= end) or f.line.amount > ceiling:
            continue
        if rem.customer_id in f.customer_ids or serials & set(f.invoice_serials):
            out[f.line.id] = RemittanceLink(rem, by_utr=False, by_amount=False, by_reference=True)
    return out


def _closest(ctx: Context, found: dict[str, RemittanceLink], payer: str, anchor) -> dict[str, RemittanceLink]:
    """Keep UTR links, and of the amount links only the best: lines naming the customer
    beat anonymous ones, then the line nearest the stated payment date."""
    by_amount = {lid: lk for lid, lk in found.items() if not lk.by_utr}
    if len(by_amount) <= 1:
        return found

    def rank(lid: str) -> tuple[int, int]:
        f = ctx.facts[lid]
        return (0 if payer in f.customer_ids else 1, abs((f.line.date - anchor).days))

    best = min(rank(lid) for lid in by_amount)
    return {lid: lk for lid, lk in found.items() if lk.by_utr or rank(lid) == best}



def _unambiguous(links: list[RemittanceLink]) -> list[RemittanceLink]:
    """Amount-only links from several different customers to one line prove nothing."""
    payers = {lk.remittance.customer_id for lk in links if lk.by_amount}
    if len(payers) > 1:
        return [lk for lk in links if lk.by_utr]
    return links


def _compatible(ctx: Context, f: BankFacts, payer: str) -> bool:
    if f.kind == LineKind.CUSTOMER_NAMED:
        return payer in f.customer_ids or any(ctx.payer_may_pay_for(payer, c) for c in f.customer_ids)
    return f.kind == LineKind.REFERENCE_ONLY


def learn_relationships(ctx: Context, remittances: list[Remittance]) -> None:
    """'We pay on behalf of X' teaches that the sender may settle X's invoices."""
    for rem in remittances:
        if rem.on_behalf_of and rem.customer_id:
            ctx.related_payers.setdefault(rem.on_behalf_of, set()).add(rem.customer_id)
