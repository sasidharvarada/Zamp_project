"""End-to-end behaviour on small hand-built ledgers (rules only, no LLM)."""

import unittest

from recon.pipeline import Pipeline

from tests.helpers import MiniLedger, group, groups

PRICES = {"correct_match": 500, "wrong_match": -2000, "review": -100, "review_was_right_bonus": 300,
          "llm_inr_multiplier": 100}


def run(ledger: MiniLedger) -> dict:
    return Pipeline().run(ledger.write(), PRICES).result()


class TdsMultiInvoiceSettlement(unittest.TestCase):
    """High-impact scenario: one transfer settles three invoices net of 2% TDS (on the
    pre-GST value), with no references on the bank line; only the email explains it."""

    def ledger(self, email: bool = True) -> MiniLedger:
        m = (MiniLedger()
             .customer("C1", "Garnet Steel Pvt Ltd", "GARNET STEEL")
             .customer("C2", "Onyx Foods Ltd", "ONYX FOODS")
             .invoice("I1", "C1", 101, 118000.00, "2027-01-10")
             .invoice("I2", "C1", 102, 59000.00, "2027-01-12")
             .invoice("I3", "C1", 103, 35400.00, "2027-01-15")
             .invoice("I4", "C2", 104, 35400.00, "2027-01-15"))
        tds = round(0.02 * (118000 + 59000 + 35400) / 1.18, 2)  # 3,600.00
        m.line("B1", "2027-01-18", "NEFT CR GARNET STEEL", 118000 + 59000 + 35400 - tds)
        if email:
            m.email("m1", "Ravi <ravi@garnet.example>", "2027-01-18",
                    "Dear Accounts Team,\n\nWe have released payment for KS/27-28/0101, KS/27-28/0102 and "
                    "KS/27-28/0103. Net amount INR 2,08,800.00 after deducting TDS of Rs.3,600.00 u/s 194C.\n\n"
                    "Regards,\nRavi\nGarnet Steel Pvt Ltd")
        return m

    def test_email_explained_tds_batch_is_matched(self):
        self.assertIn(group(["B1"], ["I1", "I2", "I3"]), groups(run(self.ledger())))

    def test_without_the_email_the_short_payment_is_not_forced(self):
        result = run(self.ledger(email=False))
        self.assertNotIn(group(["B1"], ["I1", "I2", "I3"]), groups(result))
        self.assertFalse(any("B1" in g[0] for g in groups(result)))

    def test_standing_tds_terms_from_contract_notes(self):
        m = (MiniLedger()
             .customer("C1", "Garnet Steel Pvt Ltd", "GARNET STEEL",
                       notes="Customer deducts TDS @ 2% u/s 194C on the pre-GST value.")
             .invoice("I1", "C1", 101, 118000.00, "2027-01-10")
             .line("B1", "2027-01-12", "RTGS CR-742500000001-GARNET STEEL PVT LTD-REF 0101", 118000 - 2000))
        self.assertIn(group(["B1"], ["I1"]), groups(run(m)))


class CreditNoteDeduction(unittest.TestCase):
    def test_credit_note_amount_explains_short_payment(self):
        m = (MiniLedger()
             .customer("C1", "Helix Pharma Ltd", "HELIX PHARMA")
             .invoice("I1", "C1", 201, 100300.00, "2027-01-10")
             .line("B1", "2027-01-11", "NEFT CR HELIX PHARMA BILL 0201", 100300.00 - 12500.00)
             .email("m1", "Asha <asha@helix.example>", "2027-01-11",
                    "Paid KS/27-28/0201 today. We have adjusted credit note CN-77 for Rs.12,500.00 "
                    "against this invoice.\n\nAsha\nHelix Pharma Ltd"))
        self.assertIn(group(["B1"], ["I1"]), groups(run(m)))


