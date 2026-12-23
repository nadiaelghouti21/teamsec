import json, tempfile, unittest
from pathlib import Path

from loan_engine import (
    category_values_for_field,
    normalize_category_value,
    validate_dataset,
)

CREDIT = ("loan_account_number;customer_id;original_loan_amount;outstanding_principal_balance;"
          "loan_start_date;loan_status_code;nominal_interest_rate\n")
PLAN = "loan_account_number;installment_number;scheduled_payment_date;installment_amount;installment_status\n"


def run(credit_rows, plan_rows):
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "c.csv").write_text(CREDIT + credit_rows, encoding="utf-8")
        (d / "p.csv").write_text(PLAN + plan_rows, encoding="utf-8")
        paths = [str(d / n) for n in ("c.csv", "p.csv", "co.csv", "po.csv")]
        report = json.loads(validate_dataset(*paths))
        return report, (d / "co.csv").read_text(encoding="utf-8")


class EngineTests(unittest.TestCase):
    def test_category_mapping_helpers_match_rust_enums(self):
        self.assertEqual(category_values_for_field("loan_status_code"), ["A", "K"])
        self.assertEqual(category_values_for_field("insurance_included"), ["Y", "N"])
        self.assertIsNone(category_values_for_field("customer_id"))
        self.assertEqual(normalize_category_value("loan_status_code", "Paid"), "K")
        self.assertIsNone(normalize_category_value("loan_status_code", "in arrears"))
        self.assertEqual(normalize_category_value("insurance_included", "Y"), "Y")
        self.assertEqual(normalize_category_value("insurance_included", "N"), "N")

    def test_normalizes_dates_rates_and_categories(self):
        report, out = run(
            "L1;C1;100;50;20240115;Kapalı;18.5%\n"
            "L2;C2;100;50;15.01.2024;Paid;1850 bps\n"
            "L3;C3;100;50;2024-01-15;K;0.185\n",
            "L1;1;20240215;10;A\n")
        self.assertTrue(report["valid"], report["errors"])
        self.assertEqual(out.count(";"), 0)
        self.assertEqual(out.count("2024-01-15,K,0.185000"), 3)

    def test_rejects_orphan_payment_and_bad_date(self):
        report, _ = run("L1;C1;100;50;20240230;A;5\n", "L9;1;20240215;10;A\n")
        self.assertFalse(report["valid"])
        self.assertEqual({e["field"] for e in report["errors"]},
                         {"loan_start_date", "loan_account_number"})
