"""Validate a dataset and atomically replace one (tenant, loan_type) slice."""
import csv
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from adapter.category_mapping import CategoryMappingError, map_unknown_categories
from loan_engine import validate_dataset


@contextmanager
def tenant_transaction(dsn, tenant_id, loan_type):
    """Every read and write goes through here, so row-level security always applies."""
    with psycopg.connect(dsn) as conn, conn.transaction():
        conn.execute("SELECT set_config('app.tenant_id', %s, true), set_config('app.loan_type', %s, true)",
                     (tenant_id, loan_type))
        yield conn


def _copy(conn, table, path):
    # PostgreSQL does not allow COPY into a table with row-level security,
    # so load a private staging table first, then INSERT (which the policy checks).
    staging = sql.Identifier(f"staging_{table}")
    conn.execute(sql.SQL("CREATE TEMP TABLE {} (LIKE warehouse.{} INCLUDING DEFAULTS) ON COMMIT DROP").format(
        staging, sql.Identifier(table)))
    with open(path, encoding="utf-8", newline="") as handle:
        columns = next(csv.reader([handle.readline()]))
        handle.seek(0)
        query = sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT csv, HEADER true)").format(
            staging, sql.SQL(",").join(map(sql.Identifier, columns)))
        with conn.cursor() as cursor, cursor.copy(query) as copy:
            while chunk := handle.read(1 << 20):
                copy.write(chunk)
    conn.execute(sql.SQL("INSERT INTO warehouse.{} SELECT * FROM {}").format(sql.Identifier(table), staging))


def _log(conn, report):
    conn.execute("INSERT INTO warehouse.load_log (accepted, report) VALUES (%s, %s)",
                 (report["valid"], Jsonb(report)))


def load_dataset(dsn, tenant_id, loan_type, credit_csv, plan_csv):
    """Returns the validation report. Old data stays unless the new data is fully loaded."""
    with tempfile.TemporaryDirectory() as tmp:
        loans, payments = str(Path(tmp, "loans.csv")), str(Path(tmp, "payments.csv"))
        credit_input, plan_input = str(credit_csv), str(plan_csv)
        category_mappings = []
        if os.environ.get("GEMINI_CATEGORY_MAPPING_ENABLED", "").strip().lower() in {
            "1", "true", "yes", "on"
        }:
            mapped_credit = Path(tmp, "mapped_credit.csv")
            mapped_plan = Path(tmp, "mapped_payment_plan.csv")
            try:
                category_mappings.extend(
                    map_unknown_categories(
                        Path(credit_csv), mapped_credit, tenant_id, loan_type, "credit"
                    )
                )
                category_mappings.extend(
                    map_unknown_categories(
                        Path(plan_csv), mapped_plan, tenant_id, loan_type, "payment_plan"
                    )
                )
            except CategoryMappingError as exc:
                report = {
                    "valid": False,
                    "rows": {},
                    "error_count": 1,
                    "errors": [{
                        "file": exc.file_name,
                        "row": exc.row,
                        "field": exc.field,
                        "message": str(exc),
                    }],
                    "warnings": {},
                    "category_mappings": category_mappings,
                }
                with tenant_transaction(dsn, tenant_id, loan_type) as conn:
                    _log(conn, report)
                return report
            credit_input, plan_input = str(mapped_credit), str(mapped_plan)

        report = json.loads(validate_dataset(credit_input, plan_input, loans, payments))
        if category_mappings:
            report["category_mappings"] = category_mappings
        if report["valid"]:
            try:
                with tenant_transaction(dsn, tenant_id, loan_type) as conn:
                    # one load at a time per slice
                    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"{tenant_id}/{loan_type}",))
                    conn.execute("DELETE FROM warehouse.loans WHERE loan_type = %s", (loan_type,))
                    _copy(conn, "loans", loans)
                    _copy(conn, "payments", payments)
                    _log(conn, report)
                return report
            except (psycopg.DataError, psycopg.IntegrityError, psycopg.ProgrammingError) as exc:
                # e.g. an unknown column; the transaction has rolled back
                report.update(valid=False, error_count=1,
                              errors=[{"file": "", "row": 0, "field": "", "message": str(exc).splitlines()[0]}])
        with tenant_transaction(dsn, tenant_id, loan_type) as conn:
            _log(conn, report)
        return report
