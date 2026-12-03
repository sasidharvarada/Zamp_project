"""Build tiny, readable datasets for scenario tests."""

from __future__ import annotations

import csv
import os
import tempfile
from datetime import date, timedelta


class MiniLedger:
    def __init__(self):
        self.customers: list[dict] = []
        self.invoices: list[dict] = []
        self.bank: list[dict] = []
        self.emails: dict[str, str] = {}
        self.images: dict[str, bytes] = {}

    def customer(self, cid: str, name: str, aliases: str = "", notes: str = "") -> "MiniLedger":
        self.customers.append({"customer_id": cid, "legal_name": name, "known_aliases": aliases, "notes": notes})
        return self

    def invoice(self, iid: str, cid: str, serial: int, amount: float, due: str, currency: str = "INR",
                po: str = "", description: str = "Spare parts - Pune - Jan 2027") -> "MiniLedger":
        due_d = date.fromisoformat(due)
        self.invoices.append({"invoice_id": iid, "customer_id": cid, "invoice_no": f"KS/27-28/{serial:04d}",
                              "po_number": po or f"PO-{serial}", "description": description, "amount": amount,
                              "currency": currency, "invoice_date": (due_d - timedelta(days=30)).isoformat(),
                              "due_date": due})
        return self

    def line(self, tid: str, day: str, description: str, amount: float) -> "MiniLedger":
        self.bank.append({"txn_id": tid, "date": day, "description": description, "amount_inr": amount})
        return self

    def email(self, mid: str, sender: str, day: str, body: str, attachment: str | None = None) -> "MiniLedger":
        head = f"From: {sender}\nDate: {day}\n" + (f"Attachment: {attachment}\n" if attachment else "")
        self.emails[mid] = head + "\n" + body
        if attachment:
            self.images[attachment] = b"\xff\xd8\xff"  # placeholder bytes; tests stub the LLM
        return self

    def write(self) -> str:
        root = tempfile.mkdtemp(prefix="recon_test_")
        os.makedirs(os.path.join(root, "remittances"))

        def dump(name, rows, fields):
            with open(os.path.join(root, name), "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=fields)
                w.writeheader()
                w.writerows(rows)

        dump("customers.csv", self.customers, ["customer_id", "legal_name", "known_aliases", "notes"])
        dump("invoices.csv", self.invoices, ["invoice_id", "customer_id", "invoice_no", "po_number", "description",
                                             "amount", "currency", "invoice_date", "due_date"])
        dump("bank.csv", self.bank, ["txn_id", "date", "description", "amount_inr"])
        start = date(2026, 12, 1)
        dump("fx_rates.csv", [{"date": (start + timedelta(days=d)).isoformat(), "currency": "USD",
                               "inr_per_unit": 85.0} for d in range(120)], ["date", "currency", "inr_per_unit"])
        for mid, text in self.emails.items():
            with open(os.path.join(root, "remittances", mid + ".txt"), "w") as f:
                f.write(text)
        for name, data in self.images.items():
            with open(os.path.join(root, "remittances", name), "wb") as f:
                f.write(data)
        return root


def groups(result: dict, kind: str = "matches") -> set[tuple[frozenset, frozenset]]:
    return {(frozenset(g["bank_ids"]), frozenset(g["invoice_ids"])) for g in result[kind]}


def group(banks: list[str], invoices: list[str]) -> tuple[frozenset, frozenset]:
    return frozenset(banks), frozenset(invoices)
