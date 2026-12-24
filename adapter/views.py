import codecs
import csv
import hmac
import json
import os
import tempfile
from functools import wraps
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.core.serializers.json import DjangoJSONEncoder
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from adapter.profiling import profile_dataset
from adapter.warehouse import load_dataset, tenant_transaction


TENANTS = {"BANK001", "BANK002", "BANK003"}
LOAN_TYPES = {"RETAIL", "COMMERCIAL"}
BANK_BASE_URL = "http://127.0.0.1:8001"
CHUNK_SIZE = 64 * 1024
MAX_PAGE_SIZE = 100


def _error(message, status):
    return JsonResponse({"error": message}, status=status)


def _api_keys():
    raw = os.environ.get("API_KEYS", "")
    try:
        keys = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("API_KEYS must be a JSON object") from exc
    if not isinstance(keys, dict) or not keys:
        raise ValueError("API_KEYS must be a non-empty JSON object")
    if any(tenant not in TENANTS or not isinstance(key, str) or not key for tenant, key in keys.items()):
        raise ValueError("API_KEYS must map valid tenant IDs to non-empty strings")
    if len(set(keys.values())) != len(keys):
        raise ValueError("Each tenant must have a unique API key")
    return keys

# checks the X-API-Key header and attaches the authorized tenant to the request.
def require_api_key(view):
    @wraps(view)
    def authenticated(request, *args, **kwargs):
        try:
            keys = _api_keys()
        except ValueError as exc:
            return _error(str(exc), 503)

        supplied = request.headers.get("X-API-Key", "")
        supplied_bytes = supplied.encode("utf-8")
        tenant_id = None
        for tenant, expected in keys.items():
            if hmac.compare_digest(supplied_bytes, expected.encode("utf-8")):
                tenant_id = tenant
        if tenant_id is None:
            return _error("A valid X-API-Key header is required", 401)

        request.tenant_id = tenant_id
        return view(request, *args, **kwargs)

    return authenticated

# gets the PostgreSQL connection string from 
def _warehouse_dsn():
    dsn = os.environ.get("WAREHOUSE_DSN")
    if not dsn:
        return None
    return dsn


def index(request):
    return render(request, "adapter/index.html", {
        "bank_base_url": os.environ.get("BANK_BASE_URL", BANK_BASE_URL).rstrip("/"),
    })

# Allows only RETAIL or COMMERCIAL.
def _valid_loan_type(value):
    return value in LOAN_TYPES

# If a request specifies a tenant, checks that it matches the tenant identified by its API key.
def _tenant_query_matches(request):
    requested = request.GET.get("tenant_id")
    return requested is None or requested == request.tenant_id

#  Reads the bank response in 64 KB chunks and decodes UTF-8 safely across chunk boundaries.
def _read_more(response, decoder, buffer):
    chunk = response.read(CHUNK_SIZE)
    if not chunk:
        return buffer + decoder.decode(b"", final=True), False
    return buffer + decoder.decode(chunk), True

# Parses and yields JSON row objects incrementally, instead of loading the whole response into memory.
def _iter_bank_rows(response):
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    buffer = ""
    rows_array = False
    first_row = True
    has_more = True
    json_decoder = json.JSONDecoder()

    while True:
        if not rows_array:
            marker = buffer.find('"rows"')
            if marker >= 0:
                colon = buffer.find(":", marker + len('"rows"'))
                if colon >= 0:
                    bracket = buffer.find("[", colon + 1)
                    if bracket >= 0:
                        buffer = buffer[bracket + 1:]
                        rows_array = True
            if not rows_array:
                if not has_more:
                    raise ValueError("Bank response has no rows array")
                buffer, has_more = _read_more(response, decoder, buffer)
                continue

        buffer = buffer.lstrip()
        if not buffer:
            if not has_more:
                raise ValueError("Bank response ended before the rows array closed")
            buffer, has_more = _read_more(response, decoder, buffer)
            continue

        if first_row and buffer[0] == "]":
            return
        if not first_row:
            if buffer[0] == "]":
                return
            if buffer[0] != ",":
                if not has_more:
                    raise ValueError("Malformed bank response rows array")
                buffer, has_more = _read_more(response, decoder, buffer)
                continue
            buffer = buffer[1:].lstrip()
            first_row = True
            if not buffer:
                continue

        try:
            row, end = json_decoder.raw_decode(buffer)
        except json.JSONDecodeError:
            if not has_more:
                raise ValueError("Malformed or incomplete bank response row")
            buffer, has_more = _read_more(response, decoder, buffer)
            continue

        if not isinstance(row, dict):
            raise ValueError("Bank response rows must be JSON objects")
        yield row
        buffer = buffer[end:]
        first_row = False

# Downloads the bank CSV from the given URL, checks for changes using ETag, and writes it to the specified path. Returns the new ETag and a boolean indicating whether the file was updated.
def _download_bank_csv(url, path, etag=None):
    request = Request(url, headers={"If-None-Match": etag}) if etag else url
    try:
        response_context = urlopen(request, timeout=600)
    except HTTPError as exc:
        if exc.code == 304:
            return exc.headers.get("ETag", etag), False
        raise

    with response_context as response:
        status = getattr(response, "status", 200)
        current_etag = getattr(response, "headers", {}).get("ETag", etag)
        if status == 304:
            return current_etag, False
        if status != 200:
            raise ValueError("Bank simulator returned an unexpected status")
        rows = _iter_bank_rows(response)
        try:
            first = next(rows)
        except StopIteration as exc:
            raise ValueError("Bank response contains no data rows") from exc

        columns = list(first)
        with open(path, "w", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, fieldnames=columns, extrasaction="raise")
            writer.writeheader()
            writer.writerow(first)
            writer.writerows(rows)
    return current_etag, True

