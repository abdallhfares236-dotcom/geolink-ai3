"""Read-only, privacy-preserving summary of recent PostgreSQL worker failures."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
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
        return "no_prior_failure"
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
    if exception_name == "HTTPError":
        return "provider_http_error"
    if exception_name == "ProviderPolicyError":
        return "provider_policy_error"
    if exception_name == "LeaseError":
        return "worker_lease_error"
    if _SAFE_EXCEPTION.fullmatch(exception_name):
        return "worker_" + exception_name.lower()[:64]
    return "worker_failure_unclassified"


def _parse_allowlist(value: Any) -> list[Any] | None:
    """Accept PostgreSQL JSONB values and legacy JSON text without guessing."""
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, list) else None
    return None


def _expiry_timestamp(value: Any) -> float | None:
    """Parse expiry values without treating non-finite or out-of-range values as valid."""
    try:
        if isinstance(value, datetime):
            selected = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
            timestamp = selected.timestamp()
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            timestamp = float(value)
        elif isinstance(value, str):
            selected = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if selected.tzinfo is None:
                selected = selected.replace(tzinfo=timezone.utc)
            timestamp = selected.timestamp()
        else:
            return None
    except (OverflowError, OSError, ValueError):
        return None
    return timestamp if math.isfinite(timestamp) else None


def diagnose_approval(row: dict[str, Any]) -> str:
    """Check task-specific approval fields fail-closed; never infer a missing model."""
    approval_status = row.get("approval_status")
    if not approval_status:
        return "approval_missing"
    if approval_status != "approved":
        return "approval_not_active"
    expiry = _expiry_timestamp(row.get("approval_expires_at"))
    if expiry is None:
        return "approval_expiry_invalid"
    if expiry <= datetime.now(timezone.utc).timestamp():
        return "approval_expired"
    if row.get("allow_free_calls") is not True:
        return "free_calls_not_authorized"
    providers = _parse_allowlist(row.get("allowed_providers_json"))
    models = _parse_allowlist(row.get("allowed_models_json"))
    if providers is None or models is None:
        return "approval_allowlist_invalid"
    if "openrouter" not in providers:
        return "openrouter_not_allowlisted"
    if not models:
        return "approved_model_missing"
    requested_model = row.get("task_model")
    if not isinstance(requested_model, str) or not requested_model.strip():
        # Match the worker's resolver: a single explicitly approved model is
        # sufficient when the task payload intentionally omits model_name.
        requested_model = models[0] if len(models) == 1 else None
    if not isinstance(requested_model, str) or not requested_model.strip():
        return "task_model_missing"
    if requested_model not in models:
        return "model_not_approved"
    if not requested_model.endswith(":free") or requested_model == "explicit-model:free":
        return "approved_model_not_explicit_free"
    return "approval_eligible"


def _safe_task_ref(task_id: Any, key: str | bytes | None) -> str | None:
    """Return a keyed opaque correlator; a plain hash exposes predictable IDs."""
    if not isinstance(task_id, str) or not task_id.strip() or not key:
        return None
    key_bytes = key.encode("utf-8") if isinstance(key, str) else key
    derived_key = hashlib.sha256(key_bytes).digest()
    return hmac.new(derived_key, task_id.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def _safe_timestamp(value: Any) -> str | None:
    """Normalize PostgreSQL epoch columns and datetime values to UTC ISO-8601."""
    if isinstance(value, datetime):
        selected = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return selected.astimezone(timezone.utc).isoformat()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            timestamp = float(value)
            if not math.isfinite(timestamp):
                return None
            return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _route_class(task_type: Any) -> str:
    if not isinstance(task_type, str):
        return "unrecognized"
    if task_type.startswith("ai.task.approved.openrouter."):
        return "approved_openrouter_route"
    if task_type.startswith("ai.task."):
        return "generic_unapproved_route"
    return "other_route"


def build_report(rows: list[dict[str, Any]], *, task_ref_key: str | bytes | None = None) -> dict[str, Any]:
    counts: Counter[tuple[str, str, str, str]] = Counter()
    records: list[dict[str, Any]] = []
    for row in rows:
        status = row.get("status")
        task_type = row.get("task_type")
        status = status if status in {"queued", "running", "failed", "completed"} else "unknown"
        task_type = task_type if isinstance(task_type, str) and re.fullmatch(
            r"[a-z][a-z0-9_.-]{0,119}", task_type
        ) else "unrecognized_task_type"
        error_code = classify_worker_error(row.get("last_error"))
        approval_diagnosis = diagnose_approval(row)
        counts[(status, task_type, error_code, approval_diagnosis)] += 1
        records.append({
            "task_ref": _safe_task_ref(row.get("task_id"), task_ref_key),
            "status": status,
            "route_class": _route_class(task_type),
            "error_code": error_code,
            "approval_diagnosis": approval_diagnosis,
            "created_at": _safe_timestamp(row.get("created_at")),
            "updated_at": _safe_timestamp(row.get("updated_at")),
        })
    items = [
        {"status": status, "task_type": task_type, "error_code": code,
         "approval_diagnosis": approval, "count": count}
        for (status, task_type, code, approval), count in sorted(counts.items())
    ]
    pending_approval_count = sum(
        row.get("status") == "queued"
        and not str(row.get("task_type") or "").startswith("ai.task.approved.")
        and diagnose_approval(row) != "approval_eligible"
        for row in rows
    )
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "scope": "read-only PostgreSQL worker diagnostics; task IDs use keyed HMAC correlators; payloads and raw errors are excluded",
        "records_scanned": len(rows),
        "pending_task_approval_count": pending_approval_count,
        "groups": items[:100],
        "records": records[:100],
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
                    SELECT j.status, j.task_type, j.last_error,
                           j.payload_json::jsonb #>> '{task_request,task_id}' AS task_id,
                           j.created_at, j.updated_at,
                           p.status AS approval_status,
                           p.allowed_providers_json, p.allowed_models_json,
                           p.allow_free_calls, p.expires_at AS approval_expires_at,
                           j.payload_json::jsonb #>> '{task_request,model_name}' AS task_model
                    FROM geolink_jobs AS j
                    LEFT JOIN geolink_provider_approvals AS p
                      ON p.task_id = j.payload_json::jsonb #>> '{task_request,task_id}'
                    WHERE j.last_error IS NOT NULL
                       OR (j.status = 'queued' AND j.task_type !~ '^ai\\.task\\.approved\\.')
                    ORDER BY j.updated_at DESC
                    LIMIT 100
                """)).mappings().all()
                hash_key = os.getenv("GEOLINK_DIAGNOSTIC_HASH_KEY") or database_url
                report = build_report([dict(row) for row in rows], task_ref_key=hash_key)
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
