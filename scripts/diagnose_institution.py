"""Collect bounded read-only cloud telemetry and deterministic institutional diagnostics."""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from sqlalchemy import create_engine, text

from agent_capability_framework import diagnose_runtime


class _RejectRedirects(HTTPRedirectHandler):
    """Never forward the GitHub read-only bearer token to a redirected host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _collect_postgres_queue_snapshot(engine: Any) -> dict[str, Any]:
    """Read only aggregate queue counts; never instantiate a mutating queue backend."""
    try:
        with engine.connect() as connection:
            with connection.begin():
                connection.execute(text("SET TRANSACTION READ ONLY"))
                connection.execute(text("SET LOCAL statement_timeout = '5s'"))
                row = connection.execute(text("""
                    SELECT
                        COUNT(*) FILTER (WHERE status='failed') AS failed_queue_tasks,
                        COUNT(*) FILTER (WHERE status='queued') AS queued_tasks,
                        COUNT(*) FILTER (WHERE status='running') AS running_tasks,
                        COUNT(*) FILTER (
                            WHERE status='running'
                              AND (lease_until IS NULL
                                   OR lease_until <= EXTRACT(EPOCH FROM clock_timestamp()))
                        ) AS expired_leases,
                        COUNT(*) AS queue_jobs_observed
                    FROM geolink_jobs
                """)).mappings().one()
                snapshot = {key: int(row[key]) for key in (
                    "failed_queue_tasks", "queued_tasks", "running_tasks",
                    "expired_leases", "queue_jobs_observed",
                )}
                eligibility = connection.execute(text("""
                    SELECT
                        COUNT(*) FILTER (
                            WHERE status='queued'
                              AND task_type LIKE 'ai.task.approved.openrouter%'
                        ) AS queued_approved_openrouter_tasks,
                        COUNT(*) FILTER (
                            WHERE status='queued'
                              AND task_type LIKE 'ai.task.approved.openrouter%'
                              AND available_at <= EXTRACT(EPOCH FROM clock_timestamp())
                        ) AS ready_approved_openrouter_tasks,
                        COUNT(*) FILTER (
                            WHERE status='queued'
                              AND task_type LIKE 'ai.task.approved.%'
                              AND task_type NOT LIKE 'ai.task.approved.openrouter%'
                        ) AS queued_approved_other_tasks,
                        COUNT(*) FILTER (
                            WHERE status='queued'
                              AND task_type NOT LIKE 'ai.task.approved.%'
                        ) AS queued_unapproved_tasks
                    FROM geolink_jobs
                """)).mappings().one()
                snapshot.update({key: int(eligibility[key]) for key in (
                    "queued_approved_openrouter_tasks", "ready_approved_openrouter_tasks",
                    "queued_approved_other_tasks", "queued_unapproved_tasks",
                )})
                # Classify failures with fixed labels inside PostgreSQL. Raw last_error
                # strings are never selected or emitted because they may contain details.
                failure_rows = connection.execute(text("""
                    SELECT
                        CASE
                            WHEN last_error ILIKE '%model.provider_policy_denied%'
                                THEN 'provider_policy_denied'
                            WHEN last_error ILIKE '%route_mismatch%'
                                 OR last_error ILIKE '%task route%'
                                THEN 'route_mismatch'
                            WHEN last_error ILIKE '%approval%'
                                THEN 'approval_required'
                            WHEN last_error ILIKE '%timeout%'
                                THEN 'timeout'
                            WHEN last_error ILIKE '%lease%'
                                THEN 'lease_error'
                            WHEN last_error ILIKE '%provider%'
                                 OR last_error ILIKE '%connection%'
                                THEN 'provider_error'
                            ELSE 'other'
                        END AS category,
                        COUNT(*) AS task_count
                    FROM geolink_jobs
                    WHERE status='failed'
                    GROUP BY 1
                    ORDER BY 1
                """)).mappings().all()
                snapshot["failed_queue_error_categories"] = {
                    str(item["category"]): int(item["task_count"])
                    for item in failure_rows
                }
                # Fixed error codes and bounded task references make recovery actionable
                # without exposing raw provider errors, request payloads or credentials.
                error_code_rows = connection.execute(text("""
                    SELECT
                        CASE
                            WHEN last_error ILIKE '%model.free_provider_not_authorized%'
                                THEN 'model.free_provider_not_authorized'
                            WHEN last_error ILIKE '%model.provider_policy_denied%'
                                THEN 'model.provider_policy_denied'
                            WHEN last_error ILIKE '%model.provider_http_429%'
                                THEN 'model.provider_http_429'
                            WHEN last_error ILIKE '%model.provider_http_5xx%'
                                THEN 'model.provider_http_5xx'
                            WHEN last_error ILIKE '%model.provider_http_4xx%'
                                THEN 'model.provider_http_4xx'
                            WHEN last_error ILIKE '%model.provider_failed%'
                                THEN 'model.provider_failed'
                            WHEN last_error ILIKE '%approval%'
                                THEN 'approval_required'
                            WHEN last_error ILIKE '%route_mismatch%'
                                 OR last_error ILIKE '%task route%'
                                THEN 'route_mismatch'
                            WHEN last_error ILIKE '%timeout%'
                                THEN 'timeout'
                            WHEN last_error ILIKE '%lease%'
                                THEN 'lease_error'
                            WHEN last_error ILIKE '%provider%'
                                 OR last_error ILIKE '%connection%'
                                THEN 'provider_error'
                            ELSE 'unclassified'
                        END AS error_code,
                        COUNT(*) AS task_count
                    FROM geolink_jobs
                    WHERE status='failed'
                    GROUP BY 1
                    ORDER BY 1
                """)).mappings().all()
                snapshot["failed_queue_error_codes"] = {
                    str(item["error_code"]): int(item["task_count"])
                    for item in error_code_rows
                }
                failed_samples = connection.execute(text("""
                    WITH classified AS (
                        SELECT
                            id::text AS job_id,
                            task_type,
                            payload_json::jsonb #>> '{task_request,task_id}' AS task_id,
                            payload_json::jsonb #>> '{task_request,model_name}' AS model_name,
                            attempts,
                            max_attempts,
                            updated_at,
                            CASE
                                WHEN last_error ILIKE '%model.free_provider_not_authorized%'
                                    THEN 'model.free_provider_not_authorized'
                                WHEN last_error ILIKE '%model.provider_policy_denied%'
                                    THEN 'model.provider_policy_denied'
                                WHEN last_error ILIKE '%model.provider_http_429%'
                                    THEN 'model.provider_http_429'
                                WHEN last_error ILIKE '%model.provider_http_5xx%'
                                    THEN 'model.provider_http_5xx'
                                WHEN last_error ILIKE '%model.provider_http_4xx%'
                                    THEN 'model.provider_http_4xx'
                                WHEN last_error ILIKE '%model.provider_failed%'
                                    THEN 'model.provider_failed'
                                WHEN last_error ILIKE '%approval%'
                                    THEN 'approval_required'
                                WHEN last_error ILIKE '%route_mismatch%'
                                     OR last_error ILIKE '%task route%'
                                    THEN 'route_mismatch'
                                WHEN last_error ILIKE '%timeout%'
                                    THEN 'timeout'
                                WHEN last_error ILIKE '%lease%'
                                    THEN 'lease_error'
                                WHEN last_error ILIKE '%provider%'
                                     OR last_error ILIKE '%connection%'
                                    THEN 'provider_error'
                                ELSE 'unclassified'
                            END AS error_code
                        FROM geolink_jobs
                        WHERE status='failed'
                        ORDER BY updated_at DESC, id ASC
                        LIMIT 20
                    )
                    SELECT
                        job_id, task_id, task_type, model_name, attempts,
                        max_attempts, updated_at, error_code,
                        CASE
                            WHEN error_code='model.free_provider_not_authorized'
                                THEN 'no_provider_call_exact_free_approval_required'
                            WHEN error_code='model.provider_policy_denied'
                                THEN 'no_provider_call_policy_fix_and_exact_approval_required'
                            WHEN error_code IN (
                                'model.provider_http_429','model.provider_http_5xx',
                                'model.provider_http_4xx','model.provider_failed',
                                'provider_error','timeout'
                            )
                                THEN 'ambiguous_external_outcome_manual_review_no_auto_retry'
                            WHEN error_code='approval_required'
                                THEN 'exact_task_approval_required_no_auto_retry'
                            WHEN error_code='route_mismatch'
                                THEN 'correct_route_then_operator_review'
                            WHEN error_code='lease_error'
                                THEN 'verify_fencing_and_outcome_before_requeue'
                            ELSE 'manual_review_no_auto_retry'
                        END AS recovery_class,
                        FALSE AS automatic_retry_allowed
                    FROM classified
                    ORDER BY updated_at DESC, job_id ASC
                """)).mappings().all()
                snapshot["failed_queue_task_samples"] = [
                    {
                        "job_id": str(item["job_id"]),
                        "task_id": item["task_id"],
                        "task_type": str(item["task_type"]),
                        "model_name": item["model_name"],
                        "attempts": int(item["attempts"]),
                        "max_attempts": int(item["max_attempts"]),
                        "updated_at": float(item["updated_at"]),
                        "error_code": str(item["error_code"]),
                        "recovery_class": str(item["recovery_class"]),
                        "automatic_retry_allowed": False,
                    }
                    for item in failed_samples
                ]
                presence_exists = connection.execute(text("""
                    SELECT EXISTS (
                        SELECT 1 FROM information_schema.tables
                        WHERE table_schema=current_schema()
                          AND table_name='geolink_worker_presence'
                    )
                """)).scalar_one()
                if presence_exists:
                    presence = connection.execute(text("""
                        SELECT
                            COUNT(*) AS worker_instances_observed,
                            COUNT(*) FILTER (
                                WHERE status='online'
                                  AND lease_expires_at > EXTRACT(EPOCH FROM clock_timestamp())
                            ) AS workers_online,
                            COUNT(*) FILTER (
                                WHERE status='online'
                                  AND lease_expires_at <= EXTRACT(EPOCH FROM clock_timestamp())
                            ) AS expired_worker_leases,
                            COUNT(*) FILTER (WHERE status='offline') AS workers_offline
                        FROM geolink_worker_presence
                    """)).mappings().one()
                    snapshot.update({key: int(presence[key]) for key in (
                        "worker_instances_observed", "workers_online",
                        "expired_worker_leases", "workers_offline",
                    )})
                    snapshot["worker_presence_observed"] = True
                else:
                    snapshot["worker_presence_observed"] = False
                    snapshot["workers_telemetry_error"] = "schema_unavailable"
        return snapshot
    except Exception as exc:
        return {"queue_telemetry_error": type(exc).__name__}


def collect_snapshot(
    *, repository: str, token: str, queue: Any, now: float | None = None
) -> dict[str, Any]:
    snapshot: dict[str, Any] = {}
    api_base = os.getenv("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    if repository and token:
        parsed_api = urlsplit(api_base)
        try:
            api_port = parsed_api.port
        except ValueError:
            api_port = -1
        safe_api = (
            parsed_api.scheme == "https"
            and parsed_api.hostname == "api.github.com"
            and api_port in (None, 443)
            and not parsed_api.username and not parsed_api.password
            and not parsed_api.query and not parsed_api.fragment
        )
        safe_repository = bool(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository))
        if not safe_api:
            snapshot["workflow_telemetry_error"] = "invalid_api_url"
        elif not safe_repository:
            snapshot["workflow_telemetry_error"] = "invalid_repository"
        else:
            request = Request(
                f"{api_base}/repos/{repository}/actions/runs?per_page=30",
                headers={
                    "Accept": "application/vnd.github+json",
                    "Authorization": f"Bearer {token}",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
            try:
                opener = build_opener(_RejectRedirects())
                with opener.open(request, timeout=12) as response:
                    raw = response.read(1_000_001)
                if len(raw) > 1_000_000:
                    raise ValueError("workflow response exceeded size limit")
                payload = json.loads(raw.decode("utf-8"))
                runs = payload.get("workflow_runs", []) if isinstance(payload, dict) else []
                snapshot["failed_workflows"] = sum(
                    1 for run in runs if isinstance(run, dict)
                    and run.get("status") == "completed" and run.get("conclusion") == "failure"
                )
                snapshot["workflow_runs_observed"] = len(runs)
            except Exception as exc:
                snapshot["workflow_telemetry_error"] = type(exc).__name__

    if callable(getattr(queue, "list_jobs", None)):
        # Compatibility path for deterministic unit tests and in-memory diagnostics.
        jobs = queue.list_jobs(limit=500)
        current = time.time() if now is None else float(now)
        snapshot["failed_queue_tasks"] = sum(1 for job in jobs if job.get("status") == "failed")
        snapshot["queued_tasks"] = sum(1 for job in jobs if job.get("status") == "queued")
        snapshot["running_tasks"] = sum(1 for job in jobs if job.get("status") == "running")
        snapshot["expired_leases"] = sum(
            1 for job in jobs if job.get("status") == "running"
            and (job.get("lease_until") is None or (
                isinstance(job.get("lease_until"), (int, float)) and job["lease_until"] <= current
            ))
        )
        snapshot["queue_jobs_observed"] = len(jobs)
        # Compatibility queues do not expose a durable worker-presence source.
        snapshot["worker_presence_observed"] = False
    else:
        snapshot.update(_collect_postgres_queue_snapshot(queue))
    return snapshot


def main() -> int:
    database_url = os.getenv("GEOLINK_DATABASE_URL", "").strip()
    if not database_url:
        print(json.dumps({"status": "skipped", "reason": "database_not_configured"}))
        return 0
    if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
        print(json.dumps({"status": "error", "reason": "postgresql_required"}))
        return 1
    normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1).replace(
        "postgresql://", "postgresql+psycopg://", 1
    )
    engine = create_engine(
        normalized, pool_pre_ping=True, pool_timeout=5,
        connect_args={"connect_timeout": 5}, future=True,
    )
    try:
        snapshot = collect_snapshot(
            repository=os.getenv("GITHUB_REPOSITORY", "").strip(),
            token=os.getenv("ACTIONS_READ_TOKEN", "").strip(),
            queue=engine,
        )
        findings = diagnose_runtime(snapshot)
        report = {
            "status": "observed" if "queue_jobs_observed" in snapshot else "partial",
            "snapshot": snapshot,
            "findings": findings,
            "generated_at": int(time.time()),
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write("## GeoLink read-only institutional diagnostics\n\n")
                for finding in findings:
                    handle.write(f"- **{finding['severity']} / {finding['code']}** — {finding['cause']}\n")
                    handle.write(f"  - Action: {finding['action']}\n")
                handle.write("\n")
        return 1 if "queue_telemetry_error" in snapshot else 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