# Writes the bank CSV from the given URL to the specified path.
def _write_bank_csv(url, path):
    _download_bank_csv(url, path)

# Builds the bank simulator URL for a tenant, loan type, and file kind.
def _simulator_url(tenant_id, loan_type, kind):
    return f"{os.environ.get('BANK_BASE_URL', BANK_BASE_URL).rstrip('/')}/bank/{tenant_id}/{loan_type}/{kind}/data"

# Reads and validates the JSON body of a request, returning the parsed object or an error response.
def _json_body(request):
    if request.content_type != "application/json":
        return None, _error("Content-Type must be application/json", 415)
    try:
        body = json.loads(request.body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, _error("Request body must be valid JSON", 400)
    if not isinstance(body, dict):
        return None, _error("Request body must be a JSON object", 400)
    return body, None

# Accepts a POST, verifies the API key’s tenant, downloads both bank files, and calls the warehouse loader
@require_api_key
@require_POST
def sync(request):
    body, error = _json_body(request)
    if error:
        return error

    tenant_id = body.get("tenant_id")
    loan_type = body.get("loan_type")
    if tenant_id != request.tenant_id:
        return _error("API key does not authorize the requested tenant", 403)
    if not _valid_loan_type(loan_type):
        return _error("loan_type must be RETAIL or COMMERCIAL", 400)

    dsn = _warehouse_dsn()
    if dsn is None:
        return _error("WAREHOUSE_DSN is not configured", 503)

    try:
        with tempfile.TemporaryDirectory() as temporary_directory:
            credit_path = Path(temporary_directory, "credit.csv")
            payment_path = Path(temporary_directory, "payment_plan.csv")
            _write_bank_csv(_simulator_url(tenant_id, loan_type, "credit"), credit_path)
            _write_bank_csv(_simulator_url(tenant_id, loan_type, "payment_plan"), payment_path)
            report = load_dataset(dsn, tenant_id, loan_type, credit_path, payment_path)
    except (HTTPError, URLError, UnicodeDecodeError, ValueError, csv.Error) as exc:
        return _error(f"Bank sync failed: {exc}", 502)

    return JsonResponse(report, status=200 if report.get("valid") else 422)

# Accepts a GET and returns a page of that tenant’s loan records from PostgreSQL.
@require_api_key
@require_GET
def data(request):
    if not _tenant_query_matches(request):
        return _error("API key does not authorize the requested tenant", 403)

    loan_type = request.GET.get("loan_type")
    if not _valid_loan_type(loan_type):
        return _error("loan_type must be RETAIL or COMMERCIAL", 400)

    try:
        page = int(request.GET.get("page", "1"))
        page_size = int(request.GET.get("page_size", "50"))
    except ValueError:
        return _error("page and page_size must be integers", 400)
    if page < 1 or not 1 <= page_size <= MAX_PAGE_SIZE:
        return _error(f"page must be positive and page_size must be between 1 and {MAX_PAGE_SIZE}", 400)

    dsn = _warehouse_dsn()
    if dsn is None:
        return _error("WAREHOUSE_DSN is not configured", 503)

    offset = (page - 1) * page_size
    with tenant_transaction(dsn, request.tenant_id, loan_type) as conn:
        total = conn.execute(
            "SELECT count(*) FROM warehouse.loans WHERE loan_type = %s",
            (loan_type,),
        ).fetchone()[0]
        cursor = conn.execute(
            "SELECT * FROM warehouse.loans WHERE loan_type = %s "
            "ORDER BY loan_account_number LIMIT %s OFFSET %s",
            (loan_type, page_size, offset),
        )
        columns = [column.name for column in cursor.description]
        results = [dict(zip(columns, row)) for row in cursor.fetchall()]

    return JsonResponse({
        "tenant_id": request.tenant_id,
        "loan_type": loan_type,
        "page": page,
        "page_size": page_size,
        "total": total,
        "results": results,
    }, encoder=DjangoJSONEncoder)

# Accepts a GET and returns profile statistics for the tenant’s loans and payments.
@require_api_key
@require_GET
def profiling(request):
    if not _tenant_query_matches(request):
        return _error("API key does not authorize the requested tenant", 403)

    loan_type = request.GET.get("loan_type")
    if not _valid_loan_type(loan_type):
        return _error("loan_type must be RETAIL or COMMERCIAL", 400)

    dsn = _warehouse_dsn()
    if dsn is None:
        return _error("WAREHOUSE_DSN is not configured", 503)

    with tenant_transaction(dsn, request.tenant_id, loan_type) as conn:
        tables = profile_dataset(conn, loan_type)

    return JsonResponse({
        "tenant_id": request.tenant_id,
        "loan_type": loan_type,
        "tables": tables,
    })
