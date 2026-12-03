"""Domain types shared by every stage of the pipeline.

Everything here is a plain, typed value object. Stages communicate only through these
types and the `Context` (see context.py), so a new plugin never needs to know how another
plugin works internally.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from enum import Enum


# --------------------------------------------------------------------------- master data


@dataclass(frozen=True)
class Customer:
    id: str
    legal_name: str
    aliases: tuple[str, ...]
    trading_names: tuple[str, ...]
    notes: str


@dataclass(frozen=True)
class Invoice:
    id: str
    customer_id: str
    number: str  # e.g. "KS/26-27/0410"
    serial: int | None  # trailing number of `number`, e.g. 410
    po_number: str
    description: str
    amount: float  # in `currency`
    currency: str
    invoice_date: date
    due_date: date


class LineKind(str, Enum):
    CUSTOMER_NAMED = "customer_named"  # description names a known customer (or trading name)
    REFERENCE_ONLY = "reference_only"  # only channel words and numbers: payer unknown
    UNKNOWN_PARTY = "unknown_party"  # names someone who is not a known customer
    NON_TRADE = "non_trade"  # interest, refunds, insurance, tax refunds ...
    DEBIT = "debit"


@dataclass(frozen=True)
class BankLine:
    id: str
    date: date
    description: str
    amount: float  # INR, credits positive


@dataclass
class BankFacts:
    """What we could read out of one bank line's free-text description."""

    line: BankLine
    kind: LineKind
    customer_ids: frozenset[str] = frozenset()
    gateway: str | None = None
    invoice_serials: tuple[int, ...] = ()  # serials quoted in the description
    po_invoice_ids: frozenset[str] = frozenset()  # invoices whose PO number is quoted
    numbers: frozenset[str] = frozenset()  # every digit run (UTRs, cheque numbers ...)
    reversed_by: str | None = None  # id of the debit line that bounced this credit
    bounce_chance: float = 0.0  # a same-amount return exists that may be for this credit
    bounce_debit: str | None = None

    @property
    def is_payment_candidate(self) -> bool:
        return self.line.amount > 0 and self.reversed_by is None and self.kind != LineKind.NON_TRADE


# --------------------------------------------------------------------------- remittances


class AdjustmentKind(str, Enum):
    DISCOUNT = "discount"
    TDS = "tds"
    CREDIT_NOTE = "credit_note"
    SHORT_PAYMENT = "short_payment"
    OTHER = "other"


@dataclass(frozen=True)
class Adjustment:
    """A deduction the customer says it took (amount in INR, or a rate on the base)."""

    kind: AdjustmentKind
    amount: float | None = None
    rate: float | None = None  # e.g. 0.02 for "TDS @ 2%"
    on_pre_tax_base: bool = True  # TDS is levied on the value before GST
    invoice_serial: int | None = None


@dataclass(frozen=True)
class Money:
    value: float
    tolerance: float = 0.01  # "Rs 0.52 lakh" is only precise to +-500


class SplitHint(str, Enum):
    PART = "part"  # "part 1 of 2", "balance to follow"
    FINAL = "final"  # "final part", "now fully settled"


@dataclass
class Remittance:
    """A customer's statement about a payment, from an email body or a scanned advice."""

    source_id: str
    sent: date
    customer_id: str | None
    amounts: list[Money] = field(default_factory=list)
    invoice_serials: set[int] = field(default_factory=set)
    po_invoice_ids: set[str] = field(default_factory=set)
    described_invoice_ids: set[str] = field(default_factory=set)  # "July pallet hire, Kolkata"
    utrs: set[str] = field(default_factory=set)
    paid_on: date | None = None
    is_promise: bool = False  # "will be released": not evidence that money arrived
    adjustments: list[Adjustment] = field(default_factory=list)
    split: SplitHint | None = None
    on_behalf_of: str | None = None  # customer id of the entity whose invoices are paid
    origin: str = "rules"  # rules | llm | scan


@dataclass(frozen=True)
class RemittanceLink:
    """A remittance that appears to describe a particular bank line, and why we think so."""

    remittance: Remittance
    by_utr: bool
    by_amount: bool
    by_reference: bool = False  # names invoices of the payer, and the line is from that payer


# --------------------------------------------------------------------------- candidates


@dataclass(frozen=True)
class Evidence:
    """One auditable reason for (positive weight) or against (negative) a candidate.

    Weights are log-odds contributions, so they add up and convert to a probability.
    """

    rule: str
    weight: float
    detail: str


@dataclass
class Candidate:
    bank_ids: tuple[str, ...]
    invoice_ids: tuple[str, ...]
    origin: str  # name of the generator that proposed it
    evidence: list[Evidence] = field(default_factory=list)
    vetoed: str | None = None  # set when a rule proves the candidate impossible
    survival: float = 1.0  # probability the payment itself stands (e.g. did not bounce)
    probability: float = 0.0

    @property
    def key(self) -> tuple[frozenset[str], frozenset[str]]:
        return frozenset(self.bank_ids), frozenset(self.invoice_ids)

    @property
    def score(self) -> float:
        return sum(e.weight for e in self.evidence)

    def add(self, rule: str, weight: float, detail: str) -> None:
        self.evidence.append(Evidence(rule, weight, detail))

    def veto(self, reason: str) -> None:
        self.vetoed = self.vetoed or reason

    def raw_probability(self) -> float:
        return 1.0 / (1.0 + math.exp(-self.score))


class Outcome(str, Enum):
    MATCH = "match"
    REVIEW = "review"
    SKIP = "skip"


@dataclass
class Decision:
    candidate: Candidate
    outcome: Outcome
    expected_value: float
    alternatives: int = 0
