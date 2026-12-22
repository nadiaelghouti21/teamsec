import tempfile
from pathlib import Path

from adapter.views import (
    LOAN_TYPES,
    TENANTS,
    _download_bank_csv,
    _simulator_url,
    _warehouse_dsn,
    load_dataset,
)


KINDS = ("credit", "payment_plan")


def sync_if_changed(versions, tenant_id, loan_type):
    """Fetch and load a changed bank dataset, updating versions only if valid."""
    dsn = _warehouse_dsn()
    if dsn is None:
        raise RuntimeError("WAREHOUSE_DSN is not configured")
    if tenant_id not in TENANTS or loan_type not in LOAN_TYPES:
        raise ValueError("Unknown tenant or loan type")

    updated_versions = {}
    changed = {}
    with tempfile.TemporaryDirectory() as temporary_directory:
        paths = {
            kind: Path(temporary_directory, f"{kind}.csv")
            for kind in KINDS
        }
        for kind in KINDS:
            key = (tenant_id, loan_type, kind)
            etag, has_changed = _download_bank_csv(
                _simulator_url(tenant_id, loan_type, kind),
                paths[kind],
                versions.get(key),
            )
            updated_versions[key] = etag
            changed[kind] = has_changed

        if not any(changed.values()):
            return {"changed": False}

        for kind in KINDS:
            if not changed[kind]:
                etag, _ = _download_bank_csv(
                    _simulator_url(tenant_id, loan_type, kind),
                    paths[kind],
                )
                updated_versions[(tenant_id, loan_type, kind)] = etag

        report = load_dataset(
            dsn,
            tenant_id,
            loan_type,
            paths["credit"],
            paths["payment_plan"],
        )

    if report.get("valid"):
        versions.update(updated_versions)
    return {"changed": True, "report": report}
