"""Loading the data and the shared, indexed view of it that every plugin reads."""

from __future__ import annotations

import csv
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from .models import Adjustment, BankFacts, BankLine, Customer, Invoice, Remittance, RemittanceLink
from .policy import Policy
from .resolver import CustomerResolver, trading_names_from_notes
from .text import compact

_TRAILING_NUMBER = re.compile(r"(\d+)\s*$")


def _read(data_dir: str, name: str) -> list[dict[str, str]]:
    with open(os.path.join(data_dir, name), newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _serial(invoice_no: str) -> int | None:
    m = _TRAILING_NUMBER.search(invoice_no)
    return int(m.group(1)) if m else None


class FxTable:
    def __init__(self, rows: list[dict[str, str]]):
        self._rates = {(r["currency"].upper(), r["date"]): float(r["inr_per_unit"]) for r in rows}

    def rates_near(self, currency: str, day: date, window: int) -> list[float]:
        out = []
        for k in range(-window, window + 1):
            rate = self._rates.get((currency, (day + timedelta(days=k)).isoformat()))
            if rate is not None:
                out.append(rate)
        return out


@dataclass
class Context:
    data_dir: str
    policy: Policy
    customers: dict[str, Customer]
    invoices: dict[str, Invoice]
    bank: dict[str, BankLine]
    fx: FxTable
    resolver: CustomerResolver
    invoices_by_customer: dict[str, list[Invoice]] = field(default_factory=dict)
    invoices_by_serial: dict[int, list[Invoice]] = field(default_factory=dict)
    po_exact: dict[str, set[str]] = field(default_factory=dict)  # compact PO -> invoice ids
    po_digit_suffix: dict[str, set[str]] = field(default_factory=dict)  # trailing digits -> ids
    facts: dict[str, BankFacts] = field(default_factory=dict)
    remittances: list[Remittance] = field(default_factory=list)
    remittance_links: dict[str, list[RemittanceLink]] = field(default_factory=dict)  # by bank id
    standing_adjustments: dict[str, list[Adjustment]] = field(default_factory=dict)  # by customer
    related_payers: dict[str, set[str]] = field(default_factory=dict)  # invoice owner -> payers
    po_lengths: tuple[int, int] = (0, 0)

    # ------------------------------------------------------------------ construction

    @classmethod
    def load(cls, data_dir: str, policy: Policy) -> "Context":
        customers = {}
        for r in _read(data_dir, "customers.csv"):
            aliases = tuple(a.strip() for a in (r.get("known_aliases") or "").split(";") if a.strip())
            notes = r.get("notes") or ""
            customers[r["customer_id"]] = Customer(
                r["customer_id"], r["legal_name"].strip(), aliases, trading_names_from_notes(notes), notes)
        invoices = {}
        for r in _read(data_dir, "invoices.csv"):
            invoices[r["invoice_id"]] = Invoice(
                id=r["invoice_id"], customer_id=r["customer_id"], number=r["invoice_no"],
                serial=_serial(r["invoice_no"]), po_number=r.get("po_number") or "",
                description=r.get("description") or "", amount=float(r["amount"]),
                currency=(r.get("currency") or "INR").upper(),
                invoice_date=date.fromisoformat(r["invoice_date"]),
                due_date=date.fromisoformat(r["due_date"]))
        bank = {r["txn_id"]: BankLine(r["txn_id"], date.fromisoformat(r["date"]), r["description"],
                                      float(r["amount_inr"]))
                for r in _read(data_dir, "bank.csv")}
        ctx = cls(data_dir, policy, customers, invoices, bank, FxTable(_read(data_dir, "fx_rates.csv")),
                  CustomerResolver(customers))
        ctx._build_indexes()
        return ctx

    def _build_indexes(self) -> None:
        by_customer: dict[str, list[Invoice]] = defaultdict(list)
        by_serial: dict[int, list[Invoice]] = defaultdict(list)
        po_exact: dict[str, set[str]] = defaultdict(set)
        po_suffix: dict[str, set[str]] = defaultdict(set)
        lengths = []
        for inv in self.invoices.values():
            by_customer[inv.customer_id].append(inv)
            if inv.serial is not None:
                by_serial[inv.serial].append(inv)
            po = compact(inv.po_number)
            if len(po) >= 5:
                po_exact[po].add(inv.id)
                lengths.append(len(po))
                if po.isdigit():
                    for n in range(6, len(po)):
                        po_suffix[po[-n:]].add(inv.id)
        for invs in by_customer.values():
            invs.sort(key=lambda i: i.due_date)
        self.invoices_by_customer = dict(by_customer)
        self.invoices_by_serial = dict(by_serial)
        self.po_exact = dict(po_exact)
        self.po_digit_suffix = dict(po_suffix)
        self.po_lengths = (min(lengths), max(lengths)) if lengths else (0, 0)

    # ------------------------------------------------------------------ lookups

    def customer_of(self, invoice_id: str) -> str:
        return self.invoices[invoice_id].customer_id

    def invoices_with_serial(self, serial: int, customer_ids: frozenset[str] | set[str] = frozenset()
                             ) -> list[Invoice]:
        found = self.invoices_by_serial.get(serial, [])
        return [i for i in found if not customer_ids or i.customer_id in customer_ids]

    def invoices_for_po_token(self, token: str) -> set[str]:
        """Invoices whose PO number is this token, is inside it, or (numeric) ends with it."""
        t = compact(token)
        if len(t) < 5:
            return set()
        hits = set(self.po_exact.get(t, ()))
        if t.isdigit():
            if 6 <= len(t) <= 10:
                hits |= self.po_digit_suffix.get(t, set())
        else:
            lo, hi = self.po_lengths
            for n in range(max(lo, 5), min(hi, len(t)) + 1):
                for start in range(0, len(t) - n + 1):
                    hits |= self.po_exact.get(t[start:start + n], set())
        return hits

    def links_for(self, bank_id: str) -> list[RemittanceLink]:
        return self.remittance_links.get(bank_id, [])

    def payer_may_pay_for(self, payer_id: str, owner_id: str) -> bool:
        return payer_id == owner_id or payer_id in self.related_payers.get(owner_id, set())

    def inr_range(self, invoice: Invoice, paid_on: date) -> tuple[float, float] | None:
        """INR the invoice is worth around `paid_on`: (low, high) over the FX date window."""
        if invoice.currency == "INR":
            return invoice.amount, invoice.amount
        rates = self.fx.rates_near(invoice.currency, paid_on, self.policy.tolerances.fx_rate_window_days)
        if not rates:
            return None
        return invoice.amount * min(rates), invoice.amount * max(rates)

    def approx_inr(self, invoice: Invoice, around: date) -> float | None:
        rng = self.inr_range(invoice, around)
        return None if rng is None else (rng[0] + rng[1]) / 2
