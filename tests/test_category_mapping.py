import csv
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from adapter import category_mapping
from adapter.category_mapping import CategoryMappingError, map_unknown_categories
from adapter import warehouse
from google.genai._interactions_errors import APITimeoutError
from loan_engine import validate_dataset


class CategoryMappingTests(unittest.TestCase):
    def setUp(self):
        with category_mapping._mapping_lock:
            category_mapping._mapping_cache.clear()
        category_mapping._client_for.cache_clear()

    def test_maps_only_unknown_category_cells_and_caches_repeated_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp, "credit.csv")
            destination = Path(tmp, "mapped.csv")
            source.write_text(
                "loan_account_number;customer_id;loan_status_code\n"
                "L1;private-customer-id;servicing\n"
                "L2;another-private-id;servicing\n"
                "L3;C3;Paid\n",
                encoding="utf-8",
            )
            with patch(
                "adapter.category_mapping._gemini_map_value",
                return_value="A",
            ) as mapper:
                audit = map_unknown_categories(
                    source, destination, "BANK001", "RETAIL", "credit"
                )

            mapper.assert_called_once_with(
                "loan_status_code",
                "servicing",
                ("A", "K"),
                "BANK001",
                "RETAIL",
                "credit",
                2,
            )
            self.assertEqual(
                {key: value for key, value in audit[0].items() if key != "mapped_at"},
                {
                    "file": "credit",
                    "field": "loan_status_code",
                    "source_value": "servicing",
                    "canonical_value": "A",
                    "occurrences": 2,
                },
            )
            self.assertTrue(audit[0]["mapped_at"].endswith("Z"))
            with destination.open(encoding="utf-8", newline="") as handle:
                rows = list(csv.DictReader(handle, delimiter=";"))
            self.assertEqual([row["loan_status_code"] for row in rows], ["A", "A", "K"])

    def test_gemini_canonical_insurance_mapping_passes_rust_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            credit = Path(tmp, "credit.csv")
            mapped_credit = Path(tmp, "mapped_credit.csv")
            payment_plan = Path(tmp, "payment_plan.csv")
            loans = Path(tmp, "loans.csv")
            payments = Path(tmp, "payments.csv")
            credit.write_text(
                "loan_account_number,customer_id,original_loan_amount,"
                "outstanding_principal_balance,loan_start_date,loan_status_code,"
                "insurance_included\n"
                "L1,C1,1000,500,20250101,A,insured\n",
                encoding="utf-8",
            )
            payment_plan.write_text(
                "loan_account_number,installment_number,scheduled_payment_date,"
                "installment_amount,installment_status\n"
                "L1,1,20250201,100,A\n",
                encoding="utf-8",
            )

            with patch(
                "adapter.category_mapping._gemini_map_value",
                return_value="Y",
            ):
                audit = map_unknown_categories(
                    credit, mapped_credit, "BANK001", "RETAIL", "credit"
                )
            report = json.loads(validate_dataset(
                str(mapped_credit), str(payment_plan), str(loans), str(payments)
            ))

        self.assertEqual(audit[0]["canonical_value"], "Y")
        self.assertTrue(audit[0]["mapped_at"].endswith("Z"))
        self.assertTrue(report["valid"], report["errors"])

    def test_gemini_request_is_stateless_and_enum_constrained(self):
        response = SimpleNamespace(output_text='{"mapped_value":"K"}')
        interactions_create = Mock(return_value=response)
        client = SimpleNamespace(interactions=SimpleNamespace(create=interactions_create))
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch.object(
            category_mapping.genai, "Client", return_value=client
        ) as client_factory:
            first = category_mapping._gemini_map_value(
                "loan_status_code", "in arrears", ("A", "K"),
                "BANK001", "RETAIL", "credit", 2,
            )
            second = category_mapping._gemini_map_value(
                "loan_status_code", "in arrears", ("A", "K"),
                "BANK001", "RETAIL", "credit", 3,
            )

        self.assertEqual((first, second), ("K", "K"))
        client_factory.assert_called_once_with(api_key="test-key")
        interactions_create.assert_called_once()
        kwargs = interactions_create.call_args.kwargs
        self.assertEqual(kwargs["store"], False)
        self.assertEqual(kwargs["timeout"], category_mapping.GEMINI_TIMEOUT_SECONDS)
        self.assertEqual(
            kwargs["response_format"]["schema"]["properties"]["mapped_value"]["enum"],
            ["A", "K", category_mapping.UNMAPPABLE],
        )
        self.assertIn('"in arrears"', kwargs["input"])
        self.assertNotIn("private-customer-id", kwargs["input"])

    def test_rejects_value_outside_enum_even_if_model_returns_it(self):
        response = SimpleNamespace(output_text=json.dumps({"mapped_value": "UNKNOWN"}))
        client = SimpleNamespace(
            interactions=SimpleNamespace(create=Mock(return_value=response))
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch.object(
            category_mapping.genai, "Client", return_value=client
        ):
            with self.assertRaisesRegex(CategoryMappingError, "outside the allowed category enum"):
                category_mapping._gemini_map_value(
                    "loan_status_code", "in arrears", ("A", "K"),
                    "BANK001", "RETAIL", "credit", 2,
                )

    def test_missing_api_key_fails_explicitly(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(CategoryMappingError, "GEMINI_API_KEY is required"):
                category_mapping._gemini_map_value(
                    "loan_status_code", "in arrears", ("A", "K"),
                    "BANK001", "RETAIL", "credit", 2,
                )

    def test_api_timeout_is_reported_as_mapping_failure(self):
        interactions_create = Mock(side_effect=APITimeoutError(None))
        client = SimpleNamespace(interactions=SimpleNamespace(create=interactions_create))
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch.object(
            category_mapping, "_client_for", return_value=client
        ):
            with self.assertRaisesRegex(CategoryMappingError, "request failed"):
                category_mapping._gemini_map_value(
                    "loan_status_code", "in arrears", ("A", "K"),
                    "BANK001", "RETAIL", "credit", 2,
                )

    def test_mapping_failure_never_validates_or_replaces_warehouse_data(self):
        class Connection:
            def __init__(self):
                self.statements = []

            def execute(self, query, params):
                self.statements.append(str(query))

        connection = Connection()

        @contextmanager
        def transaction(*args):
            yield connection

        with tempfile.TemporaryDirectory() as tmp:
            credit = Path(tmp, "credit.csv")
            plan = Path(tmp, "plan.csv")
            credit.write_text("loan_account_number,loan_status_code\nL1,unknown\n", encoding="utf-8")
            plan.write_text("loan_account_number,installment_status\nL1,A\n", encoding="utf-8")

            with patch.dict(os.environ, {"GEMINI_CATEGORY_MAPPING_ENABLED": "true"}), \
                    patch.object(
                        warehouse,
                        "map_unknown_categories",
                        side_effect=CategoryMappingError(
                            "Gemini could not map this category", "credit", 2, "loan_status_code"
                        ),
                    ), \
                    patch.object(warehouse, "tenant_transaction", transaction), \
                    patch.object(warehouse, "validate_dataset") as validate:
                report = warehouse.load_dataset(
                    "test-dsn", "BANK001", "RETAIL", credit, plan
                )

        self.assertFalse(report["valid"])
        self.assertEqual(report["errors"][0]["field"], "loan_status_code")
        validate.assert_not_called()
        self.assertFalse(any("DELETE FROM warehouse.loans" in sql for sql in connection.statements))
        self.assertEqual(len(connection.statements), 1)

    def test_applied_mappings_are_included_in_the_load_log_report(self):
        class Connection:
            def __init__(self):
                self.statements = []

            def execute(self, query, params):
                self.statements.append((str(query), params))

        connection = Connection()

        @contextmanager
        def transaction(*args):
            yield connection

        audit = [{
            "file": "credit",
            "field": "loan_status_code",
            "source_value": "servicing",
            "canonical_value": "A",
            "mapped_at": "2026-12-24T00:00:00Z",
            "occurrences": 1,
        }]
        invalid_report = {
            "valid": False,
            "rows": {},
            "error_count": 1,
            "errors": [{"file": "credit", "row": 2, "field": "customer_id", "message": "missing"}],
            "warnings": {},
        }
        with tempfile.TemporaryDirectory() as tmp:
            credit = Path(tmp, "credit.csv")
            plan = Path(tmp, "plan.csv")
            credit.write_text("loan_account_number,loan_status_code\nL1,servicing\n", encoding="utf-8")
            plan.write_text("loan_account_number,installment_status\nL1,A\n", encoding="utf-8")

            with patch.dict(os.environ, {"GEMINI_CATEGORY_MAPPING_ENABLED": "true"}), \
                    patch.object(warehouse, "map_unknown_categories", side_effect=[audit, []]), \
                    patch.object(warehouse, "validate_dataset", return_value=json.dumps(invalid_report)), \
                    patch.object(warehouse, "tenant_transaction", transaction):
                report = warehouse.load_dataset(
                    "test-dsn", "BANK001", "RETAIL", credit, plan
                )

        self.assertEqual(report["category_mappings"], audit)
        self.assertFalse(report["valid"])
        self.assertEqual(len(connection.statements), 1)
        query, params = connection.statements[0]
        self.assertIn("warehouse.load_log", query)
        self.assertFalse(params[0])
