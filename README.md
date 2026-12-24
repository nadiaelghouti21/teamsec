# Financial Data Integration Adapter

The adapter synchronizes loan and payment-plan CSV data from a simulated bank,
validates and normalizes it with a Rust engine, and stores the latest accepted
snapshot in PostgreSQL.

## Requirements

- Python 3.10 or later
- Rust stable and a C/C++ linker (Visual Studio Build Tools with the C++ workload
  on Windows)
- PostgreSQL 16, either installed locally or provided by Docker Compose

## Install and build

From the repository root, create a virtual environment and install dependencies:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt maturin
maturin build --release --interpreter python -m adapter/rust/Cargo.toml -o wheels
python -m pip install (Get-ChildItem .\wheels\loan_engine*.whl).FullName
```

If Python or the Rust linker is already installed, use the matching Python
interpreter and ensure `cargo` and the C++ build tools are on `PATH`.

## Start PostgreSQL

Use the included container, or use a local PostgreSQL 16 server. To start the
Docker Compose database:

```powershell
docker compose up -d db
docker compose exec db pg_isready -U postgres -d warehouse
```

The initialization script creates the `warehouse` schema and the restricted
`adapter_app` role. Configure the application to use that role, not the
database administrator:

```powershell
$env:WAREHOUSE_DSN = "host=127.0.0.1 port=5432 dbname=warehouse user=adapter_app password=adapter_dev"
```

The Compose password is for local development only. For a local PostgreSQL
installation, apply `adapter/schema.sql` once as a database administrator to a
dedicated database, then set `WAREHOUSE_DSN` to connect as `adapter_app`.

## Run the services

Open separate PowerShell terminals from the repository root. Start the bank
simulator:

```powershell
python external_bank/app.py 8001
```

Configure tenant API keys and start the adapter:

```powershell
$env:API_KEYS = '{"BANK001":"replace-me-1","BANK002":"replace-me-2","BANK003":"replace-me-3"}'
$env:DJANGO_SECRET_KEY = "replace-with-a-random-secret"
$env:BANK_BASE_URL = "http://127.0.0.1:8001"
python -m django runserver --settings adapter.settings 8000
```

Open <http://127.0.0.1:8000/> for the upload, sync, data, and profiling UI.
The dashboard uploads CSVs directly to the simulator. The simulator allows
browser uploads from the local adapter origin by default; configure
`BANK_CORS_ORIGINS` if the adapter uses a different origin.

For regular change detection, run the poller in another terminal:

```powershell
$env:WAREHOUSE_DSN = "host=127.0.0.1 port=5432 dbname=warehouse user=adapter_app password=adapter_dev"
$env:BANK_BASE_URL = "http://127.0.0.1:8001"
python -m django poll_bank_data --settings=adapter.settings --interval 60
```

It checks each tenant and loan type every 60 seconds by default, using the
simulator's ETags. `--once` performs one pass and exits. The ETag cache is
in-memory: after a restart the first pass fetches and validates each available
dataset again. Run one poller instance for this setup.

## Multi-tenant isolation

API keys are configured in `API_KEYS` as a JSON mapping from tenant ID to a
unique secret. The key determines the tenant; a request cannot select a
different tenant. Database operations run in transactions that set
transaction-local `app.tenant_id` and `app.loan_type`. PostgreSQL row-level
security enforces tenant isolation, and queries additionally filter by loan
type. The API connects as the non-superuser `adapter_app` so these policies
remain in effect.

## API

Every `/api/` endpoint requires the `X-API-Key` header. The tenant is inferred
from the key. If `tenant_id` is supplied in a query or sync body, it must match.

PowerShell examples:

```powershell
$headers = @{ "X-API-Key" = "replace-me-1" }

Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/api/sync" `
  -Method Post `
  -Headers $headers `
  -ContentType "application/json" `
  -Body (@{ tenant_id = "BANK001"; loan_type = "RETAIL" } | ConvertTo-Json)

Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/api/data?tenant_id=BANK001&loan_type=RETAIL&page=1&page_size=50" `
  -Headers $headers

Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/api/profiling?tenant_id=BANK001&loan_type=RETAIL" `
  -Headers $headers