class PaymentOnBehalfOfGroupCompany(unittest.TestCase):
    def test_parent_pays_subsidiary_invoice_when_email_says_so(self):
        m = (MiniLedger()
             .customer("C1", "Monarch Holdings Ltd", "MONARCH HOLDINGS")
             .customer("C2", "Monarch Retail Pvt Ltd", "MONARCH RETAIL")
             .invoice("I1", "C2", 301, 54210.55, "2027-01-10")
             .line("B1", "2027-01-12", "RTGS MONARCH HOLDINGS 556677", 54210.55)
             .email("m1", "Dev <dev@monarch.example>", "2027-01-12",
                    "We have paid INR 54,210.55 on behalf of Monarch Retail Pvt Ltd for KS/27-28/0301.\n\n"
                    "Dev\nMonarch Holdings Ltd"))
        self.assertIn(group(["B1"], ["I1"]), groups(run(m)))

    def test_without_explanation_a_different_named_payer_is_vetoed(self):
        m = (MiniLedger()
             .customer("C1", "Monarch Holdings Ltd", "MONARCH HOLDINGS")
             .customer("C2", "Monarch Retail Pvt Ltd", "MONARCH RETAIL")
             .invoice("I1", "C2", 301, 54210.55, "2027-01-10")
             .line("B1", "2027-01-12", "RTGS MONARCH HOLDINGS 556677", 54210.55))
        result = run(m)
        self.assertEqual(groups(result) | groups(result, "needs_review"), set())


class Traps(unittest.TestCase):
    def test_exact_amount_from_a_person_is_not_a_customer_payment(self):
        m = (MiniLedger()
             .customer("C1", "Lotus Textiles Ltd", "LOTUS TEXTILES")
             .invoice("I1", "C1", 401, 108801.42, "2027-01-10")
             .line("B1", "2027-01-12", "TRF FROM SNEHA RAO", 108801.42))
        self.assertEqual(groups(run(m)), set())

    def test_bounced_payment_settles_nothing(self):
        m = (MiniLedger()
             .customer("C1", "Kaveri Motors LLP", "KAVERI MOTORS")
             .invoice("I1", "C1", 501, 145768.94, "2027-01-10")
             .line("B1", "2027-01-11", "NEFT CR KAVERI MOTORS LLP BILL 0501", 145768.94)
             .line("B2", "2027-01-15", "NEFT RTN 119917 INVALID A/C", -145768.94))
        self.assertEqual(groups(run(m)), set())

    def test_promise_does_not_count_as_payment_evidence(self):
        m = (MiniLedger()
             .customer("C1", "Northwind Infra Ltd", "NORTHWIND INFRA")
             .invoice("I1", "C1", 601, 413000.00, "2027-01-10")
             .line("B1", "2027-01-12", "UPI/742599999999", 413000.00)
             .email("m1", "Amit <amit@northwind.example>", "2027-01-08",
                    "The payment of INR 4,13,000.00 has been approved and will be released in the coming "
                    "days.\n\nAmit\nNorthwind Infra Ltd"))
        p = Pipeline()
        p.run(m.write(), PRICES)
        self.assertEqual(p.ctx.remittance_links, {})

    def test_malformed_rows_are_skipped_not_fatal(self):
        m = (MiniLedger()
             .customer("C1", "Opal Motors Pvt Ltd", "OPAL MOTORS")
             .invoice("I1", "C1", 801, 82600.00, "2027-01-10")
             .line("B1", "2027-01-12", "RTGS OPAL MOTOR 058548", "82,588.20")
             .line("B2", "", "GARBLED", "abc"))
        m.invoices.append({**m.invoices[0], "invoice_id": "I2", "due_date": "not a date", "amount": "n/a"})
        report = Pipeline().run(m.write(), PRICES)
        self.assertIn(group(["B1"], ["I1"]), groups(report.result()))
        self.assertTrue(any("skipped" in line for line in report.log))

    def test_split_payment_declared_in_email(self):
        m = (MiniLedger()
             .customer("C1", "Narmada Pharma Ltd", "NARMADA PHARMA")
             .invoice("I1", "C1", 701, 53100.00, "2027-01-06", description="DG set rental - Kolkata - Dec 2026")
             .line("B1", "2027-01-21", "NEFT/742511111111/", 16400.00)
             .line("B2", "2027-02-10", "BY CLG 26863099", 36700.00)
             .email("m1", "Meera <meera@narmada.example>", "2027-01-21",
                    "Payment for the December dg set rental invoice for Kolkata, Rs.16,400.00, was made on "
                    "21 Jan. This is part 1 of 2, with the balance to follow shortly.\n\nMeera\nNarmada Pharma Ltd"))
        result = run(m)
        self.assertIn(group(["B1", "B2"], ["I1"]), groups(result) | groups(result, "needs_review"))


if __name__ == "__main__":
    unittest.main()
