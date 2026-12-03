"""LLM reader: transcribes scanned payment advices and hard emails into a `Remittance`.

Design rules:
* The model is a *reader*, never the judge. It returns JSON; we rebuild plain text from it
  and feed that through the same rule parser, resolver and scorer as every other email.
  A model mistake can at worst add (or weaken) evidence; it cannot force a match.
* Only read what could change a decision (value of information): emails/scans from
  customers that still have uncertain groups or unexplained payments after a rules-only pass.
* Hard guards: a USD ceiling well below the per-run cap, a wall-clock deadline, small
  max_tokens, deterministic temperature, and any failure simply means "no extra evidence".
"""

from __future__ import annotations

import json
import os
import queue
import threading
import time
from dataclasses import dataclass
from datetime import date, timedelta

from ..context import Context
from ..models import Decision, Outcome, Remittance
from .remittances import Email, RuleBasedReader

USD_INR = 85.0

SYSTEM = ("You transcribe customer payment communications for an accounts-receivable team. "
          "Copy numbers and references exactly as written. Never guess: use null when absent. "
          "Reply with one JSON object only.")

SCHEMA = """{
  "is_payment": true if money was sent or this advises a payment; false for questions, requests, promises,
  "is_promise": true if the payment is only approved / scheduled / will be released,
  "payer": "company name of the payer as written",
  "on_behalf_of": "company whose invoices are paid, if different from the payer, else null",
  "paid_on": "YYYY-MM-DD or null",
  "amount_paid_inr": number or null,
  "utr": "bank reference / UTR digits or null",
  "invoice_refs": ["every invoice reference exactly as written, e.g. KS/26-27/0542, KS-0541, inv 540"],
  "po_refs": ["purchase order numbers exactly as written"],
  "deductions": [{"kind": "tds|discount|credit_note|short_payment|other", "amount_inr": number or null,
                  "rate_pct": number or null, "invoice_ref": "ref or null"}],
  "part_payment": "part" | "final" | null
}"""


@dataclass
class Pending:
    email: Email
    rules_view: Remittance  # what the rules made of it (customer may be known)


@dataclass
class LlmSettings:
    model: str = "anthropic/claude-haiku-5.5"
    max_tokens: int = 350
    workers: int = 12
    budget_usd: float = 0.30
    deadline_s: float = 150.0  # stop issuing calls after this long; the run limit is 300 s
    collect_deadline_s: float = 200.0  # stop waiting for answers; a stuck call can retry for ~5 min
    est_call_usd: float = 0.0006  # pessimistic per-call estimate until we have measured spend


