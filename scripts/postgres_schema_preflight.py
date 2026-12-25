"""Read-only production PostgreSQL schema preflight for GeoLink cloud operations.

This command never applies migrations or prints connection credentials. It reports
which operator-managed schemas are missing before enabling dependent workers.
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Iterable

from sqlalchemy import create_engine, text


COMPONENT_TABLES = {
    "planner": (
        "geolink_jobs",
        "geolink_goals",
        "geolink_plan_revisions",
        "geolink_plan_jobs",
        "geolink_plan_completed",
        "geolink_plan_events",
        "geolink_scheduler_leases",
    ),
    "worker_presence": ("geolink_worker_presence",),
    "executive_supervisor": (
        "geolink_executive_cycles",
        "geolink_workforce_proposals",
        "geolink_workforce_lifecycle_heads",
        "geolink_workforce_lifecycle_events",
    ),
    "provider_approvals": ("geolink_provider_approvals",),
    "portable_skills": ("geolink_portable_skills",),
}

MIGRATION_HINTS = {
    "worker_presence": "migrations/20261222_worker_presence.sql",
    "executive_supervisor": "migrations/20261223_executive_management.sql",
    "provider_approvals": "Review the provider-approval store initialization and migrations before enabling this feature.",
    "portable_skills": "migrations/20261223_portable_skill_catalog.sql",
}


def normalize_postgres_url(value: str) -> str:
    """Normalize supported PostgreSQL URL schemes without exposing the URL."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("GEOLINK_DATABASE_URL is required")
    url = value.strip()
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql+psycopg://"):
        return url
    raise ValueError("GEOLINK_DATABASE_URL must use a PostgreSQL scheme")


def enabled_components(environ: dict[str, str] | None = None) -> tuple[str, ...]:
    env = os.environ if environ is None else environ
    enabled = ["planner"]
    if env.get("GEOLINK_ENABLE_FREE_MODEL_WORKER", "").strip().lower() == "true":
        enabled.append("worker_presence")
    if env.get("GEOLINK_ENABLE_EXECUTIVE_SUPERVISOR", "").strip().lower() == "true":
        enabled.append("executive_supervisor")
    if env.get("GEOLINK_PROVIDER_APPROVAL_BACKEND", "").strip().lower() == "postgresql":
        enabled.append("provider_approvals")
    if env.get("GEOLINK_ENABLE_PORTABLE_SKILL_CONTEXT", "").strip().lower() == "true":
        enabled.append("portable_skills")
    return tuple(enabled)


def evaluate_schema(
    observed_tables: Iterable[str],
    components: Iterable[str],
    *,
    schema: str = "public",
) -> dict[str, Any]:
    """Build a deterministic report from observed table names; no DB writes."""
    observed = set(observed_tables)
    selected = tuple(components)
    unknown = sorted(set(selected) - set(COMPONENT_TABLES))
    if unknown:
        raise ValueError("unknown schema component: " + ", ".join(unknown))
    results = []
    for component in selected:
        required = COMPONENT_TABLES[component]
        missing = [table for table in required if table not in observed]
        results.append({
            "component": component,
            "status": "ready" if not missing else "blocked",
            "required_tables": list(required),
            "missing_tables": missing,
            "migration_hint": MIGRATION_HINTS.get(component) if missing else None,
        })
    return {
        "status": "ready" if all(item["status"] == "ready" for item in results) else "degraded",
        "schema": schema,
        "components": results,
        "read_only": True,
        "migration_execution": "not_performed",
    }


def inspect_database(database_url: str, components: Iterable[str]) -> dict[str, Any]:
    """Inspect current_schema() and table names inside a read-only transaction."""
    engine = create_engine(
        normalize_postgres_url(database_url),
        pool_pre_ping=True,
        pool_timeout=5,
        connect_args={"connect_timeout": 5},
        future=True,
    )
    try:
        with engine.connect() as connection:
            with connection.begin():
                connection.execute(text("SET TRANSACTION READ ONLY"))
                connection.execute(text("SET LOCAL statement_timeout = '5s'"))
                schema = connection.execute(text("SELECT current_schema()")).scalar_one()
                rows = connection.execute(text("""
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = current_schema()
                      AND table_type = 'BASE TABLE'
                """)).scalars().all()
        return evaluate_schema(rows, components, schema=str(schema))
    finally:
        engine.dispose()


def main() -> int:
    database_url = os.getenv("GEOLINK_DATABASE_URL", "")
    if not database_url.strip():
        print(json.dumps({"status": "skipped", "reason": "database_not_configured"}))
        return 2
    try:
        report = inspect_database(database_url, enabled_components())
    except (ValueError, OSError) as exc:
        print(json.dumps({"status": "error", "reason": str(exc)}, ensure_ascii=False))
        return 2
    except Exception as exc:
        print(json.dumps({
            "status": "error",
            "reason": "database_inspection_failed",
            "error_type": type(exc).__name__,
        }, ensure_ascii=False))
        return 2

    print(json.dumps(report, ensure_ascii=False, indent=2))
    summary = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write("## GeoLink PostgreSQL schema preflight\n\n")
            handle.write(f"- Overall: **{report['status']}**\n")
            handle.write(f"- Schema: `{report['schema']}`\n")
            handle.write("- Read-only inspection; no migrations were applied.\n\n")
            for item in report["components"]:
                handle.write(f"### {item['component']}: {item['status']}\n")
                if item["missing_tables"]:
                    handle.write("- Missing: " + ", ".join(item["missing_tables"]) + "\n")
                    if item["migration_hint"]:
                        handle.write("- Action: " + item["migration_hint"] + "\n")
                handle.write("\n")
    return 0 if report["status"] == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
