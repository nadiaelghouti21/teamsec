# Financial Data Integration Adapter

## Setup
    pip install -r requirements.txt

## Run the bank simulator
    python external_bank/app.py 8001
    curl -F file=@credits.csv http://localhost:8001/bank/BANK001/RETAIL/credit/upload
    curl http://localhost:8001/bank/BANK001/RETAIL/credit/data

## Tests
    python -m unittest discover -s tests -t .