```

- `POST /api/sync` fetches both bank files and atomically replaces one
  `(tenant_id, loan_type)` dataset only if validation succeeds.
- `GET /api/data` returns paginated loan rows; `page_size` is capped at 100.
- `GET /api/profiling` returns row counts and per-field missing ratios,
  numeric min/max/average/population standard deviation, and categorical
  unique/most-frequent values for loans and payments.

## Optional Gemini category mapping

Unknown values in the existing enum fields are rejected by default. To opt in
to Gemini mapping for `loan_status_code`, `loan_status_flag`,
`installment_status`, and `insurance_included`, set these variables before
starting the Django adapter and the poller:

```powershell
$env:GEMINI_CATEGORY_MAPPING_ENABLED = "true"
$env:GEMINI_API_KEY = "your-google-ai-studio-key"
$env:GEMINI_MODEL = "gemini-helium"
```

Gemini receives only the unknown category label, its field name, and the
allowed canonical values; loan rows, customer identifiers, and tenant data are
not sent. Requests are stateless, successful mappings are cached per process
and tenant/type/field (up to 512 entries), and each accepted mapping is
included in the warehouse load-log report with a UTC timestamp. The dashboard
shows each mapping from the latest sync, including its source value, assigned
code, timestamp, and occurrence count. At most 25 distinct values per CSV are
sent for mapping in one dataset load. Rust validates the rewritten CSV again
before any replacement. Each mapping request has a 120-second timeout.

If the key is missing, Gemini fails, or the result is uncertain or outside the
enum, the dataset is rejected and the previously loaded snapshot is preserved.
This feature is disabled unless explicitly enabled. Google's free tier may use
submitted prompts and responses to improve its products; do not enable it for
sensitive or production data without reviewing Google's current terms and
obtaining the required data approval. See
[Gemini API pricing and data use](https://aistudio.google.com/docs/pricing).

## Tests

Build and install the Rust extension first. Set `WAREHOUSE_DSN` to a **dedicated
test database** before running the suite; the warehouse tests replace data in
their test tenant/loan-type slices. Do not point the tests at the demo
`warehouse` database.

For the Docker Compose database, create and initialize the test database once.
The adapter role already exists from initializing `warehouse`, so omit the
`CREATE ROLE` statement when applying the schema a second time:

```powershell
docker compose exec db psql -U postgres -d postgres -c "CREATE DATABASE warehouse_test;"
docker compose exec -T db sh -c "sed '/^CREATE ROLE /d' /docker-entrypoint-initdb.d/schema.sql | psql -U postgres -d warehouse_test -v ON_ERROR_STOP=1"

$env:WAREHOUSE_DSN = "host=127.0.0.1 port=5432 dbname=warehouse_test user=adapter_app password=adapter_dev"
python -m unittest discover -s tests -t .
```

If `warehouse_test` already exists, skip its creation and initialization.
For a local PostgreSQL installation, create a dedicated test database, apply
`adapter/schema.sql` as an administrator (creating `adapter_app` only if it
does not already exist), and point `WAREHOUSE_DSN` at that test database.

## Validation and normalization

- Errors reject the whole dataset: missing required value, bad type or range,
  unknown category, duplicate loan or installment, or payment without a loan.
- Inconsistencies such as balance above original amount, installment counts
  that do not add up, or installment components that do not sum to the
  installment amount are counted as warnings, not rejections.
- Supported dates normalize to `YYYY-MM-DD`; rates normalize to decimal
  fractions; known status and insurance categories normalize to canonical codes.
- CSV processing is row-wise. The Rust engine streams records and retains keys
  needed for duplicate and cross-file checks; the API streams bank JSON into
  temporary CSVs instead of buffering the full response.
