# Financial Data Integration Adapter

## Setup
    pip install -r requirements.txt

## Run the bank simulator
    python external_bank/app.py 8001
    curl -F file=@credits.csv http://localhost:8001/bank/BANK001/RETAIL/credit/upload
    curl http://localhost:8001/bank/BANK001/RETAIL/credit/data

## Tests
    python -m unittest discover -s tests -t .

## Build the Rust engine (needs a Rust toolchain)
    pip install maturin
    maturin build --release -m adapter/rust/Cargo.toml -o wheels
    pip install wheels/*.whl

## Run the adapter API
Configure `API_KEYS` as a JSON object mapping tenant IDs to unique API keys,
and set `WAREHOUSE_DSN` to the `adapter_app` database connection string. Start
the bank simulator. In PowerShell, for example:

    $env:API_KEYS='{"BANK001":"replace-me-1","BANK002":"replace-me-2","BANK003":"replace-me-3"}'
    $env:WAREHOUSE_DSN='host=127.0.0.1 dbname=warehouse user=adapter_app password=adapter_dev'
    $env:DJANGO_SECRET_KEY='replace-with-a-random-secret'

    python -m django runserver --settings adapter.settings 8000

Every endpoint requires the `X-API-Key` header. `POST /api/sync` accepts
`{"tenant_id":"BANK001","loan_type":"RETAIL"}`. `GET /api/data` requires
`loan_type` and supports `page` and `page_size` query parameters. The
authenticated `GET /api/profiling?loan_type=RETAIL` endpoint reports row counts,
per-field missing counts and percentages, numeric min/max/average/population
standard deviation, and categorical unique counts and most frequent values for
both loans and payments. The API key determines the tenant; an optional
`tenant_id` query parameter must match it.

## Data rules
- Errors reject the whole dataset: missing required value, bad type or range,
  unknown category, duplicate loan or installment, payment without a loan.
- Warnings are counted but do not reject, because the sample data triggers them widely:
  balance above original amount, installment counts that do not add up,
  installment amount different from the sum of its components.
- Dates become YYYY-MM-DD. Rates become decimal fractions; a bare value >= 1 is read
  as percent (as in the sample files), a value below 1 as already decimal.
