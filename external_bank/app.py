"""Simulated bank web service: a single-file Django app with file storage."""
import csv, json, os, sys, tempfile, threading
from pathlib import Path

from django.conf import settings
from django.http import HttpResponse


class CorsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        origins = {
            origin.strip()
            for origin in os.environ.get( # controls which browser pages can submit upload requests to the simulator.
                "BANK_CORS_ORIGINS",
                "http://127.0.0.1:8000,http://localhost:8000",
            ).split(",")
            if origin.strip()
        }
        origin = request.headers.get("Origin")
        if request.method == "OPTIONS":
            response = HttpResponse(status=204 if origin in origins else 403)
        else:
            response = self.get_response(request)

        if origin in origins:
            response["Access-Control-Allow-Origin"] = origin
            response["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
            response["Access-Control-Allow-Headers"] = "Content-Type, If-None-Match"
            response["Access-Control-Expose-Headers"] = "ETag"
            response["Vary"] = "Origin"
        return response

if not settings.configured:
    settings.configure(
        DEBUG=False, ROOT_URLCONF=__name__, ALLOWED_HOSTS=["*"],
        SECRET_KEY="simulator-only", MIDDLEWARE=[f"{__name__}.CorsMiddleware"],
    )

from django.http import JsonResponse, StreamingHttpResponse
from django.urls import path
from django.views.decorators.http import require_GET, require_POST

TENANTS = {"BANK001", "BANK002", "BANK003"}
LOAN_TYPES = {"RETAIL", "COMMERCIAL"}
KINDS = {"credit", "payment_plan"}
LOCK = threading.Lock()  # enough for one simulator process


def data_path(tenant, loan_type, kind): # checks that the requested tenant, loan type, and file kind are valid.
    if tenant not in TENANTS or loan_type not in LOAN_TYPES or kind not in KINDS:
        return None
    root = Path(os.environ.get("BANK_DATA_DIR", "bank_data"))
    return root / tenant / loan_type / f"{kind}.csv"


def error(message, status):
    return JsonResponse({"error": message}, status=status)


def read_header(line):
    delimiter = ";" if line.count(";") > line.count(",") else ","
    return next(csv.reader([line], delimiter=delimiter), []), delimiter


def save(request, tenant, loan_type, kind, append):
    target = data_path(tenant, loan_type, kind)
    upload = request.FILES.get("file")
    if target is None:
        return error("unknown tenant, loan type or file kind", 404)
    if upload is None:
        return error("multipart field 'file' is required", 400)
    with LOCK:
        if append and not target.exists():
            return error("nothing to update yet, upload first", 409)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as out:
                if append:
                    last = b"\n"
                    with target.open("rb") as old:
                        old_header = old.readline()
                        out.write(old_header)
                        last = old_header[-1:]
                        while chunk := old.read(1 << 20):
                            out.write(chunk)
                            last = chunk[-1:]
                    new_header = upload.readline()
                    if new_header.decode("utf-8-sig").strip() != old_header.decode("utf-8-sig").strip():
                        return error("header does not match current data", 409)
                    if last != b"\n":
                        out.write(b"\n")
                    while chunk := upload.read(1 << 20):
                        out.write(chunk)
                else:
                    for chunk in upload.chunks():
                        out.write(chunk)
            os.replace(tmp, target)  # readers see the old file or the new one
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    return JsonResponse({"status": "ok", "version": version(target.stat())}, status=201)


def version(stat):
    return f"{stat.st_mtime_ns}-{stat.st_size}"


@require_POST
def upload(request, tenant, loan_type, kind): # Upload replaces the simulator’s current file. (not used at the moment)
    return save(request, tenant, loan_type, kind, append=False)


@require_POST # Update appends rows to an existing file, but only if the new CSV header matches the old one.
def update(request, tenant, loan_type, kind):
    return save(request, tenant, loan_type, kind, append=True)


@require_GET
def data(request, tenant, loan_type, kind):
    target = data_path(tenant, loan_type, kind)
    if target is None or not target.exists():
        return error("no data", 404)
    handle = target.open(encoding="utf-8-sig", newline="")
    current = version(os.fstat(handle.fileno()))
    etag = f'"{current}"'
    if request.headers.get("If-None-Match") == etag:
        handle.close()
        return StreamingHttpResponse([], status=304, headers={"ETag": etag})

    def stream():  # one row at a time, so large files never sit in memory
        with handle:
            columns, delimiter = read_header(handle.readline())
            yield '{"version": %s, "rows": [' % json.dumps(current)
            for i, row in enumerate(csv.DictReader(handle, fieldnames=columns, delimiter=delimiter)):
                yield ("," if i else "") + json.dumps(row, ensure_ascii=False)
            yield "]}"

    return StreamingHttpResponse(stream(), content_type="application/json", headers={"ETag": etag})


base = "bank/<str:tenant>/<str:loan_type>/<str:kind>/"
urlpatterns = [
    path(base + "upload", upload),
    path(base + "update", update),
    path(base + "data", data),
]

if __name__ == "__main__":
    from django.core.management import execute_from_command_line
    execute_from_command_line([sys.argv[0], "runserver", *sys.argv[1:]])
else:
    from django.core.wsgi import get_wsgi_application
    application = get_wsgi_application()
