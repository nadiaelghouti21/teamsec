# AI usage

## Tools used

- **Claude:** Used to explore the system architecture and core design
  fundamentals before implementation. Its suggestions were treated as
  proposals, not as authoritative domain rules.
- **Copilot in VS Code:** Used to inspect the repository, implement and refine
  Django API, Rust integration, profiling, scheduling, dashboard, tests, and
  documentation, and explain the code and end-to-end flow.


Claude and Copilot assisted with design and code. Dataset processing and final
validation run locally; optional category classification uses Gemini only when
explicitly enabled.

## Important prompts and excerpts

These are concise excerpts or summaries, not full verbatim transcripts.

1. “Read the existing code and README before changing anything” and follow the
   stated Django, Python, Rust, PostgreSQL, tenant-isolation, and data-quality
   requirements.
2. Implement the adapter API: “POST /api/sync”, authenticated tenant access,
   streamed downloads for large files, warehouse loading, pagination, and
   tests.
3. Explain the end-to-end path from a UI upload to the simulated bank, the
   adapter's GET request, validation, and PostgreSQL storage, including what
   triggers scheduled polling.
4. Manually verify the warehouse scenarios: tenant isolation, separate loan
   types, replacing 1,000 rows with 2,000, and preserving valid data after an
   invalid upload.

## Incorrect, incomplete, or risky AI suggestions

- **Balance fields were initially conflated.** Claude initially treated the
  difference between the amount originally borrowed and the current amount
  owed as a data-quality error requiring revision. I checked the domain
  meaning: original principal and outstanding balance are distinct fields.
  The requirement says a balance above the original is a warning, not that the
  two values must be equal, so I did not add an equality rejection rule.
- **Profiling initially missed the loan-type scope.** The first profile query
  relied on tenant row-level security but did not filter by loan type. A live
  PostgreSQL check showed that a RETAIL profile could include COMMERCIAL
  records for the same tenant. The query was corrected to filter by loan type,
  and a regression test was added.
- **The test database example was unsafe.** The README said to use a dedicated
  test database but its example DSN pointed to `warehouse`. The warehouse
  tests replace tenant/type slices, so running them there can overwrite demo
  data. Querying the database exposed synthetic BANK002/BANK003 test rows. I
  created `warehouse_test`, reran the four warehouse tests against it, and
  updated the README instructions to use an isolated database.
- **An earlier RETAIL sync was assumed to still describe the current data.**
  Later SQL counts showed BANK001 RETAIL had the same counts as COMMERCIAL
  (4,440 loans and 25,070 payments), not the previously observed RETAIL
  counts. I corrected the explanation and identified that the RETAIL slice
  needs to be synced from the correct RETAIL source. The database query was
  more reliable than relying on an earlier UI success message.
- **The API-key UI explanation needed a distinction.** API authentication is
  required by the design, but typing a key into this demo dashboard is a UI
  choice, not a requirement of the API itself. I clarified that the key is not
  saved by the page, that the server reads its expected keys from the
  `API_KEYS` environment variable rather than `settings.py`, and that a
  production browser app should use a more appropriate
  server-side/session-based authentication design.
- ** initially missed the Gemini bonus's frontend requirement.** The backend
  returned and stored mapping details, but a successful sync showed only
  “Sync complete,” so the user couldn't see which values Gemini mapped. also
  missed that the API returns validation reports with HTTP 422, which the
  frontend request helper threw before the sync handler could display them.
  Reviewing the full checklist and tracing the response path exposed this.
- **I didn't initially call out the simulator's missing authentication.**
  The adapter's `/api/` endpoints require an API key, but the separate
  simulator's `/bank/` upload, update, and data endpoints don't. it later
  identified this as a scope caveat: if “every request” in the checklist
  includes simulator routes, they need authentication too; CORS alone doesn't
  provide it.

- **The first real Gemini sync exposed a timeout-handling bug.** The request
  exceeded the configured 30-second timeout, and the handler was catching the
  SDK's `google.genai.errors.APIError`, not the separate Interactions API error
  type shown in the traceback.  checked the installed exception inheritance,
  changed the handler to catch the Interactions API error hierarchy, increased
  the timeout to 120 seconds, and added a mocked timeout test. The warehouse
  failure test confirms this path does not validate or delete existing data.
  The dashboard also parsed every response as JSON, so an unexpected HTML 500
  appeared as a JSON syntax error; it now checks the response content type
  before parsing.
- **The next real sync exposed an enum-contract mismatch.** Gemini's audit
  report showed `insured` mapped to canonical `Y`, but Rust still rejected
  `Y` as an unknown `insurance_included` category. Comparing Rust's advertised
  enum values with its normalizer showed that `Y` and `N` were missing from
  the accepted aliases.  added both canonical aliases and an end-to-end
  regression test that maps `insured` to `Y` and passes the result through
  Rust validation.

## Verification

- Built and installed the Rust extension with the local Rust and C++ toolchain.
- Ran the full 23-test `unittest` suite against PostgreSQL in an earlier
  verification run.
- Reran all four warehouse integration tests against the isolated
  `warehouse_test` database; all four passed.
- Ran Django system checks and targeted API, simulator, profiling, and
  scheduler tests.
- After the Gemini timeout fix, ran all seven category-mapping tests,
  including a mocked SDK timeout and the preservation-of-existing-data check.
- Rebuilt and reinstalled the Rust extension after the enum fix; the
  32-test suite completed successfully: 28 passed and four PostgreSQL
  integration tests were skipped because `WAREHOUSE_DSN` was unset. The
  end-to-end mapping test exercises `insured` → `Y` through the Rust validator.
- After adding the mapping display, used browser automation with mocked
  successful and rejected sync responses to verify the timestamp, source,
  canonical value, file, field, and occurrence count are rendered. This did not
  call Gemini or PostgreSQL.
- A 200 MB stress test and a live Gemini-to-PostgreSQL sync after the final
  changes were not performed. The final browser check used mocked responses,
  and the PostgreSQL tests were skipped in that run; those limits should not be
  described as full end-to-end verification.
- Manually exercised dashboard upload/sync and inspected tenant/type row counts
  and load results with PostgreSQL queries. Those checks caught the RETAIL vs.
  COMMERCIAL mismatch noted above; that mismatch was reported rather than
  treated as a successful RETAIL result.
- Reviewed code paths and test behavior rather than accepting generated
  explanations or test output without checking them against the repository and
  database.

## Deliberate limits on AI use

- Gemini is optional and disabled by default. It only proposes a mapping for
  unknown values in configured enum fields; Rust remains the final validator.
- No real bank CSVs or customer records were generated or altered with AI.
  Copilot did help create a small synthetic CSV example for manually testing
  Gemini; it was separate from the bank sample files. The deterministic Rust
  validator handles dates, amounts, rates, required fields, and relationship
  checks.
- No real loan/customer records were provided to Claude or Copilot. Synthetic
  example rows and schemas were used in test and demonstration discussions.
- When enabled, Gemini receives only a single unknown category label plus the
  field and allowed enum options needed to classify it. The free-tier data-use
  policy is disclosed in the README, and Gemini calls are not made by tests.
