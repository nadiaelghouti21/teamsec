# AI tool usage

## Tools used

- **Copilot SDK in VS Code (AI assistant):** explored the existing code,
  proposed implementation steps, wrote and revised the Django API, profiling,
  scheduling, dashboard, tests, and project documentation.
- **Local Python, Rust, Django, and PostgreSQL tools:** built and executed the
  code and tests. No bank or customer data was sent to an AI service.

## Important prompts (excerpts)

1. “Read the existing code and README before changing anything. Start by
   running the tests, then propose a short plan for step 4.”
2. “Let’s download the required files to run the tests then implement step 4.”
3. “Yes please start” (in response to implementing the profiling endpoint).
4. “Implement the steps left” (scheduled sync, dashboard, and documentation).

## Suggestions reviewed and corrected

- The initial profiling implementation relied on tenant RLS but omitted the
  loan-type predicate. A live PostgreSQL request showed that the RETAIL profile
  included COMMERCIAL rows for the same tenant. The query was corrected to
  filter by loan type, and a regression assertion verifies the profile contains
  only the requested type.
- The first chunked JSON parser iteration mishandled its end-of-stream state.
  A small-chunk test with a split UTF-8 character exposed the bug; the parser
  state was corrected and the API test now fragments the response deliberately.
- Docker was initially described as the easiest database option without
  accounting for the machine's administrator/virtualization restrictions.
  After the user reported the limitation, local PostgreSQL was discussed as an
  alternative. The user subsequently started PostgreSQL in Docker and ran the
  warehouse tests successfully.
- Initial test runs skipped PostgreSQL integration tests when no DSN was
  configured. The user configured a running PostgreSQL database; the complete
  suite then passed with the warehouse tests enabled.

## Verification

- Built and installed the Rust extension using the local Rust and Visual C++
  toolchains.
- Ran focused API, simulator, profiling, and scheduler tests.
- Ran the full `unittest` suite against PostgreSQL, including row-level
  security, replacement, and invalid-data-preservation tests.
- Ran Django's system check and made a live profiling request against the
  PostgreSQL database.
- Reviewed the live profile for tenant and loan-type scope. This review found
  the missing loan-type filter described above.

## Deliberate non-use of AI

No LLM was used to interpret bank category values or process loan/customer
records. The optional LLM mapping feature is not implemented; deterministic
normalization remains local and testable, and no financial data is sent to an
external model.
