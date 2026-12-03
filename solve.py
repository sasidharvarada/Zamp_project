"""Entry point required by the scorer: solve(data_dir, prices, llm) -> {"matches", "needs_review"}.

All logic lives in the `recon` package; see recon/pipeline.py for the stages.
Set RECON_AUDIT=path.jsonl to also write one auditable line of reasons per decided group.
Set RECON_NO_LLM=1 to run on rules alone.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from recon.audit import write_audit  # noqa: E402
from recon.decide import DEFAULT_PRICES  # noqa: E402
from recon.pipeline import Pipeline  # noqa: E402
from recon.sources.llm_reader import LlmReader  # noqa: E402


def solve(data_dir, prices, llm):
    prices = {**DEFAULT_PRICES, **(prices or {})}
    reader = None if os.environ.get("RECON_NO_LLM") else LlmReader(llm, prices)
    report = Pipeline(llm_reader=reader).run(data_dir, prices)
    audit_path = os.environ.get("RECON_AUDIT")
    if audit_path:
        write_audit(report, audit_path)
    return report.result()
