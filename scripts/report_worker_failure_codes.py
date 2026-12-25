"""Read-only, privacy-preserving summary of recent PostgreSQL worker failures."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
import os
import re
from typing import Any

from sqlalchemy import create_engine, text


_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_.-]{0,79}$")
_SAFE_EXCEPTION = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,79}$")
_VALUE_ERROR_CODES = {
    "OpenRouter requires an explicit free-only model ID ending in :free.": "openrouter_model_id_invalid",
    "OpenRouter credential is not configured.": "openrouter_credential_missing",
    "provider approval is required": "provider_approval_missing",
    "task is not approved for this provider": "provider_approval_denied",
}


def classify_worker_error(value: Any) -> str:
    """Reduce a stored error to an allowlisted machine code; never return raw text."""
    if not isinstance(value, str) or not value.strip():
        return "worker_error_unavailable"
    raw = value.strip()
    exception_name, separator, message = raw.partition(":")
    if not separator:
        exception_name, message = raw, ""
    exception_name = exception_name.strip()
    message = message.strip()
    if exception_name == "ModelTaskExecutionError" and _SAFE_CODE.fullmatch(message):
        return message
    if exception_name == "ValueError" and message in _VALUE_ERROR_CODES:
        return _VALUE_ERROR_CODES[message]
    if exception_name in {"TimeoutError", "socket.timeout"}:
        return "provider_timeout"
    if exception_name in {"URLError", "ConnectionError"}:
        return "provider_transport_error"
    if exception_name in {"HTTPError"}:
        return "provider_http_error"
    if exception_name == "ProviderPolicyError":
        return "provider_policy_error"
    if exception_name == "LeaseError":
        return "worker_lease_error"
    if _SAFE_EXCEPTION.fullmatch(exception_name):
        return "worker_" + exception_name.lower()[:64]
    return "worker_failure_unclassified"


def build_report(rows: list[dict[str, Any]]) -> dict[str, Any]:
    counts: Counter[tuple[str, str, str]] = Counter()
    for row in rows:
        status = row.get("status")
        task_type = row.get("task_type")
        status = status if status in {"queued", "running", "failed", "completed"} else "unknown"
        task_type = task_type if isinstance(task_type, str) and re.fullmatch(
            r"[a-z][a-z0-9_.-]{0,119}", task_type
        ) else "unrecognized_task_type"
        counts[(status, task_type, classify_worker_error(row.get("last_error")))] += 1
    items = [
        {"status": status, "task_type": task_type, "error_code": code, "count": count}
        for (status, task_type, code), count in sorted(counts.items())
    ]
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "scope": "read-only PostgreSQL worker failure diagnostics; no payloads or raw errors exposed",
        "records_scanned": len(rows),
        "groups": items[:100],
    }


def main() -> int:
    database_url = os.getenv("GEOLINK_DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("GEOLINK_DATABASE_URL is required")
    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql+psycopg://", 1)
    elif database_url.startswith("postgresql://"):
        database_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    if not database_url.startswith("postgresql+psycopg://"):
        raise ValueError("diagnostics require PostgreSQL with psycopg")
    engine = create_engine(database_url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
    try:
        with engine.connect() as connection:
            with connection.begin():
                connection.execute(text("SET TRANSACTION READ ONLY"))
                rows = connection.execute(text("""
                    SELECT status, task_type, last_error
                    FROM geolink_jobs
                    WHERE last_error IS NOT NULL
                    ORDER BY updated_at DESC
                    LIMIT 100
                """)).mappings().all()
                report = build_report([dict(row) for row in rows])
                connection.rollback()
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
