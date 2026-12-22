import json
import os
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from external_bank import app as _bank_app
import django
django.setup()
from django.test import Client, override_settings

from adapter import views


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.settings_patch = override_settings(ROOT_URLCONF="adapter.urls")
        self.settings_patch.enable()
        self.addCleanup(self.settings_patch.disable)
        self.client = Client()
        self.keys = {"BANK001": "key-one", "BANK002": "key-two"}
        self.api_keys_patch = patch.dict(os.environ, {"API_KEYS": json.dumps(self.keys)})
        self.api_keys_patch.start()
        self.addCleanup(self.api_keys_patch.stop)

    def headers(self, tenant="BANK001"):
        return {"HTTP_X_API_KEY": self.keys[tenant]}

    def test_api_key_is_required(self):
        response = self.client.get("/api/profiling")
        self.assertEqual(response.status_code, 401)

    def test_authentication_precedes_method_validation(self):
        response = self.client.get("/api/sync")
        self.assertEqual(response.status_code, 401)

    def test_api_key_selects_tenant_and_rejects_another(self):
        response = self.client.post(
            "/api/sync",
            data=json.dumps({"tenant_id": "BANK002", "loan_type": "RETAIL"}),
            content_type="application/json",
            **self.headers(),
        )
        self.assertEqual(response.status_code, 403)

    def test_data_rejects_tenant_override_before_database_access(self):
        response = self.client.get(
            "/api/data?tenant_id=BANK002&loan_type=RETAIL",
            **self.headers(),
        )
        self.assertEqual(response.status_code, 403)

    def test_data_uses_authenticated_tenant_for_warehouse_scope(self):
        class Cursor:
            description = [type("Column", (), {"name": "loan_account_number"})()]

            def __init__(self, rows):
                self.rows = rows

            def fetchone(self):
                return (2,)

            def fetchall(self):
                return self.rows

        class Connection:
            def execute(self, query, params):
                if query.startswith("SELECT count"):
                    return Cursor([])
                return Cursor([("BANK001-1",)])

        @contextmanager
        def transaction(dsn, tenant_id, loan_type):
            self.assertEqual((dsn, tenant_id, loan_type), ("test-dsn", "BANK001", "RETAIL"))
            yield Connection()

        with patch.dict(os.environ, {"WAREHOUSE_DSN": "test-dsn"}), \
                patch.object(views, "tenant_transaction", transaction):
            response = self.client.get(
                "/api/data?loan_type=RETAIL&page=1&page_size=1",
                **self.headers(),
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"], [{"loan_account_number": "BANK001-1"}])
        self.assertEqual(response.json()["total"], 2)

    def test_sync_streams_bank_rows_and_calls_warehouse(self):
        responses = [
            '{"version":"a","rows":[{"loan_account_number":"L1","customer_id":"Kıvanç"}]}'.encode("utf-8"),
            b'{"version":"b","rows":[{"loan_account_number":"L1","installment_number":"1"}]}',
        ]

        class Response:
            status = 200

            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, size):
                chunk, self.body = self.body[:7], self.body[7:]
                return chunk

        def fetch(url, timeout):
            self.assertEqual(timeout, 600)
            self.assertIn("BANK001/RETAIL/", url)
            return Response(responses.pop(0))

        def load(dsn, tenant_id, loan_type, credit_path, payment_path):
            self.assertEqual((dsn, tenant_id, loan_type), ("test-dsn", "BANK001", "RETAIL"))
            with open(credit_path, encoding="utf-8") as credit:
                credit_csv = credit.read()
                self.assertIn("loan_account_number,customer_id", credit_csv)
                self.assertIn("Kıvanç", credit_csv)
            with open(payment_path, encoding="utf-8") as payments:
                self.assertIn("installment_number", payments.read())
            return {"valid": True, "error_count": 0}

        with patch.dict(os.environ, {"WAREHOUSE_DSN": "test-dsn"}), \
                patch.object(views, "urlopen", fetch), \
                patch.object(views, "load_dataset", load):
            response = self.client.post(
                "/api/sync",
                data=json.dumps({"tenant_id": "BANK001", "loan_type": "RETAIL"}),
                content_type="application/json",
                **self.headers(),
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["valid"], True)
        self.assertEqual(responses, [])


if __name__ == "__main__":
    unittest.main()
