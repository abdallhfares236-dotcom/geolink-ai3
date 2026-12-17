"""Non-destructive SQLite -> PostgreSQL planning-state migration.

The migrator snapshots all five ContinuousPlanningEngine tables under one
SQLite read transaction, hashes a canonical representation, and imports
transactionally. It never deletes, renames, or mutates the SQLite source.
Import is idempotent for identical rows and fails closed on conflicts.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from postgres_institutional_state import (
    InstitutionalStateConflict,
    PostgreSQLInstitutionalStateStore,
)

_TABLES = {
    "goals": (
        "SELECT goal_id,objective,team_id,active_revision,created_at,updated_at "
        "FROM geolink_goals ORDER BY goal_id",
    ),
    "revisions": (
        "SELECT goal_id,revision,run_id,plan_json,status,created_at "
        "FROM geolink_plan_revisions ORDER BY goal_id,revision",
    ),
    "jobs": (
        "SELECT goal_id,revision,step_id,job_id,created_at "
        "FROM geolink_plan_jobs ORDER BY goal_id,revision,step_id",
    ),
    "completed": (
        "SELECT goal_id,revision,step_id,source_revision "
        "FROM geolink_plan_completed ORDER BY goal_id,revision,step_id",
    ),
    "events": (
        "SELECT event_id,goal_id,revision,event_type,detail_json,created_at "
        "FROM geolink_plan_events ORDER BY event_id",
    ),
}
_MAX_ROWS_PER_TABLE = 100_000
_MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _finite_timestamp(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a numeric Unix timestamp")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError(f"{field} must be a finite non-negative timestamp")
    return result


def _decode_json_object(raw: str, field: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{field} contains invalid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be a JSON object")
    # Reuse the destination store's recursive credential-key and size checks.
    PostgreSQLInstitutionalStateStore._json_object(value, field)
    return value


class SQLitePlanningStateMigrator:
    """Snapshot, verify and transactionally import planning metadata."""

    def __init__(self, sqlite_path: str, target: PostgreSQLInstitutionalStateStore) -> None:
        if not isinstance(sqlite_path, str) or not sqlite_path.strip():
            raise ValueError("sqlite_path is required")
        path = Path(sqlite_path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError("the SQLite planning database does not exist")
        self.sqlite_path = path
        self.target = target

    def snapshot(self) -> dict[str, Any]:
        uri = self.sqlite_path.as_uri() + "?mode=ro"
        source = sqlite3.connect(uri, uri=True, isolation_level=None)
        source.row_factory = sqlite3.Row
        try:
            source.execute("PRAGMA query_only=ON")
            source.execute("BEGIN")
            tables = {
                row["name"] for row in source.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            missing = set(_TABLES)  # replaced below with physical table names
            required = {
                "geolink_goals", "geolink_plan_revisions", "geolink_plan_jobs",
                "geolink_plan_completed", "geolink_plan_events",
            }
            absent = sorted(required - tables)
            if absent:
                raise ValueError("SQLite source is missing required planning tables: " + ", ".join(absent))
            records: dict[str, list[dict[str, Any]]] = {}
            for name, (query,) in _TABLES.items():
                rows = [dict(row) for row in source.execute(query).fetchall()]
                if len(rows) > _MAX_ROWS_PER_TABLE:
                    raise ValueError(f"{name} exceeds the {_MAX_ROWS_PER_TABLE} row limit")
                if name == "goals":
                    for row in rows:
                        if not row["goal_id"] or not row["objective"] or not row["team_id"]:
                            raise ValueError("goal rows contain empty required values")
                        row["created_at"] = _finite_timestamp(row["created_at"], "goal.created_at")
                        row["updated_at"] = _finite_timestamp(row["updated_at"], "goal.updated_at")
                elif name == "revisions":
                    for row in rows:
                        row["plan"] = _decode_json_object(row.pop("plan_json"), "plan_json")
                        row["created_at"] = _finite_timestamp(row["created_at"], "revision.created_at")
                elif name == "jobs":
                    for row in rows:
                        row["created_at"] = _finite_timestamp(row["created_at"], "job.created_at")
                elif name == "events":
                    for row in rows:
                        row["detail"] = _decode_json_object(row.pop("detail_json"), "detail_json")
                        row["created_at"] = _finite_timestamp(row["created_at"], "event.created_at")
                records[name] = rows
            source.commit()
        except Exception:
            source.rollback()
            raise
        finally:
            source.close()
        body = {"format_version": 1, "records": records}
        encoded = _canonical(body)
        if len(encoded) > _MAX_SNAPSHOT_BYTES:
            raise ValueError("planning snapshot exceeds the 64 MiB size limit")
        return {
            **body,
            "sha256": hashlib.sha256(encoded).hexdigest(),
            "byte_length": len(encoded),
            "row_counts": {name: len(rows) for name, rows in records.items()},
        }

    @staticmethod
    def verify(snapshot: dict[str, Any]) -> bool:
        if not isinstance(snapshot, dict) or snapshot.get("format_version") != 1:
            raise ValueError("unsupported planning snapshot format")
        records = snapshot.get("records")
        if not isinstance(records, dict) or set(records) != set(_TABLES):
            raise ValueError("planning snapshot has an invalid table set")
        body = {"format_version": 1, "records": records}
        encoded = _canonical(body)
        if len(encoded) > _MAX_SNAPSHOT_BYTES:
            raise ValueError("planning snapshot exceeds the 64 MiB size limit")
        expected = hashlib.sha256(encoded).hexdigest()
        if snapshot.get("sha256") != expected or snapshot.get("byte_length") != len(encoded):
            raise ValueError("planning snapshot checksum or byte length mismatch")
        for name, rows in records.items():
            if not isinstance(rows, list) or len(rows) > _MAX_ROWS_PER_TABLE:
                raise ValueError(f"invalid {name} row collection")
        return True

    def import_snapshot(self, snapshot: dict[str, Any], *, dry_run: bool = True) -> dict[str, Any]:
        if not isinstance(dry_run, bool):
            raise ValueError("dry_run must be a boolean")
        self.verify(snapshot)
        records = snapshot["records"]
        counts = snapshot["row_counts"]
        if counts != {name: len(rows) for name, rows in records.items()}:
            raise ValueError("snapshot row counts do not match its records")
        if dry_run:
            return {"status": "verified", "dry_run": True, "sha256": snapshot["sha256"], "row_counts": counts}

        engine: Engine = self.target.engine
        imported = {name: 0 for name in _TABLES}
        with engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_control_plan_jobs (
                    goal_id VARCHAR(120) NOT NULL,
                    revision BIGINT NOT NULL,
                    step_id VARCHAR(160) NOT NULL,
                    job_id VARCHAR(200) NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    PRIMARY KEY(goal_id,revision,step_id),
                    FOREIGN KEY(goal_id,revision)
                      REFERENCES geolink_control_plan_revisions(goal_id,revision)
                )
            """))
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_control_plan_completed (
                    goal_id VARCHAR(120) NOT NULL,
                    revision BIGINT NOT NULL,
                    step_id VARCHAR(160) NOT NULL,
                    source_revision BIGINT NOT NULL,
                    PRIMARY KEY(goal_id,revision,step_id),
                    FOREIGN KEY(goal_id,revision)
                      REFERENCES geolink_control_plan_revisions(goal_id,revision)
                )
            """))
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_sqlite_migration_events (
                    source_event_id BIGINT PRIMARY KEY,
                    target_event_id VARCHAR(120) NOT NULL UNIQUE
                )
            """))

            for row in records["goals"]:
                existing = conn.execute(text("""
                    SELECT objective,team_id,active_revision,created_at,updated_at
                    FROM geolink_control_goals WHERE goal_id=:id
                """), {"id": row["goal_id"]}).mappings().first()
                if existing is None:
                    conn.execute(text("""
                        INSERT INTO geolink_control_goals
                          (goal_id,objective,team_id,active_revision,created_at,updated_at)
                        VALUES (:id,:objective,:team,:revision,to_timestamp(:created),to_timestamp(:updated))
                    """), {"id": row["goal_id"], "objective": row["objective"],
                           "team": row["team_id"], "revision": row["active_revision"],
                           "created": row["created_at"], "updated": row["updated_at"]})
                    imported["goals"] += 1
                elif (existing["objective"], existing["team_id"], existing["active_revision"]) != (
                    row["objective"], row["team_id"], row["active_revision"]
                ):
                    raise InstitutionalStateConflict("existing goal conflicts with SQLite snapshot")

            for row in records["revisions"]:
                raw_plan = _canonical(row["plan"]).decode("utf-8")
                existing = conn.execute(text("""
                    SELECT run_id,plan_json,status FROM geolink_control_plan_revisions
                    WHERE goal_id=:goal AND revision=:revision
                """), {"goal": row["goal_id"], "revision": row["revision"]}).mappings().first()
                if existing is None:
                    conn.execute(text("""
                        INSERT INTO geolink_control_plan_revisions
                          (goal_id,revision,run_id,plan_json,status,created_at)
                        VALUES (:goal,:revision,:run,CAST(:plan AS JSONB),:status,to_timestamp(:created))
                    """), {"goal": row["goal_id"], "revision": row["revision"],
                           "run": row["run_id"], "plan": raw_plan, "status": row["status"],
                           "created": row["created_at"]})
                    imported["revisions"] += 1
                elif (existing["run_id"], existing["plan_json"], existing["status"]) != (
                    row["run_id"], row["plan"], row["status"]
                ):
                    raise InstitutionalStateConflict("existing plan revision conflicts with SQLite snapshot")

            for row in records["jobs"]:
                result = conn.execute(text("""
                    INSERT INTO geolink_control_plan_jobs
                      (goal_id,revision,step_id,job_id,created_at)
                    VALUES (:goal,:revision,:step,:job,to_timestamp(:created))
                    ON CONFLICT(goal_id,revision,step_id) DO NOTHING
                    RETURNING step_id
                """), {"goal": row["goal_id"], "revision": row["revision"],
                       "step": row["step_id"], "job": row["job_id"], "created": row["created_at"]}).first()
                if result is not None:
                    imported["jobs"] += 1
                else:
                    existing = conn.execute(text("""
                        SELECT job_id FROM geolink_control_plan_jobs
                        WHERE goal_id=:goal AND revision=:revision AND step_id=:step
                    """), {"goal": row["goal_id"], "revision": row["revision"], "step": row["step_id"]}).scalar_one()
                    if existing != row["job_id"]:
                        raise InstitutionalStateConflict("existing plan-job mapping conflicts with SQLite snapshot")

            for row in records["completed"]:
                result = conn.execute(text("""
                    INSERT INTO geolink_control_plan_completed
                      (goal_id,revision,step_id,source_revision)
                    VALUES (:goal,:revision,:step,:source)
                    ON CONFLICT(goal_id,revision,step_id) DO NOTHING
                    RETURNING step_id
                """), {"goal": row["goal_id"], "revision": row["revision"],
                       "step": row["step_id"], "source": row["source_revision"]}).first()
                if result is not None:
                    imported["completed"] += 1
                else:
                    existing = conn.execute(text("""
                        SELECT source_revision FROM geolink_control_plan_completed
                        WHERE goal_id=:goal AND revision=:revision AND step_id=:step
                    """), {"goal": row["goal_id"], "revision": row["revision"], "step": row["step_id"]}).scalar_one()
                    if existing != row["source_revision"]:
                        raise InstitutionalStateConflict("existing completed-step record conflicts with SQLite snapshot")

            for row in records["events"]:
                target_id = f"sqlite-event-{row['event_id']}"
                mapping = conn.execute(text("""
                    SELECT target_event_id FROM geolink_sqlite_migration_events
                    WHERE source_event_id=:source
                """), {"source": row["event_id"]}).scalar_one_or_none()
                if mapping is not None and mapping != target_id:
                    raise InstitutionalStateConflict("SQLite event ID mapping conflicts")
                conn.execute(text("""
                    INSERT INTO geolink_sqlite_migration_events(source_event_id,target_event_id)
                    VALUES (:source,:target) ON CONFLICT(source_event_id) DO NOTHING
                """), {"source": row["event_id"], "target": target_id})
                detail = _canonical(row["detail"]).decode("utf-8")
                inserted = conn.execute(text("""
                    INSERT INTO geolink_control_plan_events
                      (event_id,goal_id,revision,event_type,detail_json,created_at)
                    VALUES (:id,:goal,:revision,:type,CAST(:detail AS JSONB),to_timestamp(:created))
                    ON CONFLICT(event_id) DO NOTHING
                    RETURNING event_id
                """), {"id": target_id, "goal": row["goal_id"], "revision": row["revision"],
                       "type": row["event_type"], "detail": detail, "created": row["created_at"]}).first()
                if inserted is not None:
                    imported["events"] += 1
                else:
                    existing = conn.execute(text("""
                        SELECT goal_id,revision,event_type,detail_json FROM geolink_control_plan_events
                        WHERE event_id=:id
                    """), {"id": target_id}).mappings().one()
                    if (existing["goal_id"], existing["revision"], existing["event_type"], existing["detail_json"]) != (
                        row["goal_id"], row["revision"], row["event_type"], row["detail"]
                    ):
                        raise InstitutionalStateConflict("existing planning event conflicts with SQLite snapshot")

        return {
            "status": "imported", "dry_run": False, "sha256": snapshot["sha256"],
            "row_counts": counts, "inserted": imported,
            "source_preserved": True,
        }
