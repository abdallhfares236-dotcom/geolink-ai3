"""Read-only queue readiness diagnostics for the bounded OpenRouter worker."""
from __future__ import annotations

import json
import math
import os
from sqlalchemy import create_engine, text


def _postgres_url(database_url: str) -> str:
    if not isinstance(database_url, str) or not database_url.strip():
        raise ValueError("GEOLINK_DATABASE_URL is required")
    url = database_url.strip()
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+psycopg://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    if not url.startswith("postgresql+psycopg://"):
        raise ValueError("the approved-work probe requires PostgreSQL")
    return url


def _json_list(value: object) -> list[object] | None:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, list) else None
    return None


def _has_live_free_openrouter_approval(row: object) -> bool:
    """Fail closed unless the exact task has a live, free-only OpenRouter approval."""
    status = row["approval_status"]
    if status != "approved":
        return False
    try:
        expires_at = float(row["approval_expires_at"])
        now_epoch = float(row["now_epoch"])
    except (TypeError, ValueError, OverflowError):
        return False
    if not math.isfinite(expires_at) or not math.isfinite(now_epoch) or expires_at <= now_epoch:
        return False
    if row["allow_free_calls"] is not True or row["allow_paid_calls"] is not False:
        return False
    providers = _json_list(row["allowed_providers_json"])
    models = _json_list(row["allowed_models_json"])
    model = row["task_model"]
    if providers != ["openrouter"] or not isinstance(models, list):
        return False
    if not isinstance(model, str) or not model.strip() or model not in models:
        return False
    return model.endswith(":free") and model != "explicit-model:free"


def queue_readiness_snapshot(database_url: str) -> dict[str, object]:
    """Return aggregate queue counts without exposing task payloads or credentials."""
    engine = create_engine(_postgres_url(database_url), pool_pre_ping=True, future=True)
    try:
        with engine.connect() as connection:
            now_epoch = float(connection.execute(
                text("SELECT EXTRACT(EPOCH FROM clock_timestamp())")
            ).scalar_one())
            rows = connection.execute(text("""
                SELECT j.status, j.available_at, j.task_type,
                       p.status AS approval_status,
                       p.expires_at AS approval_expires_at,
                       p.allow_free_calls, p.allow_paid_calls,
                       p.allowed_providers_json, p.allowed_models_json,
                       j.payload_json::jsonb #>> '{task_request,model_name}' AS task_model
                FROM geolink_jobs AS j
                LEFT JOIN geolink_provider_approvals AS p
                  ON p.task_id = j.payload_json::jsonb #>> '{task_request,task_id}'
            """)).mappings().all()

        counts: dict[tuple[str, str], dict[str, int]] = {}
        for row in rows:
            status = str(row["status"])
            task_type = str(row["task_type"] or "")
            if task_type.startswith("ai.task.approved.openrouter"):
                route_class = (
                    "approved_openrouter"
                    if _has_live_free_openrouter_approval(row)
                    else "approved_other"
                )
            elif task_type.startswith("ai.task.approved."):
                route_class = "approved_other"
            else:
                route_class = "unapproved"
            group = counts.setdefault((status, route_class), {"task_count": 0, "ready_count": 0})
            group["task_count"] += 1
            if (
                status == "queued"
                and route_class == "approved_openrouter"
                and float(row["available_at"]) <= now_epoch
            ):
                group["ready_count"] += 1

        groups = [
            {
                "status": status,
                "route_class": route_class,
                "task_count": values["task_count"],
                "ready_count": values["ready_count"],
            }
            for (status, route_class), values in sorted(counts.items())
        ]
        queued = [item for item in groups if item["status"] == "queued"]
        ready_openrouter = sum(
            item["ready_count"] for item in queued
            if item["route_class"] == "approved_openrouter"
        )
        return {
            "groups": groups,
            "queued_total": sum(item["task_count"] for item in queued),
            "queued_unapproved": sum(
                item["task_count"] for item in queued if item["route_class"] == "unapproved"
            ),
            "queued_approved_other": sum(
                item["task_count"] for item in queued if item["route_class"] == "approved_other"
            ),
            "queued_approved_openrouter": sum(
                item["task_count"] for item in queued if item["route_class"] == "approved_openrouter"
            ),
            "ready_approved_openrouter": ready_openrouter,
            "has_ready_approved_openrouter_work": ready_openrouter > 0,
        }
    finally:
        engine.dispose()


def has_ready_approved_work(database_url: str) -> bool:
    """Compatibility predicate used by the worker workflow gate."""
    return bool(queue_readiness_snapshot(database_url)["has_ready_approved_openrouter_work"])


def main() -> int:
    snapshot = queue_readiness_snapshot(os.getenv("GEOLINK_DATABASE_URL", ""))
    ready = bool(snapshot["has_ready_approved_openrouter_work"])
    output = os.getenv("GITHUB_OUTPUT", "").strip()
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"has_work={'true' if ready else 'false'}\\n")
            handle.write(f"queued_total={snapshot['queued_total']}\\n")
            handle.write(f"queued_unapproved={snapshot['queued_unapproved']}\\n")
            handle.write(f"queued_approved_openrouter={snapshot['queued_approved_openrouter']}\\n")
            handle.write(f"ready_approved_openrouter={snapshot['ready_approved_openrouter']}\\n")
    print(json.dumps({"event": "queue_readiness", "snapshot": snapshot}, sort_keys=True))
    print(
        "Approved OpenRouter work is ready."
        if ready else "No approved OpenRouter work; skipping the worker session."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
