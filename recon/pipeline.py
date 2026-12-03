"""The orchestration. It knows the order of the stages and nothing about their insides:
new behaviours plug in as readers, generators, evidence rules or amount rules.

    load -> read remittances with rules -> read bank lines -> link remittances to lines
         -> generate candidates -> gather evidence -> assign (competition-aware) -> decide
    then, only if an LLM reader is configured and it is worth the money:
         read the scans/emails that could change an uncertain decision -> score again
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from .context import Context
from .decide import assign, decide
from .evidence.amount import AmountEvidence
from .evidence.rules import (EvidenceRule, PayerEvidence, Prior, ReferenceEvidence, RemittanceEvidence,
                             StructureEvidence, TimingEvidence)
from .generators.core import GENERATORS, Generator
from .generators.index import Index
from .group import GroupView
from .models import Candidate, Decision, Outcome, Remittance
from .policy import DEFAULT_POLICY, Policy
from .sources.bank import read_bank
from .sources.linking import learn_relationships, link_remittances
from .sources.llm_reader import LlmReader, Pending
from .sources.remittances import RuleBasedReader, load_emails, standing_adjustments

# Order matters: later rules read earlier evidence (timing forgives lateness that a
# reference explains; structure forgives batches that a reference lists).
EVIDENCE_RULES: list[EvidenceRule] = [
    Prior(), AmountEvidence(), PayerEvidence(), ReferenceEvidence(), RemittanceEvidence(),
    TimingEvidence(), StructureEvidence(),
]


@dataclass
class RunReport:
    decisions: list[Decision]
    timings: dict[str, float] = field(default_factory=dict)
    stats: dict[str, int] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)

    def result(self) -> dict:
        matches, review = [], []
        for d in self.decisions:
            group = {"bank_ids": list(d.candidate.bank_ids), "invoice_ids": list(d.candidate.invoice_ids)}
            if d.outcome == Outcome.MATCH:
                matches.append(group)
            elif d.outcome == Outcome.REVIEW:
                review.append(group)
        return {"matches": matches, "needs_review": review}


class Pipeline:
    def __init__(self, policy: Policy = DEFAULT_POLICY, generators: list[Generator] | None = None,
                 evidence_rules: list[EvidenceRule] | None = None, llm_reader: LlmReader | None = None):
        self.policy = policy
        self.generators = generators or GENERATORS
        self.evidence_rules = evidence_rules or EVIDENCE_RULES
        self.llm_reader = llm_reader
        self.ctx: Context | None = None

    def run(self, data_dir: str, prices: dict) -> RunReport:
        timings: dict[str, float] = {}
        clock = time.perf_counter()

        def lap(stage: str) -> None:
            nonlocal clock
            now = time.perf_counter()
            timings[stage] = round(now - clock, 3)
            clock = now

        ctx = Context.load(data_dir, self.policy)
        ctx.standing_adjustments = {c.id: adj for c in ctx.customers.values()
                                    if (adj := standing_adjustments(c.notes))}
        ctx.remittances, pending = self._read_with_rules(ctx)
        lap("load+read")
        generated, viable, decisions = self._score(ctx, prices)
        lap("score")
        log: list[str] = [f"skipped unreadable input: {', '.join(ctx.skipped_rows[:20])}"] if ctx.skipped_rows else []
        if self.llm_reader and pending:
            rules_only = (list(ctx.remittances), generated, viable, decisions)
            try:
                wanted = self.llm_reader.worth_reading(ctx, pending, decisions)
                extra = self.llm_reader.read_many(ctx, wanted)
                lap("llm")
                if extra:
                    ctx.remittances = ctx.remittances + extra
                    generated, viable, decisions = self._score(ctx, prices)
                    lap("rescore")
            except Exception as e:  # the LLM stage is optional: fall back to the rules-only result
                log.append(f"llm stage failed ({type(e).__name__}); using the rules-only result")
                ctx.remittances, generated, viable, decisions = rules_only
                self._score_links_only(ctx)
            log += self.llm_reader.log
        stats = {"candidates": generated, "viable": len(viable),
                 "remittances": len(ctx.remittances), "linked_lines": len(ctx.remittance_links)}
        for d in decisions:
            stats[d.outcome.value] = stats.get(d.outcome.value, 0) + 1
        self.ctx = ctx
        return RunReport(decisions, timings, stats, log)

    # ------------------------------------------------------------------ stages

    @staticmethod
    def _read_with_rules(ctx: Context) -> tuple[list[Remittance], list[Pending]]:
        reader = RuleBasedReader(ctx)
        read, pending = [], []
        for email in load_emails(ctx.data_dir):
            rem = reader.read(email)
            if reader.needs_llm(email, rem):
                pending.append(Pending(email, rem))
            if reader.is_payment_related(rem):
                read.append(rem)
        return read, pending

    def _score(self, ctx: Context, prices: dict) -> tuple[int, list[Candidate], list[Decision]]:
        """Returns (candidates generated, viable candidates, decisions). Vetoed candidates
        are dropped as soon as they are assessed, so memory follows the viable set."""
        learn_relationships(ctx, ctx.remittances)
        ctx.facts = read_bank(ctx)  # after remittances: emails can teach new payer names
        ctx.remittance_links = link_remittances(ctx)
        generated = self.generate(ctx)
        total = len(generated)
        viable = []
        for cand in generated:
            self.assess(ctx, cand)
            if cand.vetoed is None:
                viable.append(cand)
        del generated
        return total, viable, decide(assign(viable, self.policy.competition_temperature), prices)

    @staticmethod
    def _score_links_only(ctx: Context) -> None:
        """Restore the indexes that match the rules-only remittances (for audits/diagnostics)."""
        learn_relationships(ctx, ctx.remittances)
        ctx.facts = read_bank(ctx)
        ctx.remittance_links = link_remittances(ctx)

    def generate(self, ctx: Context) -> list[Candidate]:
        ix = Index(ctx)
        seen: dict[tuple, Candidate] = {}
        for gen in self.generators:
            for bank_ids, invoice_ids in gen.generate(ix):
                key = (frozenset(bank_ids), frozenset(invoice_ids))
                if key not in seen:
                    seen[key] = Candidate(tuple(sorted(bank_ids)), tuple(sorted(invoice_ids)), gen.name)
        return list(seen.values())

    def assess(self, ctx: Context, cand: Candidate) -> None:
        view = GroupView(ctx, cand)
        for rule in self.evidence_rules:
            rule.assess(view, cand)
            if cand.vetoed:
                return
