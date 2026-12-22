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

## Data rules
- Errors reject the whole dataset: missing required value, bad type or range,
  unknown category, duplicate loan or installment, payment without a loan.
- Warnings are counted but do not reject, because the sample data triggers them widely:
  balance above original amount, installment counts that do not add up,
  installment amount different from the sum of its components.
- Dates become YYYY-MM-DD. Rates become decimal fractions; a bare value >= 1 is read
  as percent (as in the sample files), a value below 1 as already decimal.
