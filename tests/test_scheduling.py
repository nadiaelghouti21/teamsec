import os
import unittest
from unittest.mock import patch

from adapter import scheduling


class SchedulingTests(unittest.TestCase):
    def test_changed_files_load_once_and_save_versions_after_validation(self):
        versions = {}

        def download(url, path, etag=None):
            kind = "credit" if "/credit/" in url else "payment_plan"
            path.write_text(f"{kind}\nrow\n", encoding="utf-8")
            return f'"{kind}-v1"', True

        def load(dsn, tenant_id, loan_type, credit, payment_plan):
            self.assertEqual((dsn, tenant_id, loan_type), ("test-dsn", "BANK001", "RETAIL"))
            self.assertTrue(credit.exists())
            self.assertTrue(payment_plan.exists())
            return {"valid": True}

        with patch.dict(os.environ, {"WAREHOUSE_DSN": "test-dsn"}), \
                patch.object(scheduling, "_download_bank_csv", download), \
                patch.object(scheduling, "load_dataset", load):
            result = scheduling.sync_if_changed(versions, "BANK001", "RETAIL")

        self.assertTrue(result["changed"])
        self.assertTrue(result["report"]["valid"])
        self.assertEqual(versions, {
            ("BANK001", "RETAIL", "credit"): '"credit-v1"',
            ("BANK001", "RETAIL", "payment_plan"): '"payment_plan-v1"',
        })

    def test_unchanged_files_do_not_load_or_update_dataset(self):
        versions = {
            ("BANK001", "RETAIL", "credit"): '"credit-v1"',
            ("BANK001", "RETAIL", "payment_plan"): '"payment-v1"',
        }

        def unchanged(url, path, etag=None):
            self.assertIsNotNone(etag)
            return etag, False

        with patch.dict(os.environ, {"WAREHOUSE_DSN": "test-dsn"}), \
                patch.object(scheduling, "_download_bank_csv", unchanged), \
                patch.object(scheduling, "load_dataset") as load:
            result = scheduling.sync_if_changed(versions, "BANK001", "RETAIL")

        self.assertEqual(result, {"changed": False})
        load.assert_not_called()

    def test_invalid_dataset_does_not_advance_etags(self):
        versions = {}

        def download(url, path, etag=None):
            path.write_text("column\nvalue\n", encoding="utf-8")
            return '"new-version"', True

        with patch.dict(os.environ, {"WAREHOUSE_DSN": "test-dsn"}), \
                patch.object(scheduling, "_download_bank_csv", download), \
                patch.object(scheduling, "load_dataset", return_value={"valid": False}):
            result = scheduling.sync_if_changed(versions, "BANK001", "RETAIL")

        self.assertTrue(result["changed"])
        self.assertFalse(result["report"]["valid"])
        self.assertEqual(versions, {})


if __name__ == "__main__":
    unittest.main()
