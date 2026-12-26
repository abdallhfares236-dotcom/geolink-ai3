"""Transactional PostgreSQL connection adapter for continuous planning metadata.

The adapter intentionally exposes the small DB-API surface used by
ContinuousPlanningEngine. Every planning write validates and row-locks the current
planner lease in the same PostgreSQL transaction before executing the write.
"""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from postgres_planner_lease import PlannerLeaseLost


class _Result:
    def __init__(self, result: Any) -> None:
        self._result = result
        self.rowcount = result.rowcount

    def fetchone(self):
        row = self._result.mappings().first()
        return row

    def fetchall(self):
        return list(self._result.mappings().all())


class PostgreSQLPlanningConnection:
    """Minimal connection facade with SQLite-compatible query call conventions."""

    def __init__(self, engine: Engine, *, lease_name: str, owner_id: str,
                 fencing_token: int) -> None:
        self._connection = engine.connect()
        self._transaction = self._connection.begin()
        self._lease_name = lease_name
        self._owner_id = owner_id
        self._fencing_token = fencing_token
        self._closed = False

    @staticmethod
    def _translate(sql: str, parameters: Any) -> tuple[str, dict[str, Any]]:
        statement = sql.strip()
        if statement.upper() == "BEGIN IMMEDIATE":
            return "", {}
        ignore = bool(re.match(r"INSERT\s+OR\s+IGNORE\s+INTO", statement, re.IGNORECASE))
        if ignore:
            statement = re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO",
                               statement, count=1, flags=re.IGNORECASE)
        values = tuple(parameters or ()) if not isinstance(parameters, dict) else None
        if values is not None:
            index = 0
            def replace(_match):
                nonlocal index
                key = f"p{index}"
                index += 1
                return f":{key}"
            statement = re.sub(r"\?", replace, statement)
            bindings = {f"p{i}": value for i, value in enumerate(values)}
        else:
            bindings = dict(parameters or {})
        if ignore:
            statement = statement.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
        return statement, bindings

    def execute(self, sql: str, parameters: Any = ()) -> _Result:
        if self._closed:
            raise RuntimeError("planning connection is closed")
        statement, bindings = self._translate(sql, parameters)
        if not statement:
            return _Result(self._connection.execute(text("SELECT 1 WHERE FALSE")))
        first = statement.lstrip().split(None, 1)[0].upper()
        if first in {"INSERT", "UPDATE", "DELETE"}:
            current = self._connection.execute(text("""
                SELECT 1 FROM geolink_scheduler_leases
                WHERE scheduler_name=:name AND owner_id=:owner
                  AND fencing_generation=:token
                  AND lease_expires_at > clock_timestamp()
                FOR SHARE
            """), {"name": self._lease_name, "owner": self._owner_id,
                   "token": self._fencing_token}).first()
            if current is None:
                raise PlannerLeaseLost("planner fencing token is stale or lease has expired")
        return _Result(self._connection.execute(text(statement), bindings))

    def commit(self) -> None:
        if self._transaction.is_active:
            self._transaction.commit()
        self._transaction = self._connection.begin()

    def rollback(self) -> None:
        if self._transaction.is_active:
            self._transaction.rollback()
        self._transaction = self._connection.begin()

    def close(self) -> None:
        if self._closed:
            return
        if self._transaction.is_active:
            self._transaction.rollback()
        self._connection.close()
        self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        self.close()
        return False


def initialize_postgres_planning_schema(engine: Engine) -> None:
    """Create the normalized planning metadata schema without touching production."""
    statements = (
        """
        CREATE TABLE IF NOT EXISTS geolink_schema_versions (
            component VARCHAR(100) PRIMARY KEY,
            version INTEGER NOT NULL,
            applied_at DOUBLE PRECISION NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS geolink_goals (
            goal_id VARCHAR(64) PRIMARY KEY,
            objective TEXT NOT NULL,
            team_id VARCHAR(64) NOT NULL,
            active_revision INTEGER NOT NULL,
            created_at DOUBLE PRECISION NOT NULL,
            updated_at DOUBLE PRECISION NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS geolink_plan_revisions (
            goal_id VARCHAR(64) NOT NULL REFERENCES geolink_goals(goal_id) ON DELETE CASCADE,
            revision INTEGER NOT NULL,
            run_id VARCHAR(120) NOT NULL UNIQUE,
            plan_json TEXT NOT NULL,
            status VARCHAR(16) NOT NULL,
            created_at DOUBLE PRECISION NOT NULL,
            PRIMARY KEY(goal_id, revision)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS geolink_plan_jobs (
            goal_id VARCHAR(64) NOT NULL,
            revision INTEGER NOT NULL,
            step_id VARCHAR(64) NOT NULL,
            job_id VARCHAR(32) NOT NULL,
            created_at DOUBLE PRECISION NOT NULL,
            PRIMARY KEY(goal_id, revision, step_id),
            FOREIGN KEY(goal_id, revision)
                REFERENCES geolink_plan_revisions(goal_id, revision) ON DELETE CASCADE
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS geolink_plan_completed (
            goal_id VARCHAR(64) NOT NULL,
            revision INTEGER NOT NULL,
            step_id VARCHAR(64) NOT NULL,
            source_revision INTEGER NOT NULL,
            PRIMARY KEY(goal_id, revision, step_id),
            FOREIGN KEY(goal_id, revision)
                REFERENCES geolink_plan_revisions(goal_id, revision) ON DELETE CASCADE
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS geolink_plan_events (
            event_id BIGSERIAL PRIMARY KEY,
            goal_id VARCHAR(64) NOT NULL,
            revision INTEGER NOT NULL,
            event_type VARCHAR(80) NOT NULL,
            detail_json TEXT NOT NULL,
            created_at DOUBLE PRECISION NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS geolink_plan_outbox (
            event_id VARCHAR(80) PRIMARY KEY,
            goal_id VARCHAR(64) NOT NULL,
            revision INTEGER NOT NULL,
            event_type VARCHAR(80) NOT NULL,
            payload_json TEXT NOT NULL,
            created_at DOUBLE PRECISION NOT NULL,
            delivered_at DOUBLE PRECISION
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_geolink_plan_outbox_pending ON geolink_plan_outbox(delivered_at, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_geolink_plan_events_goal ON geolink_plan_events(goal_id, event_id DESC)",
        "CREATE INDEX IF NOT EXISTS idx_geolink_goals_updated ON geolink_goals(updated_at)",
    )
    with engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement))
        connection.execute(text("""
            INSERT INTO geolink_schema_versions(component, version, applied_at)
            VALUES ('continuous_planning', 1, EXTRACT(EPOCH FROM clock_timestamp()))
            ON CONFLICT (component) DO NOTHING
        """))
        version = connection.execute(text("""
            SELECT version FROM geolink_schema_versions
            WHERE component='continuous_planning'
        """)).scalar_one()
        if int(version) != 1:
            raise RuntimeError("unsupported continuous-planning PostgreSQL schema version")
