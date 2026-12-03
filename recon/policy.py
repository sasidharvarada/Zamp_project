"""Every tunable number in one place.

Tolerances come from the business rules in the brief; weights are log-odds contributions
that a finance lead can read ("a matching PO number is worth +3"). Nothing here is keyed to
a particular customer, invoice or amount.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Tolerances:
    bank_fee_inr: float = 50.0
    gateway_fee_pct: float = 0.025
    fx_spread_pct: float = 0.005
    fx_rate_window_days: int = 1
    window_before_due_days: int = 3
    window_after_due_days: int = 15
    split_max_days: int = 30
    batch_max_invoices: int = 4
    batch_max_due_span_days: int = 45
    gst_rate: float = 0.18  # TDS is levied on the pre-GST base
    remittance_link_days_before: int = 10  # payment may precede the email by this much
    remittance_link_days_after: int = 4


@dataclass(frozen=True)
class Weights:
    prior: float = -0.5  # calibrated: see tools/calibration.py; kept slightly under-confident on purpose
    # amount
    amount_exact: float = 2.0
    amount_distinctive: float = 1.0  # exact match on an amount with paise / not a round figure
    amount_bank_fee: float = 1.5
    amount_fx: float = 1.5
    amount_gateway: float = 1.5
    amount_explained: float = 2.0
    # who paid
    payer_named: float = 2.5
    payer_reference_only: float = -0.5
    payer_unknown_party: float = -4.0
    # references
    ref_invoice_all: float = 3.0
    ref_invoice_partial: float = -1.0
    ref_invoice_other: float = -3.0
    ref_po: float = 3.0
    # timing
    in_window: float = 0.5
    outside_window: float = 2.0  # stepping outside the usual window, before per-day cost
    late_per_day: float = 0.15
    late_cap: float = 4.0
    # remittances
    remit_utr: float = 2.5
    remit_amount: float = 1.5
    remit_invoice_ref: float = 1.5
    remit_description: float = 1.0
    remit_split_hint: float = 2.0
    remit_conflict: float = -1.0
    # structure
    batch_extra_invoice: float = -0.6  # combinatorial chance of a subset summing up
    split_base: float = -1.5


@dataclass(frozen=True)
class Policy:
    tolerances: Tolerances = field(default_factory=Tolerances)
    weights: Weights = field(default_factory=Weights)
    # competing explanations of one bank line share probability mass (softmax temperature)
    competition_temperature: float = 1.0
    # LLM budget: hard ceiling well below the $0.50 per-run cap
    llm_budget_usd: float = 0.30


DEFAULT_POLICY = Policy()
