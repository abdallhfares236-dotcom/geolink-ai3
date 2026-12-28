"""Explicit operator/CI bootstrap for the PostgreSQL task queue schema.

Ordinary runtime constructors are read-only. This command is the only supported
entrypoint for applying the queue's idempotent bootstrap DDL; callers must pass an
explicit confirmation flag. Production use still requires a separately authorized
maintenance window and schema-owner credentials.
"""
from __future__ import annotations

import argparse
import os

from postgres_task_queue import PostgreSQLTaskQueue


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--confirm-schema-migration",
        action="store_true",
        help="explicitly authorize the idempotent PostgreSQL queue schema bootstrap",
    )
    args = parser.parse_args(argv)
    if not args.confirm_schema_migration:
        parser.error("--confirm-schema-migration is required; runtime startup never applies DDL")

    database_url = os.getenv("GEOLINK_DATABASE_URL", "").strip()
    if not database_url:
        parser.error("GEOLINK_DATABASE_URL is required")
    queue = PostgreSQLTaskQueue(database_url, initialize=True)
    try:
        print("PostgreSQL task queue schema bootstrap completed.")
    finally:
        queue.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
