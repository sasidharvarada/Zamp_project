"""An audit trail a finance team can read: for every decided group, the outcome, the
probability, the expected value under the price sheet and every reason for and against."""

from __future__ import annotations

import json

from .pipeline import RunReport


def decision_record(d) -> dict:
    c = d.candidate
    return {
        "outcome": d.outcome.value,
        "bank_ids": list(c.bank_ids),
        "invoice_ids": list(c.invoice_ids),
        "probability": round(c.probability, 4),
        "expected_value_inr": round(d.expected_value, 1),
        "rival_explanations": d.alternatives,
        "proposed_by": c.origin,
        "reasons": [f"{e.weight:+.2f} {e.rule}: {e.detail}" for e in c.evidence],
    }


def write_audit(report: RunReport, path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"timings_s": report.timings, "stats": report.stats}) + "\n")
        for d in report.decisions:
            f.write(json.dumps(decision_record(d), ensure_ascii=False) + "\n")
