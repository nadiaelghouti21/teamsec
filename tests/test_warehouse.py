"""Needs a running warehouse: set WAREHOUSE_DSN (this test replaces its data)."""
import os, tempfile, unittest
from pathlib import Path

DSN = os.environ.get("WAREHOUSE_DSN")
CREDIT = ("loan_account_number,customer_id,original_loan_amount,outstanding_principal_balance,"
          "loan_start_date,loan_status_code\n")
PLAN = "loan_account_number,installment_number,scheduled_payment_date,installment_amount,installment_status\n"


@unittest.skipUnless(DSN, "WAREHOUSE_DSN is not set")
class WarehouseTests(unittest.TestCase):
    def load(self, tenant, loan_type, count, prefix="L", date="20250101"):
        from adapter.warehouse import load_dataset
        with tempfile.TemporaryDirectory() as tmp:
            credit, plan = Path(tmp, "c.csv"), Path(tmp, "p.csv")
            credit.write_text(CREDIT + "".join(f"{prefix}{i},C,100,50,{date},A\n" for i in range(count)))
            plan.write_text(PLAN + f"{prefix}0,1,20250201,10,A\n")
            return load_dataset(DSN, tenant, loan_type, credit, plan)

    def ids(self, tenant, loan_type):
        from adapter.warehouse import tenant_transaction
        with tenant_transaction(DSN, tenant, loan_type) as conn:
            # deliberately no tenant filter: row-level security must do it
            rows = conn.execute("SELECT loan_account_number FROM warehouse.loans WHERE loan_type = %s",
                                (loan_type,)).fetchall()
        return [r[0] for r in rows]

    def test_tenants_are_isolated(self):
        for tenant in ("BANK001", "BANK002", "BANK003"):
            self.load(tenant, "RETAIL", 2, prefix=tenant)
        self.assertTrue(all(i.startswith("BANK001") for i in self.ids("BANK001", "RETAIL")))
        self.assertEqual(len(self.ids("BANK001", "RETAIL")), 2)

    def test_loan_types_are_separate(self):
        self.load("BANK001", "RETAIL", 2, prefix="R")
        self.load("BANK001", "COMMERCIAL", 3, prefix="C")
        self.assertEqual(len(self.ids("BANK001", "RETAIL")), 2)
        self.assertEqual(len(self.ids("BANK001", "COMMERCIAL")), 3)

    def test_new_data_replaces_old(self):
        self.load("BANK002", "RETAIL", 1000)
        self.load("BANK002", "RETAIL", 2000)
        self.assertEqual(len(self.ids("BANK002", "RETAIL")), 2000)

    def test_invalid_data_keeps_old(self):
        self.load("BANK003", "RETAIL", 5)
        report = self.load("BANK003", "RETAIL", 9, date="bad")
        self.assertFalse(report["valid"])
        self.assertEqual(len(self.ids("BANK003", "RETAIL")), 5)