class LlmReader:
    def __init__(self, llm, prices: dict, settings: LlmSettings | None = None):
        self.llm = llm
        self.prices = prices
        self.s = settings or LlmSettings()
        self.started = time.monotonic()
        self.log: list[str] = []

    # ------------------------------------------------------------------ selection

    def worth_reading(self, ctx: Context, pending: list[Pending], decisions: list[Decision]) -> list[Pending]:
        """Keep the items whose answer could still change an outcome, most valuable first."""
        if self.llm is None or not getattr(self.llm, "api_key", None):
            self.log.append("llm: no API key, skipping")
            return []
        gain = self.prices["correct_match"] - (self.prices["review"] + self.prices.get("review_was_right_bonus", 0))
        cost = self.s.est_call_usd * USD_INR * self.prices.get("llm_inr_multiplier", 100)
        if gain <= cost:
            self.log.append(f"llm: a call (~₹{cost:.0f}) is worth more than it can gain (₹{gain:.0f})")
            return []
        unsure = _unsure_customers(ctx, decisions)
        chosen = []
        for item in pending:
            c = item.rules_view.customer_id
            if c is None or any(abs((day - item.email.sent).days) <= 25 for day in unsure.get(c, [])):
                chosen.append(item)
        # scans first: they carry the most structure per call
        chosen.sort(key=lambda p: (p.email.attachment is None, p.email.sent))
        self.log.append(f"llm: {len(chosen)} of {len(pending)} pending items could change a decision")
        return chosen

    # ------------------------------------------------------------------ reading

    def read_many(self, ctx: Context, items: list[Pending]) -> list[Remittance]:
        """Read items on daemon worker threads, and never wait past the collect deadline:
        llm.py retries a failing call for minutes, and a run over 300 s scores nothing.
        Unfinished calls are abandoned (daemon threads do not block the process)."""
        if not items:
            return []
        todo: queue.Queue = queue.Queue()
        for item in items:
            todo.put(item)
        results: list[Remittance] = []
        lock = threading.Lock()
        issued = [0]

        def worker() -> None:
            while True:
                try:
                    item = todo.get_nowait()
                except queue.Empty:
                    return
                with lock:
                    if not self._may_call():
                        return
                    issued[0] += 1
                try:
                    rem = self._read_one(ctx, item)
                except Exception as e:  # never let the reader break the run
                    with lock:
                        self.log.append(f"llm: {item.email.id} failed: {type(e).__name__}")
                    continue
                if rem is not None:
                    with lock:
                        results.append(rem)

        threads = [threading.Thread(target=worker, daemon=True) for _ in range(min(self.s.workers, len(items)))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(max(0.0, self.s.collect_deadline_s - (time.monotonic() - self.started)))
        with lock:
            if any(t.is_alive() for t in threads):
                self.log.append("llm: collect deadline reached, abandoning unfinished calls")
            done = sorted(results, key=lambda r: r.source_id)  # deterministic, whatever finished first
        spent = getattr(self.llm, "spent_usd", 0.0)
        self.log.append(f"llm: {issued[0]} call(s), {len(done)} usable, run spend so far ${spent:.4f}")
        return done

    def _may_call(self) -> bool:
        spent = getattr(self.llm, "spent_usd", 0.0)
        projected = spent + self.s.workers * self.s.est_call_usd  # calls that may still be in flight
        return projected < self.s.budget_usd and time.monotonic() - self.started < self.s.deadline_s

    def _read_one(self, ctx: Context, item: Pending) -> Remittance | None:
        email = item.email
        images = []
        if email.attachment:
            path = os.path.join(ctx.data_dir, "remittances", os.path.basename(email.attachment))
            if os.path.isfile(path):
                images.append(path)
        prompt = (f"Email received {email.sent.isoformat()} from {email.sender}:\n---\n{email.body[:2500]}\n---\n"
                  + ("The attached image is the payment advice the email refers to.\n" if images else "")
                  + f"Extract this JSON:\n{SCHEMA}")
        text = self.llm.complete(prompt, model=self.s.model, max_tokens=self.s.max_tokens, system=SYSTEM,
                                 json_mode=True, temperature=0.0, images=images or None)
        data = _parse_json(text)
        if not data or not data.get("is_payment"):
            return None
        return self._to_remittance(ctx, item, data, scanned=bool(images))

    @staticmethod
    def _to_remittance(ctx: Context, item: Pending, data: dict, scanned: bool) -> Remittance | None:
        """Rebuild a plain-text advice and parse it with the same rules as any email, so
        references and amounts are interpreted identically whatever their source."""
        lines = []
        payer = data.get("payer") or ""
        if data.get("on_behalf_of"):
            lines.append(f"Paid on behalf of {data['on_behalf_of']}.")
        if data.get("is_promise"):
            lines.append("This payment will be released in the coming days.")
        refs = [str(r) for r in data.get("invoice_refs") or [] if r]
        for ref in refs:
            lines.append(f"Invoice {ref}" if ref.strip().isdigit() else str(ref))
        for po in data.get("po_refs") or []:
            lines.append(f"PO {po}")
        amount = _number(data.get("amount_paid_inr"))
        if amount:
            lines.append(f"Amount paid INR {amount:,.2f}")
        if data.get("paid_on"):
            lines.append(f"Paid on {data['paid_on']}")
        if data.get("utr"):
            lines.append(f"UTR {data['utr']}")
        for d in data.get("deductions") or []:
            kind = str(d.get("kind") or "other").replace("_", " ")
            word = {"tds": "TDS", "credit note": "credit note", "discount": "discount"}.get(kind, "deducted")
            amt, rate = _number(d.get("amount_inr")), _number(d.get("rate_pct"))
            ref = f" on {d['invoice_ref']}" if d.get("invoice_ref") else ""
            if amt:
                lines.append(f"{word} of Rs.{amt:,.2f}{ref}.")
            elif rate:
                lines.append(f"{word} @ {rate}%{ref}.")
        if data.get("part_payment") == "part":
            lines.append("This is part 1 of 2, balance to follow.")
        elif data.get("part_payment") == "final":
            lines.append("Final part, invoice now fully settled.")
        lines.append(payer)
        sent = item.email.sent
        paid_on = _iso(data.get("paid_on"))
        if paid_on and not (sent - timedelta(days=60) <= paid_on <= sent + timedelta(days=7)):
            paid_on = None  # a misread year/month must not move the payment far away
        synthetic = Email(item.email.id, item.email.sender, sent, None, "\n".join(lines))
        rem = RuleBasedReader(ctx).read(synthetic)
        if rem.customer_id is None:
            rem.customer_id = item.rules_view.customer_id
            owner = rem.on_behalf_of or rem.customer_id
            if owner:
                reader = RuleBasedReader(ctx)
                rem.po_invoice_ids = reader.po_refs(synthetic.body, owner)
        rem.paid_on = paid_on or rem.paid_on
        rem.origin = "scan" if scanned else "llm"
        return rem


def _unsure_customers(ctx: Context, decisions: list[Decision]) -> dict[str, list[date]]:
    """Customers with a group we did not auto-match, or a payment we could not place."""
    unsure: dict[str, list[date]] = {}
    placed = set()
    for d in decisions:
        placed.update(d.candidate.bank_ids)
        if d.outcome != Outcome.MATCH:
            owner = ctx.invoices[d.candidate.invoice_ids[0]].customer_id
            for b in d.candidate.bank_ids:
                unsure.setdefault(owner, []).append(ctx.bank[b].date)
    for f in ctx.facts.values():
        if f.is_payment_candidate and f.line.id not in placed:
            for c in f.customer_ids:
                unsure.setdefault(c, []).append(f.line.date)
    return unsure


def _parse_json(text: str) -> dict | None:
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.strip("`").split("\n", 1)[-1]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _number(x) -> float | None:
    try:
        v = float(str(x).replace(",", "").replace("₹", "").strip())
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _iso(x) -> date | None:
    try:
        return date.fromisoformat(str(x)[:10])
    except (TypeError, ValueError):
        return None
