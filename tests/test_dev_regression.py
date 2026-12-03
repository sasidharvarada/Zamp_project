"""Guard rails on the dev set: no wrong matches, nothing invalid, fast."""

import json
import os
import time
import unittest

from recon.pipeline import Pipeline

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class DevRegression(unittest.TestCase):
    def test_no_wrong_matches_and_no_reuse(self):
        data = os.path.join(HERE, "data")
        if not os.path.isdir(data):
            self.skipTest("dev data not present")
        with open(os.path.join(HERE, "answers_dev.json")) as f:
            truth = {(frozenset(g["bank_ids"]), frozenset(g["invoice_ids"])) for g in json.load(f)["groups"]}
        t0 = time.perf_counter()
        result = Pipeline().run(data, {}).result()
        self.assertLess(time.perf_counter() - t0, 10)
        matches = {(frozenset(g["bank_ids"]), frozenset(g["invoice_ids"])) for g in result["matches"]}
        self.assertEqual(matches - truth, set(), "wrong matches on dev")
        self.assertGreaterEqual(len(matches), 85)
        seen = []
        for g in result["matches"] + result["needs_review"]:
            seen += g["bank_ids"] + g["invoice_ids"]
        self.assertEqual(len(seen), len(set(seen)), "a bank line or invoice is used twice")


if __name__ == "__main__":
    unittest.main()
