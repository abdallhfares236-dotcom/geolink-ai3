"""Collect bounded, read-only PostgreSQL telemetry through the registered DB gateway.

The collector accepts an opaque connection ID only. It never reads database URLs,
initializes schemas, mutates rows, exposes task identifiers, or treats absent tables
as healthy telemetry.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable

from database_connection_registry import (
    inspect_database_schema,
    list_database_connections,
    query_sql_database,
)

_CONNECTION_ID = re.compile(r"^[a-z][a-z0-9_.-]{1,63}$")
DEFAULT_CONNECTION_ENV = "GEOLINK_AUDIT_DATABASE_CONNECTION_ID"


class TelemetryCollectionError(RuntimeError):
    """Raised when registered read-only telemetry cannot be collected safely."""


def _connection_is_registered(connection_id: str, list_fn: Callable[[], dict[str, Any]]) -> bool:
    result = list_fn()
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise TelemetryCollectionError("registered database connections could not be listed")
    return any(
        isinstance(item, dict)
        and item.get("connection_id") == connection_id
        and item.get("dialect") == "postgresql"
        and item.get("access") == "read_only"
        for item in result.get("connections", [])
    )


def _columns(schema: dict[str, Any], table: str) -> set[str]:
    tables = schema.get("tables")
    if not isinstance(tables, dict):
        return set()
    raw = tables.get(table, [])
    if not isinstance(raw, list):
        return set()
    return {
        item.get("name")
        for item in raw
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }


def _query_count(
    connection_id: str,
    sql: str,
    query_fn: Callable[..., dict[str, Any]],
    alias_names: tuple[str, ...],
) -> dict[str, int]:
    result = query_fn(connection_id, sql, max_rows=1)
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise TelemetryCollectionError("a bounded read-only telemetry query failed")
    rows = result.get("rows")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise TelemetryCollectionError("telemetry query returned an invalid aggregate result")
    values: dict[str, int] = {}
    for name in alias_names:
        value = rows[0].get(name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise TelemetryCollectionError("telemetry aggregate was missing or invalid")
        values[name] = value
    return values


def collect_snapshot(
    connection_id: str,
    *,
    list_fn: Callable[[], dict[str, Any]] = list_database_connections,
    inspect_fn: Callable[[str], dict[str, Any]] = inspect_database_schema,
    query_fn: Callable[..., dict[str, Any]] = query_sql_database,
) -> dict[str, Any]:
    """Return only aggregate counters and explicit missing-telemetry markers."""
    if not isinstance(connection_id, str) or not _CONNECTION_ID.fullmatch(connection_id):
        raise ValueError("a valid opaque connection ID is required")
    if not _connection_is_registered(connection_id, list_fn):
        raise TelemetryCollectionError("connection ID is not a registered read-only PostgreSQL connection")

    schema = inspect_fn(connection_id)
    if not isinstance(schema, dict) or schema.get("ok") is not True:
        raise TelemetryCollectionError("registered PostgreSQL schema inspection failed")

    queue_columns = _columns(schema, "geolink_jobs")
    queue_required = {"status", "lease_until"}
    queue: dict[str, Any] = {"observed": queue_required.issubset(queue_columns)}
    if queue["observed"]:
        queue.update(_query_count(
            connection_id,
            """SELECT
                COUNT(*) FILTER (WHERE status='failed') AS failed_tasks,
                COUNT(*) FILTER (
                    WHERE status='running'
                      AND (lease_until IS NULL
                           OR lease_until <= EXTRACT(EPOCH FROM clock_timestamp()))
                ) AS expired_leases
            FROM geolink_jobs""",
            query_fn,
            ("failed_tasks", "expired_leases"),
        ))
    queue["stale_owner_writes"] = None

    approval_columns = _columns(schema, "geolink_provider_approvals")
    approvals: dict[str, Any] = {"observed": {"status", "expires_at"}.issubset(approval_columns)}
    if approvals["observed"]:
        approvals.update(_query_count(
            connection_id,
            """SELECT COUNT(*) FILTER (
                WHERE status='expired'
                   OR (status='approved'
                       AND expires_at <= EXTRACT(EPOCH FROM clock_timestamp()))
            ) AS expired_approvals
            FROM geolink_provider_approvals""",
            query_fn,
            ("expired_approvals",),
        ))
    approvals["revoked_task_routes"] = None
    approvals["unapproved_claims"] = None

    budget_columns = _columns(schema, "geolink_budget_accounts")
    budgets: dict[str, Any] = {
        "observed": {"limit_minor", "reserved_minor", "spent_minor"}.issubset(budget_columns)
    }
    if budgets["observed"]:
        budgets.update(_query_count(
            connection_id,
            """SELECT COUNT(*) FILTER (
                WHERE spent_minor + reserved_minor >= limit_minor
            ) AS exhausted_budgets
            FROM geolink_budget_accounts""",
            query_fn,
            ("exhausted_budgets",),
        ))
    reservation_columns = _columns(schema, "geolink_budget_reservations")
    if {"state"}.issubset(reservation_columns):
        budgets.update(_query_count(
            connection_id,
            """SELECT COUNT(*) FILTER (WHERE state='settled_overrun') AS over_budget_tasks
            FROM geolink_budget_reservations""",
            query_fn,
            ("over_budget_tasks",),
        ))
    else:
        budgets["over_budget_tasks"] = None
    budgets["unknown_cost_tasks"] = None

    presence_columns = _columns(schema, "geolink_worker_presence")
    workers: dict[str, Any] = {
        "observed": {"status", "lease_expires_at", "instance_id"}.issubset(presence_columns)
    }
    if workers["observed"]:
        workers.update(_query_count(
            connection_id,
            """SELECT COUNT(*) FILTER (
                WHERE status='online'
                  AND lease_expires_at <= EXTRACT(EPOCH FROM clock_timestamp())
            ) AS expired_presence_leases
            FROM geolink_worker_presence""",
            query_fn,
            ("expired_presence_leases",),
        ))
    # Fencing-rejection events are not persisted by the worker runtime yet.
    workers["fencing_rejections"] = None

    # GitHub Actions workflow telemetry still has no authenticated read-only adapter.
    return {
        "schema_version": 1,
        "source": {
            "kind": "registered_postgresql_read_only",
            "connection_id": connection_id,
            "task_identifiers_included": False,
            "credentials_included": False,
        },
        "queue": queue,
        "workers": workers,
        "approvals": approvals,
        "budgets": budgets,
        "workflows": {"observed": False},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--connection-id", default=os.environ.get(DEFAULT_CONNECTION_ENV))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        if not args.connection_id:
            raise TelemetryCollectionError(f"set {DEFAULT_CONNECTION_ENV} to a registered opaque ID")
        snapshot = collect_snapshot(args.connection_id)
        encoded = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            args.output.write_text(encoded, encoding="utf-8")
        else:
            sys.stdout.write(encoded)
        return 0
    except (OSError, ValueError, TelemetryCollectionError) as exc:
        print(json.dumps({"status": "collection_failed", "error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
