-- Run once as a database admin. The application connects as adapter_app,
-- which is not a superuser, so row-level security applies to it.
CREATE ROLE adapter_app LOGIN PASSWORD 'adapter_dev';  -- development password only
CREATE SCHEMA warehouse;

CREATE TABLE warehouse.loans (
  tenant_id text NOT NULL DEFAULT current_setting('app.tenant_id')
    CHECK (tenant_id IN ('BANK001','BANK002','BANK003')),
  loan_type text NOT NULL DEFAULT current_setting('app.loan_type')
    CHECK (loan_type IN ('RETAIL','COMMERCIAL')),
  loan_account_number text NOT NULL,
  customer_id text NOT NULL,
  customer_type text, loan_product_type text, loan_status_code text NOT NULL, loan_status_flag text,
  days_past_due int, final_maturity_date date, total_installment_count int,
  outstanding_installment_count int, paid_installment_count int, first_payment_date date,
  original_loan_amount numeric NOT NULL, outstanding_principal_balance numeric NOT NULL,
  nominal_interest_rate numeric, total_interest_amount numeric, kkdf_rate numeric, kkdf_amount numeric,
  bsmv_rate numeric, bsmv_amount numeric, grace_period_months int, installment_frequency text,
  loan_start_date date NOT NULL, loan_closing_date date, insurance_included text,
  customer_district_code text, customer_province_code text, customer_region_code text,
  sector_code text, internal_credit_rating text, default_probability numeric, risk_class text,
  customer_segment text, internal_rating int, external_rating int,
  PRIMARY KEY (tenant_id, loan_type, loan_account_number)
);

CREATE TABLE warehouse.payments (
  tenant_id text NOT NULL DEFAULT current_setting('app.tenant_id'),
  loan_type text NOT NULL DEFAULT current_setting('app.loan_type'),
  loan_account_number text NOT NULL,
  installment_number int NOT NULL,
  actual_payment_date date, scheduled_payment_date date NOT NULL, installment_amount numeric NOT NULL,
  principal_component numeric, interest_component numeric, kkdf_component numeric,
  bsmv_component numeric, installment_status text NOT NULL, remaining_principal numeric,
  remaining_interest numeric, remaining_kkdf numeric, remaining_bsmv numeric,
  PRIMARY KEY (tenant_id, loan_type, loan_account_number, installment_number),
  FOREIGN KEY (tenant_id, loan_type, loan_account_number) REFERENCES warehouse.loans ON DELETE CASCADE
);

CREATE TABLE warehouse.load_log (
  id bigserial PRIMARY KEY,
  tenant_id text NOT NULL DEFAULT current_setting('app.tenant_id'),
  loan_type text NOT NULL DEFAULT current_setting('app.loan_type'),
  loaded_at timestamptz NOT NULL DEFAULT now(),
  accepted boolean NOT NULL,
  report jsonb NOT NULL
);

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['loans','payments','load_log'] LOOP
    EXECUTE format('ALTER TABLE warehouse.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY tenant_only ON warehouse.%I
      USING (tenant_id = current_setting(''app.tenant_id'', true))
      WITH CHECK (tenant_id = current_setting(''app.tenant_id'', true))', t);
  END LOOP;
END $$;

GRANT USAGE ON SCHEMA warehouse TO adapter_app;
GRANT SELECT, INSERT, DELETE ON warehouse.loans, warehouse.payments TO adapter_app;
GRANT SELECT, INSERT ON warehouse.load_log TO adapter_app;
GRANT USAGE ON SEQUENCE warehouse.load_log_id_seq TO adapter_app;
