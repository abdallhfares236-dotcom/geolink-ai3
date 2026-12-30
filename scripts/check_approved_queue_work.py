"""Read-only queue readiness diagnostics for the bounded OpenRouter worker."""
from __future__ import annotations

import json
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


def queue_readiness_snapshot(database_url: str) -> dict[str, object]:
    """Return aggregate queue counts without exposing task payloads or credentials."""
    engine = create_engine(_postgres_url(database_url), pool_pre_ping=True, future=True)
    try:
        with engine.connect() as connection:
            rows = connection.execute(text("""
                SELECT status, route_class, COUNT(*) AS task_count,
                       COUNT(*) FILTER (
                           WHERE status = 'queued'
                             AND available_at <= EXTRACT(EPOCH FROM clock_timestamp())
                       ) AS ready_count
                FROM (
                    SELECT status, available_at,
                           CASE
                               WHEN task_type LIKE 'ai.task.approved.openrouter%'
                                AND EXISTS (
                                    SELECT 1
                                    FROM geolink_provider_approvals AS approval
                                    WHERE approval.task_id =
                                        (payload_json::jsonb #>> '{task_request,task_id}')
                                      AND approval.status = 'approved'
                                      AND approval.expires_at > EXTRACT(EPOCH FROM clock_timestamp())
                                      AND approval.allow_free_calls IS TRUE
                                      AND approval.allow_paid_calls IS FALSE
                                      AND approval.allowed_providers_json::jsonb ? 'openrouter'
                                      AND approval.allowed_models_json::jsonb ?
                                          (payload_json::jsonb #>> '{task_request,model_name}')
                                )
                                   THEN 'approved_openrouter'
                               WHEN task_type LIKE 'ai.task.approved.%'
                                   THEN 'approved_other'
                               ELSE 'unapproved'
                           END AS route_class
                    FROM geolink_jobs
                ) AS classified
                GROUP BY status, route_class
                ORDER BY status, route_class
            """)).mappings().all()

        groups = [
            {
                "status": str(row["status"]),
                "route_class": str(row["route_class"]),
                "task_count": int(row["task_count"]),
                "ready_count": int(row["ready_count"]),
            }
            for row in rows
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
            handle.write(f"has_work={'true' if ready else 'false'}\n")
            handle.write(f"queued_total={snapshot['queued_total']}\n")
            handle.write(f"queued_unapproved={snapshot['queued_unapproved']}\n")
            handle.write(f"queued_approved_openrouter={snapshot['queued_approved_openrouter']}\n")
            handle.write(f"ready_approved_openrouter={snapshot['ready_approved_openrouter']}\n")
    print(json.dumps({"event": "queue_readiness", "snapshot": snapshot}, sort_keys=True))
    print(
        "Approved OpenRouter work is ready."
        if ready else "No approved OpenRouter work; skipping the worker session."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
