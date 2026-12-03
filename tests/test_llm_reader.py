"""The LLM reader with a stub model: no network, no spend."""

import json
import time
import unittest

from recon.pipeline import Pipeline
from recon.sources.llm_reader import LlmReader, LlmSettings

from tests.helpers import MiniLedger, group, groups

PRICES = {"correct_match": 500, "wrong_match": -2000, "review": -100, "review_was_right_bonus": 300,
          "llm_inr_multiplier": 100}


class StubLLM:
    api_key = "stub"

    def __init__(self, reply: dict | str, cost: float = 0.0004):
        self.reply = reply if isinstance(reply, str) else json.dumps(reply)
        self.cost = cost
        self.spent_usd = 0.0
        self.calls = []

    def complete(self, prompt, **kw):
        self.calls.append((prompt, kw))
        self.spent_usd += self.cost
        return self.reply


def scanned_batch_ledger() -> MiniLedger:
    """An anonymous transfer settling three invoices: ambiguous without the scan."""
    return (MiniLedger()
            .customer("C1", "Kalpa Healthcare Pvt Ltd", "KALPA HEALTHCARE")
            .invoice("I1", "C1", 540, 31860.00, "2027-01-08")
            .invoice("I2", "C1", 541, 82600.00, "2027-01-10")
            .invoice("I3", "C1", 542, 59004.72, "2027-01-12")
            .line("B1", "2027-01-14", "NEFT INWARD 742527662865", 173464.72)
            .email("m1", "Priya <priya@kalpa.example>", "2027-01-14",
                   "Kindly refer to the attached advice.\n\nPriya\nKalpa Healthcare Pvt Ltd",
                   attachment="m1_advice.jpg"))


ADVICE = {"is_payment": True, "is_promise": False, "payer": "Kalpa Healthcare Pvt Ltd", "on_behalf_of": None,
          "paid_on": "2027-01-14", "amount_paid_inr": 173464.72, "utr": None,
          "invoice_refs": ["inv 540", "KS-0541", "KS/27-28/0542"], "po_refs": [], "deductions": [],
          "part_payment": None}


class HangingLLM(StubLLM):
    """A provider that never answers in time (llm.py would retry for minutes)."""

    def complete(self, prompt, **kw):
        time.sleep(30)
        return self.reply


class LlmReaderTests(unittest.TestCase):
    def test_a_stuck_provider_cannot_blow_the_time_limit(self):
        reader = LlmReader(HangingLLM(ADVICE), PRICES, LlmSettings(collect_deadline_s=0.5))
        t0 = time.monotonic()
        result = Pipeline(llm_reader=reader).run(scanned_batch_ledger().write(), PRICES).result()
        self.assertLess(time.monotonic() - t0, 5)
        self.assertIn("needs_review", result)

    def test_scan_turns_an_uncertain_batch_into_a_match(self):
        data = scanned_batch_ledger().write()
        before = Pipeline().run(data, PRICES).result()
        self.assertNotIn(group(["B1"], ["I1", "I2", "I3"]), groups(before))
        llm = StubLLM(ADVICE)
        after = Pipeline(llm_reader=LlmReader(llm, PRICES)).run(data, PRICES).result()
        self.assertIn(group(["B1"], ["I1", "I2", "I3"]), groups(after))
        self.assertEqual(len(llm.calls), 1)
        self.assertTrue(llm.calls[0][1]["images"])  # the scan was attached

    def test_garbage_reply_is_harmless(self):
        data = scanned_batch_ledger().write()
        baseline = Pipeline().run(data, PRICES).result()
        result = Pipeline(llm_reader=LlmReader(StubLLM("not json at all"), PRICES)).run(data, PRICES).result()
        self.assertEqual(result, baseline)

    def test_nothing_uncertain_means_no_calls(self):
        m = (MiniLedger()
             .customer("C1", "Kalpa Healthcare Pvt Ltd", "KALPA HEALTHCARE")
             .invoice("I1", "C1", 540, 31860.55, "2027-01-08")
             .line("B1", "2027-01-09", "NEFT CR KALPA HEALTHCARE PVT LTD BILL 0540", 31860.55)
             .email("m1", "Priya <priya@kalpa.example>", "2027-01-09", "Advice attached.\n\nPriya\n"
                    "Kalpa Healthcare Pvt Ltd", attachment="m1_advice.jpg"))
        llm = StubLLM(ADVICE)
        Pipeline(llm_reader=LlmReader(llm, PRICES)).run(m.write(), PRICES)
        self.assertEqual(llm.calls, [])

    def test_budget_guard_stops_calls(self):
        llm = StubLLM(ADVICE, cost=0.2)
        reader = LlmReader(llm, PRICES, LlmSettings(budget_usd=0.3, workers=1, est_call_usd=0.2))
        data = scanned_batch_ledger()
        for k in range(2, 6):
            data.email(f"m{k}", "Priya <priya@kalpa.example>", "2027-01-14", "Advice attached.\n\nPriya\n"
                       "Kalpa Healthcare Pvt Ltd", attachment=f"m{k}_advice.jpg")
        Pipeline(llm_reader=reader).run(data.write(), PRICES)
        self.assertLessEqual(llm.spent_usd, 0.3 + 1e-9)

    def test_expensive_llm_is_not_used(self):
        harsh = {**PRICES, "llm_inr_multiplier": 300}
        llm = StubLLM(ADVICE)
        reader = LlmReader(llm, harsh, LlmSettings(est_call_usd=0.05))
        Pipeline(llm_reader=reader).run(scanned_batch_ledger().write(), harsh)
        self.assertEqual(llm.calls, [])


if __name__ == "__main__":
    unittest.main()
