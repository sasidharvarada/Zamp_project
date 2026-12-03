"""Read bank-statement descriptions into structured `BankFacts`, and find bounced payments.

The vocabulary below is ordinary Indian bank-statement language, not anything learned
from the dev data: extend these sets when a new bank format appears.
"""

from __future__ import annotations

import re
from datetime import timedelta

from ..context import Context
from ..models import BankFacts, BankLine, LineKind

CHANNEL_WORDS = frozenset("""
    NEFT RTGS IMPS UPI CR DR BY CLG CHQ CHEQUE TRF TRANSFER FROM TO INWARD OUTWARD PMT PAYMENT PAY
    BILL BILLS INV INVOICE INVOICES REF REFNO NO UTR SETL SETTLEMENT SETTL CREDIT ACH NACH ECS
    MOB IB NET BANKING SWIFT FT TT FCY INB WIRE AGAINST
""".split())
GATEWAYS = {"PAYU": "PayU", "RZP": "Razorpay", "RAZORPAY": "Razorpay", "CCAVENUE": "CCAvenue",
            "CCAV": "CCAvenue", "CASHFREE": "Cashfree", "PAYTM": "Paytm", "PHONEPE": "PhonePe",
            "STRIPE": "Stripe", "BILLDESK": "BillDesk", "PINELABS": "Pine Labs"}
NON_TRADE_WORDS = frozenset("""
    INTEREST INT REFUND INSURANCE CLAIM GST CBIC TDS ITR INCOMETAX DIVIDEND SALARY PERSONAL
    DEPOSIT RENT CASHBACK REVERSAL LOAN EMI
""".split())
RETURN_WORDS = frozenset("RTN RETURN RETURNED REVERSAL REVERSED BOUNCE BOUNCED UNPAID REJECT REJECTED".split())

_TOKEN_SPLIT = re.compile(r"[\s/\-*_:|,()#]+")
_INVOICE_NO = re.compile(r"\b[A-Z]{1,5}/\d{2}-\d{2}/(\d{2,6})\b")
_KEYWORD_SERIALS = re.compile(r"\b(?:BILL|INV|INVOICE|REF|INVNO)\b[\s.:#-]*((?:\d{2,6}[\s,&]*)+)")
_DIGITS = re.compile(r"\d{4,}")


def read_bank(ctx: Context) -> dict[str, BankFacts]:
    facts = {line.id: _read_line(ctx, line) for line in ctx.bank.values()}
    _mark_reversals(ctx, facts)
    return facts


def _read_line(ctx: Context, line: BankLine) -> BankFacts:
    text = line.description.upper()
    tokens = [t for t in _TOKEN_SPLIT.split(text) if t]
    words_upper = set(tokens)
    serials = _quoted_serials(text)
    numbers = frozenset(m.group(0) for m in _DIGITS.finditer(text))
    gateway = next((GATEWAYS[t] for t in tokens if t in GATEWAYS), None)

    po_hits: set[str] = set()
    for tok in tokens:
        if any(ch.isdigit() for ch in tok):
            po_hits |= ctx.invoices_for_po_token(tok)

    if line.amount < 0:
        kind, customers = LineKind.DEBIT, frozenset()
    else:
        kind, customers = _classify(ctx, tokens, words_upper)
    return BankFacts(line=line, kind=kind, customer_ids=customers, gateway=gateway,
                     invoice_serials=serials, po_invoice_ids=frozenset(po_hits), numbers=numbers)


def _quoted_serials(text: str) -> tuple[int, ...]:
    found = [int(m.group(1)) for m in _INVOICE_NO.finditer(text)]
    for m in _KEYWORD_SERIALS.finditer(text):
        found += [int(n) for n in re.findall(r"\d{2,6}", m.group(1))]
    return tuple(dict.fromkeys(found))


def _name_fragments(tokens: list[str]) -> list[str]:
    """Runs of consecutive name-like words, e.g. ['ZENITH LOGISTICS PRI']."""
    runs, current = [], []
    for tok in tokens:
        if tok.isalpha() and tok not in CHANNEL_WORDS and tok not in GATEWAYS:
            current.append(tok)
        elif current:
            runs.append(" ".join(current))
            current = []
    if current:
        runs.append(" ".join(current))
    return runs


def _classify(ctx: Context, tokens: list[str], words: set[str]) -> tuple[LineKind, frozenset[str]]:
    fragments = _name_fragments(tokens)
    best: frozenset[str] = frozenset()
    for frag in fragments:
        hit = ctx.resolver.resolve(frag)
        if hit and (not best or len(hit) < len(best)):
            best = hit
    if best:
        return LineKind.CUSTOMER_NAMED, best
    if words & NON_TRADE_WORDS:
        return LineKind.NON_TRADE, frozenset()
    if any(len(f.replace(" ", "")) >= 3 for f in fragments):
        return LineKind.UNKNOWN_PARTY, frozenset()
    return LineKind.REFERENCE_ONLY, frozenset()


def _mark_reversals(ctx: Context, facts: dict[str, BankFacts]) -> None:
    """A debit that returns an earlier credit (same amount, shortly after) voids both.

    Prefer the credit whose reference numbers overlap the debit's ('RTN 058837' returns
    'IMPS-642526058837-...'). Without such a link, take the most recent customer payment of
    that amount, and flag the other same-amount credits as at risk: we cannot tell which one
    bounced, so none of them should be auto-matched.
    """
    credits = sorted((f for f in facts.values() if f.line.amount > 0), key=lambda f: f.line.date)
    debits = sorted((f for f in facts.values() if f.line.amount < 0), key=lambda f: f.line.date)
    for debit in debits:
        is_return = bool(set(_TOKEN_SPLIT.split(debit.line.description.upper())) & RETURN_WORDS)
        options = [c for c in credits
                   if c.reversed_by is None
                   and abs(c.line.amount + debit.line.amount) < 0.005
                   and debit.line.date - timedelta(days=45) <= c.line.date <= debit.line.date]
        if not options:
            continue
        linked = [c for c in options if _numbers_overlap(c.numbers, debit.numbers)]
        if linked:
            linked[-1].reversed_by = debit.line.id
            continue
        if not is_return:
            continue
        payments = [c for c in options if c.kind in (LineKind.CUSTOMER_NAMED, LineKind.REFERENCE_ONLY)
                    and c.line.date < debit.line.date] or options
        chosen = payments[-1]
        chosen.reversed_by = debit.line.id
        for other in options:
            if other is not chosen:
                other.bounce_chance = max(other.bounce_chance, 1.0 / len(options))
                other.bounce_debit = debit.line.id


def _numbers_overlap(a: frozenset[str], b: frozenset[str]) -> bool:
    for x in a:
        for y in b:
            short, long_ = sorted((x, y), key=len)
            if len(short) >= 5 and (long_.endswith(short) or short[-6:] == long_[-6:]):
                return True
    return False
