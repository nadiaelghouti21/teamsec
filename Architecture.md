# Architecture

## Components and data flow

```text
Bank CSV uploads
      |
      v
external_bank (Django simulator)
  file storage per tenant/type + streamed JSON + ETags
      |
      +---------------------> Browser dashboard
      |                         |
      v                         +-- API-key-authenticated requests
adapter API (Django) <----------+
  sync / data / profiling
      |
      +--> temporary CSV files --> Rust/PyO3 validator and normalizer
      |                                  |
      |                                  v
      +--------------------------> PostgreSQL warehouse
                                   loans / payments / load_log

poll_bank_data management command -- ETag checks --> adapter sync flow
```

## Bank simulator

`external_bank/app.py` stores each file below
`BANK_DATA_DIR/<tenant>/<loan_type>/<kind>.csv`. Upload replaces a file
atomically; update appends rows only after verifying the header. Data responses
stream CSV rows as JSON and include an ETag based on file modification time and
size. The dashboard uploads directly to this local simulator; limited CORS
support allows the adapter UI origin to submit those forms.

## API and tenant security

The API key is mapped to a tenant through the `API_KEYS` environment setting.
Every `/api/` route authenticates the key. A supplied tenant ID is only accepted
when it matches the key's tenant.

Warehouse operations use `tenant_transaction`, which starts a transaction and
sets transaction-local `app.tenant_id` and `app.loan_type`. PostgreSQL row-level
security policies restrict rows to `app.tenant_id`; data and profiling queries
also filter by loan type. The application connects as `adapter_app`, a
non-superuser role, so it cannot bypass row-level security. Tenant credentials
are development examples; deployments should use secrets and TLS.

## Validation, normalization, and replacement

The API downloads the bank's two JSON row streams in chunks and writes them to
temporary CSV files. The Rust/PyO3 engine validates and normalizes those files
row by row. It records errors and warnings and keeps the identifiers needed for
duplicate and payment-to-loan checks.

If validation succeeds, `adapter/warehouse.py` takes a transaction-scoped
advisory lock, deletes the current `(tenant_id, loan_type)` slice, and copies
the replacement rows into PostgreSQL. The transaction commits the replacement
as one unit; database errors roll it back. Invalid datasets are logged without
deleting the previously accepted data.

The warehouse has separate `loans` and `payments` tables, tenant/type keys,
foreign-key validation, and a load report log. `schema.sql` is intended to be
applied by a database administrator once; runtime API connections use only
`adapter_app`.

## Profiling

`GET /api/profiling` calculates aggregates inside PostgreSQL rather than
loading all records into the web process. It reports row counts and per-field
missing counts/percentages, numeric min/max/average/population standard
deviation, and categorical distinct counts/most frequent values. The same
tenant and loan-type scope is applied to both loans and payments.

## Scheduled change detection

Run `python -m django poll_bank_data --settings=adapter.settings --interval 60`
as a long-running process. It checks all three tenants and both loan types
using conditional requests against the simulator's ETags. When either file
changes, it fetches both current files and calls the same validation and
atomic load path as the manual sync endpoint. The bank provides independent
ETags rather than a pair-level snapshot token, so a change made during a poll
is reconciled by the next poll. ETags are updated only after an accepted load,
so a rejected dataset is retried at the next interval.

For simplicity, ETags are held in the poller's memory. A restart therefore
causes one fresh fetch/validation pass. Run one poller instance; a production
deployment with multiple workers should persist ETags and coordinate workers
with a durable queue or database lock.

## Dashboard

The Django-served page provides bank file uploads, manual sync, paginated loan
tables, and profiling charts/tables. The API key remains in the page and is not
stored in browser storage or sent to the bank simulator. This is a local
demonstration UI; production deployment should add HTTPS and suitable
operational controls.

## Tests

The `unittest` suite covers simulator behavior, Rust validation, API
authentication and tenant isolation, scheduled ETag decisions, and PostgreSQL
warehouse behavior. The warehouse tests require a dedicated PostgreSQL
database and replace test slices. Run:

```powershell
python -m unittest discover -s tests -t .
```
