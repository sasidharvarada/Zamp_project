# Payment-to-invoice reconciliation engine

`solve.py` is a thin entry point; the engine is the `recon` package (standard library only).

## Pipeline

```
load CSVs + emails
  -> read emails with rules            (sources/remittances.py)   -> Remittance claims
  -> read bank descriptions            (sources/bank.py)           -> BankFacts, bounces
  -> link claims to bank lines         (sources/linking.py)        UTR / amount / reference
  -> generate candidate groups         (generators/core.py)        single, batch, split, from-remittance
  -> gather evidence per candidate     (evidence/amount.py, evidence/rules.py)
  -> assign, competition-aware         (decide.py)                 each line / invoice used once
  -> decide from the price sheet       (decide.py)                 match / review / skip by expected ₹
  [if worth it] read scans & hard emails with the LLM (sources/llm_reader.py) -> score again
```

## Extension points (add a class, register it; the orchestration does not change)

| To support...                               | Add a...         | In                       |
|---------------------------------------------|------------------|--------------------------|
| a new legitimate reason an amount differs   | `AmountRule`     | `evidence/amount.py`     |
| a new signal for or against a match         | `EvidenceRule`   | `evidence/rules.py`      |
| a new shape of settlement                   | `Generator`      | `generators/core.py`     |
| a new bank description vocabulary           | word sets        | `sources/bank.py`        |
| a new deduction wording in emails           | pattern          | `sources/remittances.py` |
| different risk appetite / tolerances        | numbers          | `policy.py`              |

## Scoring model

Every rule adds a weighted, human-readable `Evidence` (log-odds). The sum gives a
probability; competing explanations of the same bank line or invoice share probability
mass (softmax); bounce uncertainty multiplies it down. The outcome is the one with the
highest expected value under the supplied `prices`, so the same engine becomes more
cautious when wrong matches cost more, and stops reviewing when reviews cannot pay off.

## Audit trail

`RECON_AUDIT=audit.jsonl python run.py` writes, for every decided group, the outcome,
probability, expected value and every reason for and against it.

## Tools

| Command | Purpose |
|---|---|
| `python runner.py [data_dir] [--out result.json]` | run solve() end to end (LLM only if a key is set) |
| `python -m unittest discover -s tests -t .` | parsing, scenarios (TDS batch, credit note, on-behalf-of, traps), LLM reader with a stub, dev regression |
| `python tools/evaluate.py [--data D --answers A]` | score under four price sheets |
| `python tools/calibration.py [--data D --answers A]` | are probabilities honest? |
| `python tools/diagnose.py [--data D --answers A]` | why each wrong / missed group happened |
| `python tools/synth.py --out D --scale 19` | synthetic 19x dataset with ground truth and traps |
