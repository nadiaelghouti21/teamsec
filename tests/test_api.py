import json
import os
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from external_bank import app as _bank_app
import django
django.setup()
from django.test import Client, override_settings

from adapter import views


class ApiTests(unittest.TestCase):
    def setUp(self):
        template_directory = Path(__file__).resolve().parents[1] / "adapter" / "templates"
        self.settings_patch = override_settings(
            ROOT_URLCONF="adapter.urls",
            TEMPLATES=[{
                "BACKEND": "django.template.backends.django.DjangoTemplates",
                "DIRS": [str(template_directory)],
                "APP_DIRS": False,
                "OPTIONS": {"context_processors": []},
            }],
        )
        self.settings_patch.enable()
        self.addCleanup(self.settings_patch.disable)
        self.client = Client()
        self.keys = {"BANK001": "key-one", "BANK002": "key-two"}
        self.api_keys_patch = patch.dict(os.environ, {"API_KEYS": json.dumps(self.keys)})
        self.api_keys_patch.start()
        self.addCleanup(self.api_keys_patch.stop)

    def headers(self, tenant="BANK001"):
        return {"HTTP_X_API_KEY": self.keys[tenant]}

    def test_dashboard_page_renders(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Financial Data Adapter", response.content)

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

    def test_profiling_returns_aggregates_for_both_tables_in_authenticated_scope(self):
        class Cursor:
            def __init__(self, columns, values):
                self.description = [type("Column", (), {"name": name})() for name in columns]
                self.values = values

            def fetchall(self):
                return self.values

            def fetchone(self):
                return self.values

        class Connection:
            def __init__(self):
                self.tables = iter(("loans", "payments"))

            def execute(self, query, params=None):
                if params is not None and len(params) == 2:
                    table = params[1]
                    if table == "loans":
                        return Cursor(
                            [],
                            [
                                ("loan_account_number", "text"),
                                ("original_loan_amount", "numeric"),
                                ("loan_status_code", "text"),
                                ("loan_type", "text"),
                            ],
                        )
                    return Cursor([], [("installment_amount", "numeric")])

                table = next(self.tables)
                if table == "loans":
                    names = [
                        "row_count",
                        "loan_account_number__missing_count",
                        "loan_account_number__unique_count",
                        "loan_account_number__most_frequent",
                        "original_loan_amount__missing_count",
                        "original_loan_amount__min",
                        "original_loan_amount__max",
                        "original_loan_amount__avg",
                        "original_loan_amount__stddev",
                        "loan_status_code__missing_count",
                        "loan_status_code__unique_count",
                        "loan_status_code__most_frequent",
                        "loan_type__missing_count",
                        "loan_type__unique_count",
                        "loan_type__most_frequent",
                    ]
                    values = (2, 0, 2, "L1", 1, 100, 100, 100, 0, 0, 1, "A", 0, 1, "RETAIL")
                else:
                    names = [
                        "row_count",
                        "installment_amount__missing_count",
                        "installment_amount__min",
                        "installment_amount__max",
                        "installment_amount__avg",
                        "installment_amount__stddev",
                    ]
                    values = (3, 0, 5, 10, 7.5, 2.5)
                return Cursor(names, values)

        @contextmanager
        def transaction(dsn, tenant_id, loan_type):
            self.assertEqual((dsn, tenant_id, loan_type), ("test-dsn", "BANK001", "RETAIL"))
            yield Connection()

        with patch.dict(os.environ, {"WAREHOUSE_DSN": "test-dsn"}), \
                patch.object(views, "tenant_transaction", transaction):
            response = self.client.get(
                "/api/profiling?loan_type=RETAIL",
                **self.headers(),
            )

        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["tables"]["loans"]["row_count"], 2)
        self.assertEqual(
            result["tables"]["loans"]["fields"]["original_loan_amount"],
            {
                "missing_count": 1,
                "missing_percent": 50.0,
                "min": 100,
                "max": 100,
                "avg": 100,
                "stddev": 0,
            },
        )
        self.assertEqual(
            result["tables"]["loans"]["fields"]["loan_status_code"]["most_frequent"],
            "A",
        )
        self.assertEqual(
            result["tables"]["loans"]["fields"]["loan_type"]["most_frequent"],
            "RETAIL",
        )
        self.assertEqual(result["tables"]["payments"]["row_count"], 3)

    def test_profiling_rejects_another_tenant_before_database_access(self):
        response = self.client.get(
            "/api/profiling?tenant_id=BANK002&loan_type=RETAIL",
            **self.headers(),
        )
        self.assertEqual(response.status_code, 403)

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
