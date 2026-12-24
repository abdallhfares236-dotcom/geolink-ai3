"""Durable coordination of agent-team plans against real queue job state.

The coordinator treats SQLiteTaskQueue records as the source of truth. Caller-provided
completion flags are never accepted as evidence that a plan step has completed.
"""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from agent_team_manager import AgentTeamManager, TeamPlan, TeamPlanStep


class TeamRunCoordinatorError(RuntimeError):
    """Raised when a durable team run is invalid or inconsistent."""


class TeamRunCoordinator:
    """Persist plans and step/job mappings; schedule only verified-ready work."""

    def __init__(self, manager: AgentTeamManager) -> None:
        if not isinstance(manager, AgentTeamManager):
            raise TypeError("manager must be an AgentTeamManager")
        self.manager = manager
        self.queue = manager.queue
        self.database_path = self.queue.database_path
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.database_path, timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _initialize(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS geolink_team_runs (
                    team_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    max_parallel_steps INTEGER NOT NULL DEFAULT 4
                        CHECK (max_parallel_steps BETWEEN 1 AND 64),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (team_id, run_id)
                )
            """)
            columns = {
                row["name"] for row in conn.execute(
                    "PRAGMA table_info(geolink_team_runs)"
                ).fetchall()
            }
            if "max_parallel_steps" not in columns:
                conn.execute(
                    "ALTER TABLE geolink_team_runs ADD COLUMN "
                    "max_parallel_steps INTEGER NOT NULL DEFAULT 4 "
                    "CHECK (max_parallel_steps BETWEEN 1 AND 64)"
                )
            conn.execute("""
                CREATE TABLE IF NOT EXISTS geolink_team_steps (
                    team_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    step_id TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (team_id, run_id, step_id),
                    UNIQUE (job_id),
                    FOREIGN KEY (team_id, run_id)
                        REFERENCES geolink_team_runs(team_id, run_id)
                        ON DELETE CASCADE
                )
            """)

    @staticmethod
    def _serialize_plan(plan: TeamPlan) -> str:
        data = {
            "team_id": plan.team_id,
            "run_id": plan.run_id,
            "steps": [
                {
                    "step_id": step.step_id,
                    "worker_id": step.worker_id,
                    "task_type": step.task_type,
                    "payload": step.payload,
                    "depends_on": list(step.depends_on),
                }
                for step in plan.steps
            ],
        }
        try:
            return json.dumps(data, ensure_ascii=False, allow_nan=False,
                              sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise TeamRunCoordinatorError("plan must contain JSON-compatible payloads") from exc

    @staticmethod
    def _deserialize_plan(raw: str) -> TeamPlan:
        try:
            data = json.loads(raw)
            steps = tuple(
                TeamPlanStep(
                    step_id=item["step_id"],
                    worker_id=item["worker_id"],
                    task_type=item["task_type"],
                    payload=item["payload"],
                    depends_on=tuple(item["depends_on"]),
                )
                for item in data["steps"]
            )
            return TeamPlan(data["team_id"], data["run_id"], steps)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise TeamRunCoordinatorError("stored team plan is invalid") from exc

    @staticmethod
    def _validate_parallelism(max_parallel_steps: int) -> int:
        if (
            not isinstance(max_parallel_steps, int)
            or isinstance(max_parallel_steps, bool)
            or not 1 <= max_parallel_steps <= 64
        ):
            raise ValueError("max_parallel_steps must be an integer between 1 and 64")
        return max_parallel_steps

    def submit(
        self, plan: TeamPlan, *, max_attempts: int = 3, max_parallel_steps: int = 4,
    ) -> dict[str, Any]:
        max_parallel_steps = self._validate_parallelism(max_parallel_steps)
        if not isinstance(plan, TeamPlan):
            raise TypeError("plan must be a TeamPlan")
        # Revalidate membership, worker routes, dependency order and identifiers.
        validated = self.manager.create_plan(plan.team_id, plan.run_id, plan.steps)
        serialized = self._serialize_plan(validated)
        now = time.time()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT plan_json FROM geolink_team_runs WHERE team_id=? AND run_id=?",
                (validated.team_id, validated.run_id),
            ).fetchone()
            if existing is not None and existing["plan_json"] != serialized:
                conn.rollback()
                raise TeamRunCoordinatorError("run_id already exists with a different plan")
            if existing is None:
                conn.execute(
                    "INSERT INTO geolink_team_runs "
                    "(team_id, run_id, plan_json, max_parallel_steps, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        validated.team_id, validated.run_id, serialized,
                        max_parallel_steps, now, now,
                    ),
                )
            conn.commit()
        return self.refresh(
            validated.team_id, validated.run_id,
            max_attempts=max_attempts,
        )

    def refresh(
        self, team_id: str, run_id: str, *,
        max_attempts: int = 3, max_parallel_steps: int | None = None,
    ) -> dict[str, Any]:
        with self._connect() as conn:
            run = conn.execute(
                "SELECT plan_json, max_parallel_steps FROM geolink_team_runs "
                "WHERE team_id=? AND run_id=?",
                (team_id, run_id),
            ).fetchone()
            if run is None:
                raise TeamRunCoordinatorError("team run was not found")
            if max_parallel_steps is None:
                max_parallel_steps = int(run["max_parallel_steps"])
            else:
                max_parallel_steps = self._validate_parallelism(max_parallel_steps)
                conn.execute(
                    "UPDATE geolink_team_runs SET max_parallel_steps=? "
                    "WHERE team_id=? AND run_id=?",
                    (max_parallel_steps, team_id, run_id),
                )
            plan = self._deserialize_plan(run["plan_json"])
            # A restart may rebuild registrations; never trust stale serialized routing.
            plan = self.manager.create_plan(plan.team_id, plan.run_id, plan.steps)
            mappings = conn.execute(
                "SELECT step_id, job_id FROM geolink_team_steps "
                "WHERE team_id=? AND run_id=? ORDER BY created_at, step_id",
                (team_id, run_id),
            ).fetchall()

        job_by_step = {row["step_id"]: row["job_id"] for row in mappings}
        job_states: dict[str, dict[str, Any]] = {}
        completed: set[str] = set()
        for step_id, job_id in job_by_step.items():
            job = self.queue.get(job_id)
            if job is None:
                job_states[step_id] = {"status": "missing", "job_id": job_id}
            else:
                status = job.get("status")
                job_states[step_id] = {"status": status, "job_id": job_id}
                if status == "completed":
                    completed.add(step_id)

        # Count durable queued/running jobs against this run's bounded capacity.
        # Existing mappings (including failed/missing jobs) are never resubmitted.
        active_count = sum(
            item.get("status") in {"queued", "running"}
            for item in job_states.values()
        )
        available_slots = max(0, max_parallel_steps - active_count)
        scheduled = []
        if available_slots:
            scheduled = self.manager.enqueue_ready_steps(
                plan,
                completed_step_ids=completed,
                already_scheduled_step_ids=(set(job_by_step) - completed),
                max_new_steps=available_slots,
                max_attempts=max_attempts,
            )
        now = time.time()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for item in scheduled:
                job_id = item["job"]["id"]
                conn.execute(
                    "INSERT OR IGNORE INTO geolink_team_steps "
                    "(team_id, run_id, step_id, job_id, created_at) VALUES (?, ?, ?, ?, ?)",
                    (team_id, run_id, item["step_id"], job_id, now),
                )
                job_states[item["step_id"]] = {
                    "status": item["job"]["status"],
                    "job_id": job_id,
                }
            conn.execute(
                "UPDATE geolink_team_runs SET updated_at=? WHERE team_id=? AND run_id=?",
                (now, team_id, run_id),
            )
            conn.commit()

        # Include unscheduled steps and distinguish blocked dependencies from pending work.
        for step in plan.steps:
            if step.step_id in job_states:
                continue
            failed_dependencies = [
                dep for dep in step.depends_on
                if job_states.get(dep, {}).get("status") in {"failed", "missing", "blocked"}
            ]
            if failed_dependencies:
                job_states[step.step_id] = {
                    "status": "blocked",
                    "blocked_by": failed_dependencies,
                }
            elif set(step.depends_on).issubset(completed):
                # A ready step should have been enqueued unless a queue error occurred.
                job_states[step.step_id] = {"status": "pending"}
            else:
                job_states[step.step_id] = {"status": "waiting"}

        statuses = [job_states[step.step_id]["status"] for step in plan.steps]
        if all(status == "completed" for status in statuses):
            run_status = "completed"
        elif any(status == "failed" for status in statuses):
            run_status = "failed"
        elif any(status == "running" for status in statuses):
            run_status = "running"
        elif any(status == "queued" for status in statuses):
            run_status = "queued"
        elif any(status in {"blocked", "missing"} for status in statuses):
            run_status = "blocked"
        else:
            run_status = "pending"

        return {
            "team_id": team_id,
            "run_id": run_id,
            "status": run_status,
            "steps": [
                {"step_id": step.step_id, **job_states[step.step_id]}
                for step in plan.steps
            ],
        }
