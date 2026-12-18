"""Shared PostgreSQL persistence primitives for GeoLink's institutional control plane.

This first slice provides durable goal/revision state, append-only planning events,
fenced scheduler leases, and a transactional outbox. It is deliberately independent
of the SQLite ContinuousPlanningEngine until the adapter migration is separately
reviewed and integration-tested. Database URLs must come from trusted deployment
configuration, never task payloads.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any, Mapping

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from continuous_planning import PlanningError

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")
_SECRET_KEY = re.compile(
    r"(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret|authorization|private[_-]?key)",
    re.IGNORECASE,
)
_MAX_JSON_BYTES = 1024 * 1024


class InstitutionalStateConflict(PlanningError):
    """Raised when a state transition conflicts with durable institutional state."""


class PostgreSQLInstitutionalStateStore:
    """Multi-process PostgreSQL store with CAS revisions and fenced scheduler leases."""

    def __init__(self, database_url: str, *, engine: Engine | None = None) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a PostgreSQL database URL is required")
        if not database_url.startswith(
            ("postgresql://", "postgresql+psycopg://", "postgres://")
        ):
            raise ValueError("PostgreSQLInstitutionalStateStore requires a PostgreSQL URL")
        normalized = (
            database_url.replace("postgres://", "postgresql+psycopg://", 1)
            .replace("postgresql://", "postgresql+psycopg://", 1)
        )
        self.engine = engine or create_engine(normalized, pool_pre_ping=True, future=True)
        self._initialize()

    def _initialize(self) -> None:
        statements = [
            """CREATE TABLE IF NOT EXISTS geolink_control_goals (
                goal_id VARCHAR(120) PRIMARY KEY,
                objective TEXT NOT NULL,
                team_id VARCHAR(120) NOT NULL,
                active_revision BIGINT NOT NULL,
                version BIGINT NOT NULL DEFAULT 1,
                created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
            )""",
            """CREATE TABLE IF NOT EXISTS geolink_control_plan_revisions (
                goal_id VARCHAR(120) NOT NULL REFERENCES geolink_control_goals(goal_id),
                revision BIGINT NOT NULL,
                run_id VARCHAR(160) NOT NULL UNIQUE,
                plan_json JSONB NOT NULL,
                status VARCHAR(24) NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                PRIMARY KEY(goal_id, revision),
                CHECK (revision > 0),
                CHECK (status IN ('pending','queued','running','blocked','completed'))
            )""",
            """CREATE TABLE IF NOT EXISTS geolink_control_plan_jobs (
                goal_id VARCHAR(120) NOT NULL,
                revision BIGINT NOT NULL,
                step_id VARCHAR(64) NOT NULL,
                job_id VARCHAR(120) NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                PRIMARY KEY(goal_id, revision, step_id),
                FOREIGN KEY(goal_id, revision)
                    REFERENCES geolink_control_plan_revisions(goal_id, revision)
                    ON DELETE CASCADE
            )""",
            """CREATE INDEX IF NOT EXISTS idx_geolink_control_plan_jobs_job
                ON geolink_control_plan_jobs(job_id)""",
            """CREATE TABLE IF NOT EXISTS geolink_control_plan_completed (
                goal_id VARCHAR(120) NOT NULL,
                revision BIGINT NOT NULL,
                step_id VARCHAR(64) NOT NULL,
                source_revision BIGINT NOT NULL,
                PRIMARY KEY(goal_id, revision, step_id),
                FOREIGN KEY(goal_id, revision)
                    REFERENCES geolink_control_plan_revisions(goal_id, revision)
                    ON DELETE CASCADE,
                CHECK (source_revision < revision)
            )""",
            """CREATE TABLE IF NOT EXISTS geolink_control_plan_events (
                event_id VARCHAR(120) PRIMARY KEY,
                goal_id VARCHAR(120) NOT NULL REFERENCES geolink_control_goals(goal_id),
                revision BIGINT NOT NULL,
                event_type VARCHAR(80) NOT NULL,
                detail_json JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
            )""",
            """CREATE INDEX IF NOT EXISTS idx_geolink_control_events_goal
                ON geolink_control_plan_events(goal_id, revision, created_at)""",
            """CREATE TABLE IF NOT EXISTS geolink_scheduler_leases (
                scheduler_name VARCHAR(120) PRIMARY KEY,
                owner_id VARCHAR(120) NOT NULL,
                fencing_generation BIGINT NOT NULL,
                lease_expires_at TIMESTAMPTZ NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                CHECK (fencing_generation > 0)
            )""",
            """CREATE TABLE IF NOT EXISTS geolink_control_outbox (
                event_id VARCHAR(120) PRIMARY KEY,
                aggregate_id VARCHAR(120) NOT NULL,
                event_type VARCHAR(80) NOT NULL,
                payload_json JSONB NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                available_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                locked_by VARCHAR(120),
                lock_generation BIGINT,
                lock_expires_at TIMESTAMPTZ,
                delivered_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                CHECK (attempts >= 0)
            )""",
            """CREATE INDEX IF NOT EXISTS idx_geolink_control_outbox_ready
                ON geolink_control_outbox(delivered_at, available_at, created_at)""",
        ]
        with self.engine.begin() as conn:
            for statement in statements:
                conn.execute(text(statement))

    @staticmethod
    def _identifier(value: Any, name: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError(f"{name} must be a valid identifier")
        return value

    @staticmethod
    def _json_object(value: Any, name: str) -> tuple[dict[str, Any], str]:
        if not isinstance(value, dict):
            raise ValueError(f"{name} must be a JSON object")
        def inspect(item: Any) -> None:
            if isinstance(item, dict):
                for key, nested in item.items():
                    if isinstance(key, str) and _SECRET_KEY.search(key):
                        raise ValueError(f"{name} must not contain credential-like fields")
                    inspect(nested)
            elif isinstance(item, (list, tuple)):
                for nested in item:
                    inspect(nested)
        inspect(value)
        try:
            raw = json.dumps(
                value, ensure_ascii=False, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} must contain JSON-compatible values") from exc
        if len(raw.encode("utf-8")) > _MAX_JSON_BYTES:
            raise ValueError(f"{name} exceeds the 1 MiB size limit")
        return value, raw

    @staticmethod
    def _lease_seconds(value: Any) -> float:
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value)) or not 1 <= float(value) <= 300):
            raise ValueError("lease_seconds must be a finite number between 1 and 300")
        return float(value)

    @staticmethod
    def _event(
        conn: Any, *, event_id: str, goal_id: str, revision: int,
        event_type: str, detail_json: str,
    ) -> None:
        inserted = conn.execute(text("""
            INSERT INTO geolink_control_plan_events
                (event_id,goal_id,revision,event_type,detail_json)
            VALUES (:event_id,:goal_id,:revision,:event_type,CAST(:detail AS JSONB))
            ON CONFLICT(event_id) DO NOTHING
            RETURNING event_id
        """), {
            "event_id": event_id, "goal_id": goal_id, "revision": revision,
            "event_type": event_type, "detail": detail_json,
        }).first()
        if inserted is not None:
            return
        # Resolve concurrent idempotent replay after the unique-key conflict.
        existing = conn.execute(text("""
            SELECT goal_id,revision,event_type,detail_json
            FROM geolink_control_plan_events WHERE event_id=:event_id
        """), {"event_id": event_id}).mappings().one()
        if (
            existing["goal_id"] != goal_id
            or existing["revision"] != revision
            or existing["event_type"] != event_type
            or existing["detail_json"] != json.loads(detail_json)
        ):
            raise InstitutionalStateConflict("event_id was reused with different content")

    @staticmethod
    def _verify_scheduler_lease(
        conn: Any, *, scheduler_name: str, scheduler_owner_id: str,
        fencing_generation: int,
    ) -> None:
        lease = conn.execute(text("""
            SELECT owner_id, fencing_generation
            FROM geolink_scheduler_leases
            WHERE scheduler_name=:name AND lease_expires_at > clock_timestamp()
            FOR UPDATE
        """), {"name": scheduler_name}).mappings().first()
        if (lease is None or lease["owner_id"] != scheduler_owner_id
                or lease["fencing_generation"] != fencing_generation):
            raise InstitutionalStateConflict("scheduler lease is missing or stale")

    def create_goal(
        self, *, goal_id: str, objective: str, team_id: str,
        run_id: str, plan: dict[str, Any], event_id: str,
    ) -> dict[str, Any]:
        goal_id = self._identifier(goal_id, "goal_id")
        team_id = self._identifier(team_id, "team_id")
        run_id = self._identifier(run_id, "run_id")
        event_id = self._identifier(event_id, "event_id")
        if not isinstance(objective, str) or not objective.strip() or len(objective) > 4000:
            raise ValueError("objective must be 1-4000 characters")
        _, plan_json = self._json_object(plan, "plan")
        detail_json = json.dumps({"step_count": len(plan.get("steps", []))}, separators=(",", ":"))
        with self.engine.begin() as conn:
            inserted = conn.execute(text("""
                INSERT INTO geolink_control_goals
                    (goal_id,objective,team_id,active_revision)
                VALUES (:goal_id,:objective,:team_id,1)
                ON CONFLICT(goal_id) DO NOTHING
                RETURNING goal_id
            """), {
                "goal_id": goal_id, "objective": objective.strip(), "team_id": team_id,
            }).first()
            if inserted is None:
                raise InstitutionalStateConflict("goal_id already exists")
            conn.execute(text("""
                INSERT INTO geolink_control_plan_revisions
                    (goal_id,revision,run_id,plan_json,status)
                VALUES (:goal_id,1,:run_id,CAST(:plan AS JSONB),'pending')
            """), {"goal_id": goal_id, "run_id": run_id, "plan": plan_json})
            self._event(
                conn, event_id=event_id, goal_id=goal_id, revision=1,
                event_type="goal_created", detail_json=detail_json,
            )
        return self.get_goal(goal_id)

    def get_goal(self, goal_id: str) -> dict[str, Any]:
        goal_id = self._identifier(goal_id, "goal_id")
        with self.engine.connect() as conn:
            row = conn.execute(text("""
                SELECT g.goal_id,g.objective,g.team_id,g.active_revision,g.version,
                       g.created_at,g.updated_at,r.run_id,r.plan_json,r.status
                FROM geolink_control_goals g
                JOIN geolink_control_plan_revisions r
                  ON r.goal_id=g.goal_id AND r.revision=g.active_revision
                WHERE g.goal_id=:goal_id
            """), {"goal_id": goal_id}).mappings().first()
        if row is None:
            raise PlanningError("goal was not found")
        result = dict(row)
        return result

    def publish_revision(
        self, *, goal_id: str, expected_revision: int, run_id: str,
        plan: dict[str, Any], status: str, event_id: str,
        scheduler_name: str, scheduler_owner_id: str, fencing_generation: int,
        event_type: str = "plan_replanned", details: dict[str, Any] | None = None,
        completed_steps: list[str] | tuple[str, ...] = (),
    ) -> dict[str, Any]:
        goal_id = self._identifier(goal_id, "goal_id")
        run_id = self._identifier(run_id, "run_id")
        event_id = self._identifier(event_id, "event_id")
        scheduler_name = self._identifier(scheduler_name, "scheduler_name")
        scheduler_owner_id = self._identifier(scheduler_owner_id, "scheduler_owner_id")
        if (isinstance(fencing_generation, bool) or not isinstance(fencing_generation, int)
                or fencing_generation < 1):
            raise ValueError("fencing_generation must be a positive integer")
        if (isinstance(expected_revision, bool) or not isinstance(expected_revision, int)
                or expected_revision < 1):
            raise ValueError("expected_revision must be a positive integer")
        if status not in {"pending", "queued", "running", "blocked", "completed"}:
            raise ValueError("unsupported plan status")
        if not isinstance(event_type, str) or not re.fullmatch(r"[a-z][a-z0-9_]{1,79}", event_type):
            raise ValueError("invalid event_type")
        _, plan_json = self._json_object(plan, "plan")
        safe_details, detail_json = self._json_object(details or {}, "details")
        del safe_details
        if not isinstance(completed_steps, (list, tuple)):
            raise ValueError("completed_steps must be a list or tuple of step ids")
        if any(not isinstance(step_id, str) for step_id in completed_steps):
            raise ValueError("completed_steps must contain only strings")
        if len(set(completed_steps)) != len(completed_steps):
            raise ValueError("completed_steps cannot contain duplicates")
        safe_completed = [
            self._identifier(step_id, "completed_step_id") for step_id in completed_steps
        ]
        new_steps = plan.get("steps")
        if not isinstance(new_steps, list):
            raise ValueError("plan.steps must be a list")
        new_steps_by_id = {
            item.get("step_id"): item for item in new_steps
            if isinstance(item, dict) and isinstance(item.get("step_id"), str)
        }
        if len(new_steps_by_id) != len(new_steps):
            raise ValueError("plan.steps must have unique string step_id values")
        if not set(safe_completed).issubset(new_steps_by_id):
            raise InstitutionalStateConflict("new plan must retain every verified completed step")
        new_revision = expected_revision + 1
        with self.engine.begin() as conn:
            row = conn.execute(text("""
                SELECT active_revision,version FROM geolink_control_goals
                WHERE goal_id=:goal_id FOR UPDATE
            """), {"goal_id": goal_id}).mappings().first()
            if row is None:
                raise PlanningError("goal was not found")
            if row["active_revision"] != expected_revision:
                raise InstitutionalStateConflict("goal revision changed concurrently")
            if safe_completed:
                previous = conn.execute(text("""
                    SELECT plan_json FROM geolink_control_plan_revisions
                    WHERE goal_id=:goal_id AND revision=:revision
                """), {
                    "goal_id": goal_id, "revision": expected_revision,
                }).mappings().one()
                previous_plan = previous["plan_json"]
                if isinstance(previous_plan, str):
                    previous_plan = json.loads(previous_plan)
                previous_steps = previous_plan.get("steps") if isinstance(previous_plan, dict) else None
                previous_by_id = {
                    item.get("step_id"): item for item in previous_steps
                    if isinstance(item, dict) and isinstance(item.get("step_id"), str)
                } if isinstance(previous_steps, list) else {}
                if not set(safe_completed).issubset(previous_by_id):
                    raise InstitutionalStateConflict("completed step is absent from the source revision")
                for step_id in safe_completed:
                    if previous_by_id[step_id] != new_steps_by_id[step_id]:
                        raise InstitutionalStateConflict("verified completed step definition cannot change")
            self._verify_scheduler_lease(
                conn, scheduler_name=scheduler_name,
                scheduler_owner_id=scheduler_owner_id,
                fencing_generation=fencing_generation,
            )
            conn.execute(text("""
                INSERT INTO geolink_control_plan_revisions
                    (goal_id,revision,run_id,plan_json,status)
                VALUES (:goal_id,:revision,:run_id,CAST(:plan AS JSONB),:status)
            """), {
                "goal_id": goal_id, "revision": new_revision, "run_id": run_id,
                "plan": plan_json, "status": status,
            })
            for step_id in safe_completed:
                conn.execute(text("""
                    INSERT INTO geolink_control_plan_completed
                        (goal_id,revision,step_id,source_revision)
                    VALUES (:goal_id,:revision,:step_id,:source_revision)
                """), {
                    "goal_id": goal_id, "revision": new_revision,
                    "step_id": step_id, "source_revision": expected_revision,
                })
            changed = conn.execute(text("""
                UPDATE geolink_control_goals
                SET active_revision=:revision,version=version+1,updated_at=clock_timestamp()
                WHERE goal_id=:goal_id AND active_revision=:expected
            """), {
                "goal_id": goal_id, "revision": new_revision,
                "expected": expected_revision,
            })
            if changed.rowcount != 1:
                raise InstitutionalStateConflict("goal revision changed concurrently")
            self._event(
                conn, event_id=event_id, goal_id=goal_id, revision=new_revision,
                event_type=event_type, detail_json=detail_json,
            )
        return self.get_goal(goal_id)

    def get_plan_jobs(self, goal_id: str, revision: int) -> list[dict[str, Any]]:
        goal_id = self._identifier(goal_id, "goal_id")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError("revision must be a positive integer")
        with self.engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT step_id, job_id
                FROM geolink_control_plan_jobs
                WHERE goal_id=:goal_id AND revision=:revision
                ORDER BY step_id
            """), {"goal_id": goal_id, "revision": revision}).mappings().all()
        return [dict(row) for row in rows]

    def get_completed_steps(self, goal_id: str, revision: int) -> list[str]:
        goal_id = self._identifier(goal_id, "goal_id")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError("revision must be a positive integer")
        with self.engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT step_id
                FROM geolink_control_plan_completed
                WHERE goal_id=:goal_id AND revision=:revision
                ORDER BY step_id
            """), {"goal_id": goal_id, "revision": revision}).all()
        return [row[0] for row in rows]

    def record_plan_jobs(
        self, *, goal_id: str, revision: int, jobs: list[dict[str, str]],
        scheduler_name: str, scheduler_owner_id: str, fencing_generation: int,
    ) -> None:
        goal_id = self._identifier(goal_id, "goal_id")
        scheduler_name = self._identifier(scheduler_name, "scheduler_name")
        scheduler_owner_id = self._identifier(scheduler_owner_id, "scheduler_owner_id")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError("revision must be a positive integer")
        if isinstance(fencing_generation, bool) or not isinstance(fencing_generation, int) or fencing_generation < 1:
            raise ValueError("fencing_generation must be a positive integer")
        if not isinstance(jobs, list):
            raise ValueError("jobs must be a list")
        safe_jobs: list[tuple[str, str]] = []
        seen: set[str] = set()
        for item in jobs:
            if not isinstance(item, dict):
                raise ValueError("each job mapping must be an object")
            step_id = self._identifier(item.get("step_id"), "step_id")
            job_id = self._identifier(item.get("job_id"), "job_id")
            if step_id in seen:
                raise ValueError("duplicate step_id in job mappings")
            seen.add(step_id)
            safe_jobs.append((step_id, job_id))
        if not safe_jobs:
            return
        with self.engine.begin() as conn:
            goal = conn.execute(text("""
                SELECT active_revision FROM geolink_control_goals
                WHERE goal_id=:goal_id FOR UPDATE
            """), {"goal_id": goal_id}).mappings().first()
            if goal is None or goal["active_revision"] != revision:
                raise InstitutionalStateConflict("cannot map jobs for a stale plan revision")
            self._verify_scheduler_lease(
                conn, scheduler_name=scheduler_name,
                scheduler_owner_id=scheduler_owner_id,
                fencing_generation=fencing_generation,
            )
            for step_id, job_id in safe_jobs:
                conn.execute(text("""
                    INSERT INTO geolink_control_plan_jobs
                        (goal_id,revision,step_id,job_id)
                    VALUES (:goal_id,:revision,:step_id,:job_id)
                    ON CONFLICT(goal_id,revision,step_id) DO NOTHING
                """), {
                    "goal_id": goal_id, "revision": revision,
                    "step_id": step_id, "job_id": job_id,
                })
                existing = conn.execute(text("""
                    SELECT job_id FROM geolink_control_plan_jobs
                    WHERE goal_id=:goal_id AND revision=:revision AND step_id=:step_id
                """), {
                    "goal_id": goal_id, "revision": revision, "step_id": step_id,
                }).mappings().one()
                if existing["job_id"] != job_id:
                    raise InstitutionalStateConflict("plan step is already mapped to a different queue job")

    def record_plan_dispatch(
        self, *, goal_id: str, revision: int, jobs: list[dict[str, str]],
        status: str, event_id: str, details: dict[str, Any],
        scheduler_name: str, scheduler_owner_id: str, fencing_generation: int,
    ) -> None:
        """Atomically persist dispatch mappings, revision status, event, and outbox."""
        goal_id = self._identifier(goal_id, "goal_id")
        event_id = self._identifier(event_id, "event_id")
        scheduler_name = self._identifier(scheduler_name, "scheduler_name")
        scheduler_owner_id = self._identifier(scheduler_owner_id, "scheduler_owner_id")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError("revision must be a positive integer")
        if isinstance(fencing_generation, bool) or not isinstance(fencing_generation, int) or fencing_generation < 1:
            raise ValueError("fencing_generation must be a positive integer")
        if status not in {"pending", "queued", "running", "blocked", "completed"}:
            raise ValueError("unsupported plan status")
        if not isinstance(jobs, list):
            raise ValueError("jobs must be a list")
        safe_jobs: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in jobs:
            if not isinstance(item, dict):
                raise ValueError("each job mapping must be an object")
            step_id = self._identifier(item.get("step_id"), "step_id")
            job_id = self._identifier(item.get("job_id"), "job_id")
            if step_id in seen:
                raise ValueError("duplicate step_id in job mappings")
            seen.add(step_id)
            safe_jobs.append({"step_id": step_id, "job_id": job_id})
        safe_jobs.sort(key=lambda item: item["step_id"])
        safe_details, detail_json = self._json_object(details, "details")
        payload = {
            "goal_id": goal_id,
            "revision": revision,
            "status": status,
            "jobs": safe_jobs,
            "details": safe_details,
        }
        _, payload_json = self._json_object(payload, "outbox payload")
        with self.engine.begin() as conn:
            goal = conn.execute(text("""
                SELECT active_revision FROM geolink_control_goals
                WHERE goal_id=:goal_id FOR UPDATE
            """), {"goal_id": goal_id}).mappings().first()
            if goal is None or goal["active_revision"] != revision:
                raise InstitutionalStateConflict("cannot dispatch jobs for a stale plan revision")
            self._verify_scheduler_lease(
                conn, scheduler_name=scheduler_name,
                scheduler_owner_id=scheduler_owner_id,
                fencing_generation=fencing_generation,
            )
            for item in safe_jobs:
                conn.execute(text("""
                    INSERT INTO geolink_control_plan_jobs
                        (goal_id,revision,step_id,job_id)
                    VALUES (:goal_id,:revision,:step_id,:job_id)
                    ON CONFLICT(goal_id,revision,step_id) DO NOTHING
                """), {
                    "goal_id": goal_id, "revision": revision,
                    "step_id": item["step_id"], "job_id": item["job_id"],
                })
                existing = conn.execute(text("""
                    SELECT job_id FROM geolink_control_plan_jobs
                    WHERE goal_id=:goal_id AND revision=:revision AND step_id=:step_id
                """), {
                    "goal_id": goal_id, "revision": revision,
                    "step_id": item["step_id"],
                }).mappings().one()
                if existing["job_id"] != item["job_id"]:
                    raise InstitutionalStateConflict(
                        "plan step is already mapped to a different queue job"
                    )
            changed = conn.execute(text("""
                UPDATE geolink_control_plan_revisions
                SET status=:status
                WHERE goal_id=:goal_id AND revision=:revision
            """), {
                "status": status, "goal_id": goal_id, "revision": revision,
            })
            if changed.rowcount != 1:
                raise PlanningError("plan revision was not found")
            conn.execute(text("""
                UPDATE geolink_control_goals
                SET updated_at=clock_timestamp()
                WHERE goal_id=:goal_id AND active_revision=:revision
            """), {"goal_id": goal_id, "revision": revision})
            self._event(
                conn, event_id=event_id, goal_id=goal_id, revision=revision,
                event_type="plan_dispatch_recorded", detail_json=detail_json,
            )
            self._insert_outbox(
                conn, event_id=event_id, aggregate_id=goal_id,
                event_type="plan_dispatch_recorded", payload_json=payload_json,
            )

    def update_plan_status(
        self, *, goal_id: str, revision: int, status: str, event_id: str,
        details: dict[str, Any], scheduler_name: str, scheduler_owner_id: str,
        fencing_generation: int,
    ) -> None:
        goal_id = self._identifier(goal_id, "goal_id")
        event_id = self._identifier(event_id, "event_id")
        scheduler_name = self._identifier(scheduler_name, "scheduler_name")
        scheduler_owner_id = self._identifier(scheduler_owner_id, "scheduler_owner_id")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError("revision must be a positive integer")
        if isinstance(fencing_generation, bool) or not isinstance(fencing_generation, int) or fencing_generation < 1:
            raise ValueError("fencing_generation must be a positive integer")
        if status not in {"pending", "queued", "running", "blocked", "completed"}:
            raise ValueError("unsupported plan status")
        _, detail_json = self._json_object(details, "details")
        with self.engine.begin() as conn:
            goal = conn.execute(text("""
                SELECT active_revision FROM geolink_control_goals
                WHERE goal_id=:goal_id FOR UPDATE
            """), {"goal_id": goal_id}).mappings().first()
            if goal is None or goal["active_revision"] != revision:
                raise InstitutionalStateConflict("cannot update a stale plan revision")
            self._verify_scheduler_lease(
                conn, scheduler_name=scheduler_name,
                scheduler_owner_id=scheduler_owner_id,
                fencing_generation=fencing_generation,
            )
            changed = conn.execute(text("""
                UPDATE geolink_control_plan_revisions
                SET status=:status
                WHERE goal_id=:goal_id AND revision=:revision
            """), {
                "status": status, "goal_id": goal_id, "revision": revision,
            })
            if changed.rowcount != 1:
                raise PlanningError("plan revision was not found")
            conn.execute(text("""
                UPDATE geolink_control_goals
                SET updated_at=clock_timestamp()
                WHERE goal_id=:goal_id AND active_revision=:revision
            """), {"goal_id": goal_id, "revision": revision})
            self._event(
                conn, event_id=event_id, goal_id=goal_id, revision=revision,
                event_type="plan_refreshed", detail_json=detail_json,
            )

    def list_goals(
        self, *, include_completed: bool = False, limit: int = 100,
    ) -> list[dict[str, Any]]:
        if not isinstance(include_completed, bool):
            raise ValueError("include_completed must be a boolean")
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        safe_limit = max(1, min(limit, 100))
        query = """
            SELECT g.goal_id,g.objective,g.team_id,g.active_revision,g.version,
                   g.updated_at,r.status
            FROM geolink_control_goals g
            JOIN geolink_control_plan_revisions r
              ON r.goal_id=g.goal_id AND r.revision=g.active_revision
        """
        if not include_completed:
            query += " WHERE r.status <> 'completed'"
        query += " ORDER BY g.updated_at ASC LIMIT :limit"
        with self.engine.connect() as conn:
            rows = conn.execute(text(query), {"limit": safe_limit}).mappings().all()
        return [dict(row) for row in rows]

    def append_event(
        self, *, event_id: str, goal_id: str, revision: int,
        event_type: str, details: dict[str, Any],
    ) -> None:
        event_id = self._identifier(event_id, "event_id")
        goal_id = self._identifier(goal_id, "goal_id")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError("revision must be a positive integer")
        if not isinstance(event_type, str) or not re.fullmatch(r"[a-z][a-z0-9_]{1,79}", event_type):
            raise ValueError("invalid event_type")
        _, detail_json = self._json_object(details, "details")
        with self.engine.begin() as conn:
            exists = conn.execute(text("""
                SELECT 1 FROM geolink_control_plan_revisions
                WHERE goal_id=:goal_id AND revision=:revision
            """), {"goal_id": goal_id, "revision": revision}).first()
            if exists is None:
                raise PlanningError("plan revision was not found")
            self._event(
                conn, event_id=event_id, goal_id=goal_id, revision=revision,
                event_type=event_type, detail_json=detail_json,
            )

    def list_events(self, goal_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        goal_id = self._identifier(goal_id, "goal_id")
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        safe_limit = max(1, min(limit, 500))
        with self.engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT event_id,goal_id,revision,event_type,detail_json,created_at
                FROM geolink_control_plan_events
                WHERE goal_id=:goal_id
                ORDER BY created_at,event_id LIMIT :limit
            """), {"goal_id": goal_id, "limit": safe_limit}).mappings().all()
        return [dict(row) for row in rows]

    def acquire_scheduler_lease(
        self, *, scheduler_name: str, owner_id: str, lease_seconds: float = 30,
    ) -> dict[str, Any] | None:
        scheduler_name = self._identifier(scheduler_name, "scheduler_name")
        owner_id = self._identifier(owner_id, "owner_id")
        lease_seconds = self._lease_seconds(lease_seconds)
        with self.engine.begin() as conn:
            inserted = conn.execute(text("""
                INSERT INTO geolink_scheduler_leases
                    (scheduler_name,owner_id,fencing_generation,lease_expires_at)
                VALUES (:name,:owner,1,clock_timestamp() + (:seconds * INTERVAL '1 second'))
                ON CONFLICT(scheduler_name) DO NOTHING
                RETURNING scheduler_name,owner_id,fencing_generation,lease_expires_at
            """), {"name": scheduler_name, "owner": owner_id, "seconds": lease_seconds}).mappings().first()
            if inserted is not None:
                return dict(inserted)

            current = conn.execute(text("""
                SELECT owner_id,fencing_generation,
                       lease_expires_at <= clock_timestamp() AS expired
                FROM geolink_scheduler_leases
                WHERE scheduler_name=:name FOR UPDATE
            """), {"name": scheduler_name}).mappings().one()
            # Acquisition is exclusive even when the caller reuses the same owner
            # identifier. Only renew() may extend a live lease; this prevents two
            # processes sharing an owner id from holding the same fencing token.
            if not current["expired"]:
                return None

            generation = current["fencing_generation"] + 1
            conn.execute(text("""
                UPDATE geolink_scheduler_leases
                SET owner_id=:owner,fencing_generation=:generation,
                    lease_expires_at=clock_timestamp() + (:seconds * INTERVAL '1 second'),
                    updated_at=clock_timestamp()
                WHERE scheduler_name=:name
            """), {
                "name": scheduler_name, "owner": owner_id,
                "generation": generation, "seconds": lease_seconds,
            })
            row = conn.execute(text("""
                SELECT scheduler_name,owner_id,fencing_generation,lease_expires_at
                FROM geolink_scheduler_leases WHERE scheduler_name=:name
            """), {"name": scheduler_name}).mappings().one()
            return dict(row)

    def renew_scheduler_lease(
        self, *, scheduler_name: str, owner_id: str,
        fencing_generation: int, lease_seconds: float = 30,
    ) -> bool:
        scheduler_name = self._identifier(scheduler_name, "scheduler_name")
        owner_id = self._identifier(owner_id, "owner_id")
        lease_seconds = self._lease_seconds(lease_seconds)
        if (isinstance(fencing_generation, bool) or not isinstance(fencing_generation, int)
                or fencing_generation < 1):
            raise ValueError("fencing_generation must be a positive integer")
        with self.engine.begin() as conn:
            result = conn.execute(text("""
                UPDATE geolink_scheduler_leases
                SET lease_expires_at=clock_timestamp() + (:seconds * INTERVAL '1 second'),
                    updated_at=clock_timestamp()
                WHERE scheduler_name=:name AND owner_id=:owner
                  AND fencing_generation=:generation
                  AND lease_expires_at > clock_timestamp()
            """), {
                "name": scheduler_name, "owner": owner_id,
                "generation": fencing_generation, "seconds": lease_seconds,
            })
            return result.rowcount == 1

    def release_scheduler_lease(
        self, *, scheduler_name: str, owner_id: str, fencing_generation: int,
    ) -> bool:
        scheduler_name = self._identifier(scheduler_name, "scheduler_name")
        owner_id = self._identifier(owner_id, "owner_id")
        if (isinstance(fencing_generation, bool) or not isinstance(fencing_generation, int)
                or fencing_generation < 1):
            raise ValueError("fencing_generation must be a positive integer")
        with self.engine.begin() as conn:
            result = conn.execute(text("""
                UPDATE geolink_scheduler_leases
                SET lease_expires_at=clock_timestamp(),updated_at=clock_timestamp()
                WHERE scheduler_name=:name AND owner_id=:owner
                  AND fencing_generation=:generation
            """), {
                "name": scheduler_name, "owner": owner_id,
                "generation": fencing_generation,
            })
            return result.rowcount == 1

    @staticmethod
    def _insert_outbox(
        conn: Any, *, event_id: str, aggregate_id: str,
        event_type: str, payload_json: str,
    ) -> bool:
        inserted = conn.execute(text("""
            INSERT INTO geolink_control_outbox
                (event_id,aggregate_id,event_type,payload_json)
            VALUES (:event_id,:aggregate_id,:event_type,CAST(:payload AS JSONB))
            ON CONFLICT(event_id) DO NOTHING RETURNING event_id
        """), {
            "event_id": event_id, "aggregate_id": aggregate_id,
            "event_type": event_type, "payload": payload_json,
        }).first()
        if inserted is not None:
            return True
        existing = conn.execute(text("""
            SELECT aggregate_id,event_type,payload_json
            FROM geolink_control_outbox WHERE event_id=:event_id
        """), {"event_id": event_id}).mappings().one()
        if (
            existing["aggregate_id"] != aggregate_id
            or existing["event_type"] != event_type
            or existing["payload_json"] != json.loads(payload_json)
        ):
            raise InstitutionalStateConflict("outbox event_id was reused with different content")
        return False

    def enqueue_outbox(
        self, *, event_id: str, aggregate_id: str, event_type: str,
        payload: dict[str, Any],
    ) -> bool:
        event_id = self._identifier(event_id, "event_id")
        aggregate_id = self._identifier(aggregate_id, "aggregate_id")
        if not isinstance(event_type, str) or not re.fullmatch(r"[a-z][a-z0-9_]{1,79}", event_type):
            raise ValueError("invalid event_type")
        _, payload_json = self._json_object(payload, "payload")
        with self.engine.begin() as conn:
            inserted = conn.execute(text("""
                INSERT INTO geolink_control_outbox
                    (event_id,aggregate_id,event_type,payload_json)
                VALUES (:event_id,:aggregate_id,:event_type,CAST(:payload AS JSONB))
                ON CONFLICT(event_id) DO NOTHING RETURNING event_id
            """), {
                "event_id": event_id, "aggregate_id": aggregate_id,
                "event_type": event_type, "payload": payload_json,
            }).first()
            if inserted is not None:
                return True
            existing = conn.execute(text("""
                SELECT aggregate_id,event_type,payload_json
                FROM geolink_control_outbox WHERE event_id=:event_id
            """), {"event_id": event_id}).mappings().one()
            if (
                existing["aggregate_id"] != aggregate_id
                or existing["event_type"] != event_type
                or existing["payload_json"] != payload
            ):
                raise InstitutionalStateConflict("outbox event_id was reused with different content")
            return False

    def claim_outbox(
        self, *, owner_id: str, limit: int = 20, lease_seconds: float = 30,
    ) -> list[dict[str, Any]]:
        owner_id = self._identifier(owner_id, "owner_id")
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        safe_limit = max(1, min(limit, 100))
        lease_seconds = self._lease_seconds(lease_seconds)
        with self.engine.begin() as conn:
            rows = conn.execute(text("""
                SELECT event_id FROM geolink_control_outbox
                WHERE delivered_at IS NULL AND available_at <= clock_timestamp()
                  AND (lock_expires_at IS NULL OR lock_expires_at <= clock_timestamp())
                ORDER BY created_at,event_id
                LIMIT :limit FOR UPDATE SKIP LOCKED
            """), {"limit": safe_limit}).all()
            claimed = []
            for (event_id,) in rows:
                row = conn.execute(text("""
                    UPDATE geolink_control_outbox
                    SET locked_by=:owner,lock_generation=COALESCE(lock_generation,0)+1,
                        lock_expires_at=clock_timestamp() + (:seconds * INTERVAL '1 second'),
                        attempts=attempts+1
                    WHERE event_id=:event_id
                    RETURNING event_id,aggregate_id,event_type,payload_json,attempts,lock_generation
                """), {
                    "owner": owner_id, "seconds": lease_seconds, "event_id": event_id,
                }).mappings().one()
                claimed.append(dict(row))
            return claimed

    def mark_outbox_delivered(
        self, *, event_id: str, owner_id: str, lock_generation: int,
    ) -> bool:
        event_id = self._identifier(event_id, "event_id")
        owner_id = self._identifier(owner_id, "owner_id")
        if isinstance(lock_generation, bool) or not isinstance(lock_generation, int) or lock_generation < 1:
            raise ValueError("lock_generation must be a positive integer")
        with self.engine.begin() as conn:
            result = conn.execute(text("""
                UPDATE geolink_control_outbox
                SET delivered_at=clock_timestamp(),locked_by=NULL,lock_expires_at=NULL
                WHERE event_id=:event_id AND locked_by=:owner
                  AND lock_generation=:generation AND delivered_at IS NULL
                  AND lock_expires_at > clock_timestamp()
            """), {
                "event_id": event_id, "owner": owner_id, "generation": lock_generation,
            })
            return result.rowcount == 1

    def close(self) -> None:
        """Dispose pooled connections owned by this store."""
        self.engine.dispose()
