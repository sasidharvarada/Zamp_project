import unittest
from datetime import date

from recon.models import AdjustmentKind
from recon.sources.remittances import parse_adjustments, quoted_serials
from recon.text import find_payment_date, parse_amount, parse_date, parse_inr_amounts


class MoneyParsing(unittest.TestCase):
    def test_indian_grouping_and_symbols(self):
        values = [m.value for m in parse_inr_amounts("INR 1,45,768.94 and Rs.15,930.00 and ₹ 2,000")]
        self.assertEqual(values, [145768.94, 15930.0, 2000.0])

    def test_lakh_is_approximate(self):
        (m,) = parse_inr_amounts("₹0.52 lakh was paid")
        self.assertAlmostEqual(m.value, 52000)
        self.assertAlmostEqual(m.tolerance, 500)

    def test_dollars_are_not_rupees(self):
        self.assertEqual(parse_inr_amounts("Hardware $1,200.00"), [])


class TolerantInput(unittest.TestCase):
    def test_amount_cells(self):
        self.assertEqual(parse_amount("1,23,880.00"), 123880.0)
        self.assertEqual(parse_amount("₹ 14,750"), 14750.0)
        self.assertEqual(parse_amount("(14,750.00)"), -14750.0)
        self.assertIsNone(parse_amount("n/a"))

    def test_date_cells_and_headers(self):
        self.assertEqual(parse_date("2026-07-23"), date(2026, 7, 23))
        self.assertEqual(parse_date("23/07/2026"), date(2026, 7, 23))
        self.assertEqual(parse_date("Thu, 23 Jul 2026 10:00:00 +0530"), date(2026, 7, 23))
        self.assertIsNone(parse_date(""))


class DateParsing(unittest.TestCase):
    sent = date(2026, 9, 14)

    def test_formats(self):
        self.assertEqual(find_payment_date("paid on 12/09/2026", self.sent), date(2026, 9, 12))
        self.assertEqual(find_payment_date("paid on 12 Sep", self.sent), date(2026, 9, 12))
        self.assertEqual(find_payment_date("transferred yesterday", self.sent), date(2026, 9, 13))
        self.assertEqual(find_payment_date("paid on Friday", self.sent), date(2026, 9, 11))


class ReferenceParsing(unittest.TestCase):
    def test_invoice_reference_styles(self):
        text = "KS/26-27/0542, KS-0541, inv 540, bill no. 419, #538, invoice #533 and PO-7094"
        self.assertEqual(quoted_serials(text), {542, 541, 540, 419, 538, 533})


class AdjustmentParsing(unittest.TestCase):
    def test_discount_amount_is_the_smaller_figure(self):
        (a,) = parse_adjustments("We have deducted the 1% early-payment discount of Rs.703.74 "
                                 "from the invoice total of INR 70,373.79.")
        self.assertEqual(a.kind, AdjustmentKind.DISCOUNT)
        self.assertAlmostEqual(a.amount, 703.74)

    def test_tds_rate_on_pre_gst_base(self):
        (a,) = parse_adjustments("Customer deducts TDS @ 2% u/s 194C on the pre-GST value.")
        self.assertEqual(a.kind, AdjustmentKind.TDS)
        self.assertAlmostEqual(a.rate, 0.02)
        self.assertTrue(a.on_pre_tax_base)

    def test_questions_are_not_deductions(self):
        self.assertEqual(parse_adjustments("Can we get an early-payment discount on future invoices?"), [])


if __name__ == "__main__":
    unittest.main()
