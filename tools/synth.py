"""Generate a synthetic reconciliation dataset with ground truth, in the kit's format.

    python tools/synth.py --out /tmp/synth --scale 19 --seed 7

It mimics the brief's payment behaviours and adds hard cases that dev does not show:
TDS deductions explained only by email (single and multi-invoice), credit notes, wrong
invoice numbers in emails, exact-amount decoys from non-customers, anonymous decoys,
bounces, late payments with references, and promises that never arrive.
It is a stress and robustness test, not a copy of the hidden data.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
from datetime import date, timedelta

WORDS = ("Aster Banyan Cedar Delta Ember Falcon Garnet Helix Indigo Jasper Kestrel Lumen Maple Nimbus Onyx "
         "Pioneer Quartz Raven Sable Tundra Umber Vertex Willow Xenon Yarrow Zephyr Arcadia Beacon Cobalt "
         "Dynamo Everest Fable Granite Harbor Ivory Juniper Krypton Lotus Monarch Nova Orchid Pinnacle Quasar "
         "Ridge Saffron Titan Unity Vista Wave Zenith Amber Bright Crest Dawn Echo Fern Glory Hill Iris").split()
INDUSTRY = "Foods Pharma Motors Textiles Logistics Software Infra Chemicals Packaging Hospitality Agro Steel".split()
SUFFIX = ["Pvt Ltd", "Private Limited", "LLP", "Ltd", "Industries Pvt Ltd"]
SERVICES = ["Pallet hire", "Forklift rental", "DG set rental", "Spare parts", "Labour supply",
            "Cold-chain storage", "IT support", "Security services", "Packaging material supply"]
CITIES = ["Pune", "Nagpur", "Kolkata", "Vapi", "Chennai", "Gurugram", "Bhiwandi", "Indore"]
PERSONS = "Sneha Amit Anita Maria Lukas Rohit Kavya Neha Arjun Meera Priya Rahul".split()
GATEWAYS = ["PAYU*{t}", "RZP/{u}/{t}", "CASHFREE SETL {t}", "CCAVENUE {t}"]


def r2(x: float) -> float:
    return round(x + 1e-9, 2)


class World:
    def __init__(self, scale: float, seed: int):
        self.rng = random.Random(seed)
        self.n_customers = int(40 * scale ** 0.75)
        self.n_invoices = int(158 * scale)
        self.start = date(2027, 1, 1)
        self.customers, self.invoices, self.bank, self.emails, self.groups = [], [], [], [], []
        self.fx = {}
        self.serial = 1000
        self.utr = 742520000000
        self.msg = 0
        self.txn = 0

    # ---------------------------------------------------------------- helpers
    def next_utr(self) -> str:
        self.utr += self.rng.randint(1000, 90000)
        return str(self.utr)

    def add_line(self, day: date, desc: str, amount: float) -> str:
        self.txn += 1
        tid = f"T{self.txn:05d}"
        self.bank.append({"txn_id": tid, "date": day.isoformat(), "description": desc, "amount_inr": r2(amount)})
        return tid

    def add_email(self, cust: dict, day: date, body: str) -> None:
        self.msg += 1
        person = self.rng.choice(PERSONS)
        domain = cust["legal_name"].split()[0].lower()
        self.emails.append((f"msg_{self.msg:05d}",
                            f"From: {person} <{person.lower()}@{domain}.example>\nDate: {day.isoformat()}\n\n"
                            f"Dear Accounts Team,\n\n{body}\n\nRegards,\n{person}\n{cust['display']}\n"))

    # ---------------------------------------------------------------- master data
    def make_customers(self) -> None:
        used = set()
        for k in range(self.n_customers):
            while True:
                name = f"{self.rng.choice(WORDS)} {self.rng.choice(INDUSTRY)}"
                if name not in used:
                    used.add(name)
                    break
            legal = f"{name} {self.rng.choice(SUFFIX)}"
            kind = self.rng.choices(["plain", "fx", "gateway", "tds_note", "tds_email", "retainer"],
                                    [55, 6, 8, 8, 13, 10])[0]
            short = name.upper()[: self.rng.randint(9, len(name))]
            notes, trading, currency = "", None, "INR"
            if kind == "fx":
                currency = self.rng.choice(["USD", "EUR"])
                notes = f"Invoices raised in {currency}; customer remits by SWIFT."
            elif kind == "gateway":
                trading = self.rng.choice(WORDS) + self.rng.choice(["Kart", "Mart", "Loop", "Hub", "Direct"])
                notes = f"Customer trades as '{trading}' and settles through a payment gateway; gateway charges are borne by Kestrel."
            elif kind == "tds_note":
                notes = "Customer deducts TDS @ 2% u/s 194C on the pre-GST value of every invoice."
            elif kind == "retainer":
                notes = "Fortnightly retainer, fixed fee, net 15."
            aliases = short if self.rng.random() < 0.6 else ""
            self.customers.append({"customer_id": f"C{k + 1:04d}", "legal_name": legal, "known_aliases": aliases,
                                   "notes": notes, "kind": kind, "currency": currency, "short": short,
                                   "trading": trading, "display": legal, "prefix": name.split()[0][:3].upper()})

    def make_fx(self) -> None:
        rate = {"USD": 85.0, "EUR": 92.0}
        for d in range(0, 260):
            day = self.start + timedelta(days=d - 40)
            for cur in rate:
                rate[cur] *= 1 + self.rng.uniform(-0.004, 0.004)
                self.fx[(cur, day.isoformat())] = round(rate[cur], 4)

    def make_invoices(self) -> None:
        for k in range(self.n_invoices):
            c = self.rng.choice(self.customers)
            self.serial += 1
            inv_day = self.start + timedelta(days=self.rng.randint(-30, 150))
            terms = self.rng.choice([15, 30, 45])
            if c["kind"] == "retainer":
                amount = c.setdefault("fee", self.rng.choice([60000, 75000, 50000]) * 1.18)
            elif self.rng.random() < 0.45:
                amount = self.rng.randint(5, 300) * 1000 * 1.18
            else:
                amount = r2(self.rng.uniform(5000, 400000))
            if c["currency"] != "INR":
                amount = r2(amount / 85)
            month = inv_day.strftime("%b %Y")
            po = self.rng.choice([f"PO-{self.rng.randint(1000, 9999)}", f"45000{self.rng.randint(10000, 99999)}",
                                  f"{c['prefix']}/PO/27/{self.rng.randint(100, 999)}"])
            self.invoices.append({
                "invoice_id": f"N{k + 1:05d}", "customer_id": c["customer_id"],
                "invoice_no": f"KS/27-28/{self.serial:04d}", "po_number": po,
                "description": f"{self.rng.choice(SERVICES)} - {self.rng.choice(CITIES)} - {month}",
                "amount": r2(amount), "currency": c["currency"], "invoice_date": inv_day.isoformat(),
                "due_date": (inv_day + timedelta(days=terms)).isoformat(), "_c": c})

    # ---------------------------------------------------------------- payments
    def inr(self, inv: dict, day: date) -> float:
        if inv["currency"] == "INR":
            return inv["amount"]
        return inv["amount"] * self.fx[(inv["currency"], day.isoformat())] * (1 - self.rng.uniform(0, 0.0045))

    def describe(self, c: dict, invs: list[dict], style: str) -> str:
        u = self.next_utr()
        serials = " ".join(i["invoice_no"][-4:] for i in invs)
        name = c["legal_name"].upper()[:20]
        if style == "a":
            return self.rng.choice([f"NEFT CR {name} BILL {serials}", f"RTGS CR-{u}-{name}-REF {serials}",
                                    f"IMPS-{u}-{name}-{invs[0]['invoice_no']}"])
        if style == "b":
            s = c["short"]
            return self.rng.choice([f"RTGS {s} {u[-6:]}", f"NEFT CR {s}", f"IMPS {s} PMT", f"NEFT/{u}/{s}/"])
        if style == "c":
            return self.rng.choice(GATEWAYS).format(t=c["trading"].upper(), u=u)
        if style == "e":
            po = invs[0]["po_number"]
            digits = "".join(ch for ch in po if ch.isdigit())
            return f"IMPS/{u}/{digits[-8:]}" if po.startswith("45") else f"NEFT/{u}/{po.replace('/', '').replace('-', '')}"
        return self.rng.choice([f"UPI/{u}", f"NEFT INWARD {u}", f"BY CLG {u[-8:]}", f"NEFT/{u}/"])

    def pay(self) -> None:
        by_customer: dict[str, list[dict]] = {}
        for inv in sorted(self.invoices, key=lambda i: i["due_date"]):
            by_customer.setdefault(inv["customer_id"], []).append(inv)
        end = self.start + timedelta(days=200)
        for cid, invs in by_customer.items():
            c = invs[0]["_c"]
            queue = list(invs)
            while queue:
                inv = queue.pop(0)
                due = date.fromisoformat(inv["due_date"])
                roll = self.rng.random()
                if roll < 0.12:
                    continue  # unpaid
                day = due + timedelta(days=self.rng.randint(-3, 15))
                if day > end:
                    continue
                style = "c" if c["kind"] == "gateway" else self.rng.choices("abde", [35, 33, 25, 7])[0]
                batch = [inv]
                if c["kind"] not in ("retainer", "fx") and self.rng.random() < 0.12:
                    # customers batch the invoices that are due by the time they pay
                    size = self.rng.randint(2, 4)
                    while (queue and len(batch) < size
                           and date.fromisoformat(queue[0]["due_date"]) <= day + timedelta(days=5)):
                        batch.append(queue.pop(0))
                behaviour = self.rng.random()
                tds_customer = c["kind"] in ("tds_note", "tds_email")
                total = sum(self.inr(i, day) for i in batch)
                tags = ["batch" if len(batch) > 1 else "single"]
                note = None
                if tds_customer and c["currency"] == "INR":
                    tds = sum(round(0.02 * i["amount"] / 1.18) for i in batch)
                    total -= tds
                    tags.append("tds")
                    if c["kind"] == "tds_email":
                        refs = ", ".join(i["invoice_no"] for i in batch)
                        note = (f"Payment for {refs} released on {day.strftime('%d %b')}. Net amount INR {total:,.2f} "
                                f"after deducting TDS of Rs.{tds:,.2f} u/s 194C.")
                elif style == "c":
                    total *= 1 - self.rng.uniform(0.01, 0.025)
                    tags.append("gateway")
                elif behaviour < 0.04 and len(batch) == 1 and c["currency"] == "INR":
                    disc = r2(total * 0.02)
                    total -= disc
                    tags.append("discount")
                    note = (f"Paid {inv['invoice_no']} INR {total:,.2f} on {day.strftime('%d %b')}. "
                            f"We have taken the 2% early-payment discount of Rs.{disc:,.2f} as per our terms.")
                elif behaviour < 0.30:
                    total -= self.rng.choice([5.9, 11.8, 23.6, 47.2])
                    tags.append("bank_fee")
                if behaviour > 0.97 and len(batch) == 1:  # split in two
                    first = r2(total * self.rng.uniform(0.3, 0.7))
                    d2 = day + timedelta(days=self.rng.randint(5, 25))
                    t1 = self.add_line(day, self.describe(c, batch, style), first)
                    t2 = self.add_line(d2, self.describe(c, batch, self.rng.choice("ab")), total - first)
                    self.add_email(c, day, f"Payment of Rs.{first:,.2f} for {inv['invoice_no']} made today. "
                                           f"This is part 1 of 2, balance to follow.")
                    self.groups.append({"bank_ids": [t1, t2], "invoice_ids": [inv["invoice_id"]], "tags": ["split"]})
                    continue
                tid = self.add_line(day, self.describe(c, batch, style), total)
                if self.rng.random() < 0.03:  # bounce
                    self.add_line(day + timedelta(days=self.rng.randint(2, 9)),
                                  f"NEFT RTN {self.next_utr()[-6:]} INVALID A/C", -r2(total))
                    continue
                self.groups.append({"bank_ids": [tid], "invoice_ids": [i["invoice_id"] for i in batch], "tags": tags})
                if note:
                    self.add_email(c, day + timedelta(days=self.rng.randint(0, 2)), note)
                elif self.rng.random() < 0.35:
                    wrong = self.rng.random() < 0.25
                    ref = batch[0]["invoice_no"][:-4] + f"{int(batch[0]['invoice_no'][-4:]) + (1 if wrong else 0):04d}"
                    self.add_email(c, day + timedelta(days=self.rng.randint(0, 2)),
                                   f"This is to inform you that payment for {ref} of INR {total:,.2f} was made on "
                                   f"{day.strftime('%d/%m/%Y')}.")

    def noise(self) -> None:
        unpaid = [i for i in self.invoices
                  if not any(i["invoice_id"] in g["invoice_ids"] for g in self.groups) and i["currency"] == "INR"]
        for inv in self.rng.sample(unpaid, min(len(unpaid), int(len(self.invoices) * 0.03))):
            day = date.fromisoformat(inv["due_date"]) + timedelta(days=self.rng.randint(-2, 10))
            self.add_line(day, f"TRF FROM {self.rng.choice(PERSONS).upper()} {self.rng.choice(PERSONS).upper()}",
                          inv["amount"])
        for _ in range(int(len(self.invoices) * 0.03)):
            day = self.start + timedelta(days=self.rng.randint(0, 180))
            desc = self.rng.choice(["INT CREDIT SB A/C", "GST REFUND CBIC", "INSURANCE CLAIM SETTL",
                                    f"REFUND FROM {self.rng.choice(WORDS).upper()} PVT LTD", f"UPI/{self.next_utr()}"])
            self.add_line(day, desc, r2(self.rng.uniform(1000, 150000)))
        for c in self.rng.sample(self.customers, len(self.customers) // 4):
            day = self.start + timedelta(days=self.rng.randint(0, 180))
            self.add_email(c, day, self.rng.choice([
                "Kindly share the delivery challan for our last consignment.",
                f"The payment of INR {self.rng.randint(10, 400) * 1180:,.2f} has been approved and will be released in the coming days.",
                "Could you please send an updated statement of account?"]))

    def write(self, out: str) -> None:
        os.makedirs(os.path.join(out, "remittances"), exist_ok=True)
        self.rng.shuffle(self.bank)

        def dump(name, rows, fields):
            with open(os.path.join(out, name), "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
                w.writeheader()
                w.writerows(rows)

        dump("customers.csv", self.customers, ["customer_id", "legal_name", "known_aliases", "notes"])
        dump("invoices.csv", self.invoices, ["invoice_id", "customer_id", "invoice_no", "po_number", "description",
                                             "amount", "currency", "invoice_date", "due_date"])
        dump("bank.csv", self.bank, ["txn_id", "date", "description", "amount_inr"])
        dump("fx_rates.csv", [{"date": d, "currency": c, "inr_per_unit": r} for (c, d), r in sorted(self.fx.items())],
             ["date", "currency", "inr_per_unit"])
        for mid, text in self.emails:
            with open(os.path.join(out, "remittances", mid + ".txt"), "w") as f:
                f.write(text)
        with open(os.path.join(out, "answers.json"), "w") as f:
            json.dump({"groups": self.groups}, f)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--scale", type=float, default=19)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    w = World(a.scale, a.seed)
    w.make_customers()
    w.make_fx()
    w.make_invoices()
    w.pay()
    w.noise()
    w.write(a.out)
    print(f"{len(w.customers)} customers, {len(w.invoices)} invoices, {len(w.bank)} bank lines, "
          f"{len(w.emails)} emails, {len(w.groups)} true groups -> {a.out}")


if __name__ == "__main__":
    main()
