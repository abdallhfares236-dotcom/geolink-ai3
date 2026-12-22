"""Cheap read-only probe for queued, provider-approved OpenRouter work."""
from __future__ import annotations

import os
from sqlalchemy import create_engine, text


def has_ready_approved_work(database_url: str) -> bool:
    if not isinstance(database_url, str) or not database_url.strip():
        raise ValueError("GEOLINK_DATABASE_URL is required")
    url = database_url.strip()
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+psycopg://", 1)
    elif url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    if not url.startswith("postgresql+psycopg://"):
        raise ValueError("the approved-work probe requires PostgreSQL")
    engine = create_engine(url, pool_pre_ping=True, future=True)
    try:
        with engine.connect() as connection:
            return bool(connection.execute(text("""
                SELECT EXISTS (
                    SELECT 1
                    FROM geolink_jobs
                    WHERE status = 'queued'
                      AND available_at <= EXTRACT(EPOCH FROM clock_timestamp())
                      AND task_type LIKE 'ai.task.approved.openrouter%'
                )
            """)).scalar_one())
    finally:
        engine.dispose()


def main() -> int:
    ready = has_ready_approved_work(os.getenv("GEOLINK_DATABASE_URL", ""))
    output = os.getenv("GITHUB_OUTPUT", "").strip()
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"has_work={'true' if ready else 'false'}\\n")
    print("Approved OpenRouter work is ready." if ready else "No approved OpenRouter work; skipping the worker session.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
