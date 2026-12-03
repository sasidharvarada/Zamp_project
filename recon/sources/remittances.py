"""Turn customer emails into structured `Remittance` claims with regular expressions.

Emails are written by people and are often wrong (a wrong invoice number, a rounded
amount), so a Remittance is *evidence*, never ground truth: the scorer weighs it against the
bank line. Scanned advices and emails these rules cannot read are handed to an LLM reader
(see llm_reader.py) that fills the same structure.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import date

from ..context import Context
from ..models import Adjustment, AdjustmentKind, Remittance, SplitHint
from ..text import find_payment_date, parse_date, parse_inr_amounts

_HEADER = re.compile(r"^(From|Date|Attachment|Subject|To):\s*(.*)$", re.IGNORECASE)
_DOMAIN = re.compile(r"@([A-Za-z0-9-]+)\.")
_FULL_INVOICE_NO = re.compile(r"\b[A-Z]{1,5}/\d{2}-\d{2}/(\d{2,6})\b", re.IGNORECASE)
_SHORT_INVOICE_NO = re.compile(r"\b(?!PO\b)[A-Z]{2,5}-(\d{3,6})\b")
_KEYWORD_SERIAL = re.compile(
    r"(?:\binv(?:oice)?s?\b|\bbills?\b|\bref(?:erence)?\b)\.?\s*(?:no\.?|number|num)?\s*[:#]?\s*(\d{3,6})\b"
    r"|#\s?(\d{3,6})\b",
    re.IGNORECASE)
_SERIAL_LIST = re.compile(r"(?:\binv(?:oice)?s?\b|\bbills?\b)\.?\s*(?:no\.?|nos\.?)?\s*((?:\d{3,6}\s*(?:,|and|&)\s*)+\d{3,6})",
                          re.IGNORECASE)
_PO_LIKE = re.compile(r"\b[A-Z0-9][A-Z0-9/-]{4,}\b", re.IGNORECASE)
_UTR = re.compile(r"\b\d{10,22}\b")
_PROMISE = re.compile(
    r"will be (?:released|paid|processed|transferred|remitted|made)|in the coming days|"
    r"approved and will|shall be (?:paid|released)|scheduled for|is being processed", re.IGNORECASE)
_PAID = re.compile(r"\b(?:paid|has been made|have made|completed|transferred|processed|credited|remitted|"
                   r"settled|done)\b", re.IGNORECASE)
_SPLIT_PART = re.compile(r"part\s*1\s*of\s*\d|first (?:part|instal?lment|tranche)|balance (?:will|to) follow|"
                         r"partial payment|part[- ]payment", re.IGNORECASE)
_SPLIT_FINAL = re.compile(r"final (?:part|instal?lment|tranche|payment)|(?:now )?fully settled|"
                          r"remaining balance|balance payment|part\s*2\s*of\s*2", re.IGNORECASE)
_ON_BEHALF = re.compile(r"on behalf of\s+([A-Z][A-Za-z0-9&.' ]{3,60})", re.IGNORECASE)
_SENTENCE = re.compile(r"[^.\n]+(?:\.\d+[^.\n]*)*")
_RATE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_ADJUSTMENT_WORDS: list[tuple[AdjustmentKind, re.Pattern[str]]] = [
    (AdjustmentKind.TDS, re.compile(r"\bTDS\b|tax deducted at source|withholding tax|u/s\s*194", re.IGNORECASE)),
    (AdjustmentKind.CREDIT_NOTE, re.compile(r"credit note|\bCN\b", re.IGNORECASE)),
    (AdjustmentKind.DISCOUNT, re.compile(r"discount", re.IGNORECASE)),
    (AdjustmentKind.SHORT_PAYMENT, re.compile(r"short[- ]?paid|short payment|deducted|withheld|less(?:ed)? by",
                                              re.IGNORECASE)),
]
_QUESTION = re.compile(r"\?|kya\b|could you|can you|kindly (?:share|provide|send)|please (?:share|provide|send)",
                       re.IGNORECASE)
_MONTH_NAMES = {
    "jan": "january", "feb": "february", "mar": "march", "apr": "april", "may": "may", "jun": "june",
    "jul": "july", "aug": "august", "sep": "september", "oct": "october", "nov": "november", "dec": "december"}


@dataclass
class Email:
    id: str
    sender: str
    sent: date
    attachment: str | None
    body: str

    @property
    def domain(self) -> str | None:
        m = _DOMAIN.search(self.sender)
        return m.group(1) if m else None


def load_emails(data_dir: str) -> list[Email]:
    folder = os.path.join(data_dir, "remittances")
    if not os.path.isdir(folder):
        return []
    out = []
    for name in sorted(os.listdir(folder)):
        if name.endswith(".txt"):
            with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as f:
                out.append(_parse_email(name[:-4], f.read()))
    return out


def _parse_email(email_id: str, raw: str) -> Email:
    headers: dict[str, str] = {}
    lines = raw.splitlines()
    i = 0
    while i < len(lines) and (m := _HEADER.match(lines[i])):
        headers[m.group(1).lower()] = m.group(2).strip()
        i += 1
    sent = parse_date(headers.get("date", "")) or date(1970, 1, 1)
    return Email(email_id, headers.get("from", ""), sent, headers.get("attachment") or None,
                 "\n".join(lines[i:]).strip())


# --------------------------------------------------------------------------- rules reader


class RuleBasedReader:
    """Reads the common, regular email shapes. Reports what it could not read."""

    def __init__(self, ctx: Context):
        self.ctx = ctx

    def customer_of(self, email: Email) -> str | None:
        hit = self.ctx.resolver.resolve_in_text(email.body)
        if len(hit) == 1:
            return next(iter(hit))
        if email.domain:
            by_domain = self.ctx.resolver.resolve(email.domain)
            if len(by_domain) == 1:
                return next(iter(by_domain))
        return None

    def read(self, email: Email) -> Remittance:
        body = email.body
        customer = self.customer_of(email)
        rem = Remittance(source_id=email.id, sent=email.sent, customer_id=customer)
        rem.amounts = parse_inr_amounts(body)
        rem.utrs = set(_UTR.findall(body))
        rem.paid_on = find_payment_date(body, email.sent)
        rem.is_promise = bool(_PROMISE.search(body)) and not _SPLIT_FINAL.search(body)
        if _SPLIT_FINAL.search(body):
            rem.split = SplitHint.FINAL
        elif _SPLIT_PART.search(body):
            rem.split = SplitHint.PART
        rem.adjustments = parse_adjustments(body)
        m = _ON_BEHALF.search(body)
        if m:
            other = self.ctx.resolver.resolve(m.group(1))
            if len(other) == 1 and other != {customer}:
                rem.on_behalf_of = next(iter(other))
        owner = rem.on_behalf_of or customer
        rem.invoice_serials = quoted_serials(body)
        if owner:
            rem.po_invoice_ids = self.po_refs(body, owner)
            rem.described_invoice_ids = self._described(body, owner)
        return rem

    def is_payment_related(self, rem: Remittance) -> bool:
        return bool(rem.amounts or rem.invoice_serials or rem.po_invoice_ids or rem.utrs
                    or rem.described_invoice_ids)

    def needs_llm(self, email: Email, rem: Remittance) -> bool:
        """Hand to the LLM what rules cannot be trusted with: attachments, and emails that
        talk about money but whose customer, amount or deductions we could not pin down."""
        if email.attachment:
            return True
        talks_money = bool(_PAID.search(email.body)) and not _QUESTION.search(email.body[:200])
        if not talks_money:
            return False
        if rem.customer_id is None:
            return True
        mentions_deduction = any(p.search(email.body) for _, p in _ADJUSTMENT_WORDS)
        return mentions_deduction and not rem.adjustments

    def po_refs(self, body: str, customer_id: str) -> set[str]:
        own = {i.id for i in self.ctx.invoices_by_customer.get(customer_id, [])}
        hits: set[str] = set()
        for tok in _PO_LIKE.findall(body):
            if any(ch.isdigit() for ch in tok) and not _UTR.fullmatch(tok):
                hits |= self.ctx.invoices_for_po_token(tok) & own
        return hits

    def _described(self, body: str, customer_id: str) -> set[str]:
        """Invoices whose description ('Pallet hire - Kolkata - Jul 2026') the email paraphrases."""
        text = body.lower()
        hits = set()
        for inv in self.ctx.invoices_by_customer.get(customer_id, []):
            parts = [p.strip().lower() for p in inv.description.split(" - ") if p.strip()]
            if len(parts) < 2 or not all(_mentions(text, p) for p in parts):
                continue
            hits.add(inv.id)
        return hits


def _mentions(text: str, part: str) -> bool:
    words = part.split()
    if len(words) == 2 and words[0][:3] in _MONTH_NAMES and words[1].isdigit():  # 'jul 2026'
        return bool(re.search(rf"\b(?:{words[0][:3]}|{_MONTH_NAMES[words[0][:3]]})\b", text))
    return all(re.search(rf"\b{re.escape(w)}\b", text) for w in words)


def quoted_serials(text: str) -> set[int]:
    found: set[int] = set()
    for m in _FULL_INVOICE_NO.finditer(text):
        found.add(int(m.group(1)))
    for m in _SHORT_INVOICE_NO.finditer(text):
        found.add(int(m.group(1)))
    for m in _KEYWORD_SERIAL.finditer(text):
        found.add(int(m.group(1) or m.group(2)))
    for m in _SERIAL_LIST.finditer(text):
        found |= {int(n) for n in re.findall(r"\d{3,6}", m.group(1))}
    return found


def parse_adjustments(text: str) -> list[Adjustment]:
    """Deductions stated in a sentence: '2% early-payment discount of Rs.6,709.53',
    'TDS @ 2% u/s 194C deducted', 'less credit note CN-12 for Rs 4,000'."""
    out: list[Adjustment] = []
    for sentence in _SENTENCE.findall(text):
        kind = next((k for k, p in _ADJUSTMENT_WORDS if p.search(sentence)), None)
        if kind is None or _QUESTION.search(sentence):
            continue
        amounts = sorted(m.value for m in parse_inr_amounts(sentence))
        rate_m = _RATE.search(sentence)
        rate = float(rate_m.group(1)) / 100 if rate_m else None
        serials = quoted_serials(sentence)
        serial = next(iter(serials)) if len(serials) == 1 else None
        if amounts:
            # the deduction is the smallest figure; larger ones are the invoice total / net paid
            out.append(Adjustment(kind, amount=amounts[0], rate=rate, invoice_serial=serial))
        elif rate is not None and 0 < rate < 0.35:
            out.append(Adjustment(kind, rate=rate, on_pre_tax_base=kind == AdjustmentKind.TDS,
                                  invoice_serial=serial))
    return out


def standing_adjustments(notes: str) -> list[Adjustment]:
    """Contract notes such as 'Customer deducts TDS @2% u/s 194C' apply to every payment."""
    return [a for a in parse_adjustments(notes or "") if a.rate is not None and a.amount is None]
