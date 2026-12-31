"""Persistent continuous planning over trusted GeoLink agent teams.

The planning callback proposes a bounded DAG; AgentTeamManager validates every worker
route before enqueue. Queue records, not planner claims, are the source of completion
truth. Replans create a new immutable revision and carry forward verified completions.
"""
from __future__ import annotations

import json
import hashlib
from contextlib import closing, contextmanager
import re
import sqlite3
import threading
import time
import uuid
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Iterable

from agent_team_manager import AgentTeamManager, TeamPlan, TeamPlanStep
from postgres_planner_lease import PostgreSQLPlannerLease
from postgres_planning_store import PostgreSQLPlanningConnection, initialize_postgres_planning_schema
from postgres_task_queue import PostgreSQLTaskQueue
from sqlalchemy import create_engine


def _serialize_transition(method: Callable[..., Any]) -> Callable[..., Any]:
    """Serialize state-changing planner operations within one control-plane process.

    This lock protects threads sharing one engine instance. It is deliberately not
    presented as a distributed lock: multiple hosts still require shared PostgreSQL
    planning metadata and a database-backed planner lease before concurrent operation.
    """
    @wraps(method)
    def wrapped(self: Any, *args: Any, **kwargs: Any) -> Any:
        with self._transition_lock:
            with self._planner_lease_scope():
                return method(self, *args, **kwargs)
    return wrapped


class PlanningError(RuntimeError):
    """Invalid goal, plan, or inconsistent persisted planning state."""

    def __init__(self, message: str, *, error_code: str = "planning_error") -> None:
        super().__init__(message)
        self.error_code = error_code if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", error_code) else "planning_error"


_SAFE_PLANNING_ERROR_CODES = {
    "persisted cloud goal payload is invalid": "goal_payload_invalid",
    "persisted cloud goal payload has an invalid schema": "goal_payload_schema_invalid",
    "persisted cloud goal step is invalid": "goal_step_invalid",
    "persisted goal step is invalid": "goal_step_invalid",
    "persisted goal step ID or objective is invalid": "goal_step_fields_invalid",
    "DAG dependencies must reference earlier steps": "goal_dependency_order_invalid",
    "persisted specialist skill_id is not in the trusted skill registry": "specialist_skill_untrusted",
    "explicit specialist routing is reserved for institutional goals": "specialist_route_not_allowed",
    "approved task route is not canonicalizable": "approved_route_invalid",
    "previous plan snapshot is invalid": "previous_plan_snapshot_invalid",
    "previous plan step is invalid": "previous_plan_step_invalid",
    "previous plan step is incomplete": "previous_plan_step_incomplete",
    "previous plan task route has no trusted worker": "previous_plan_worker_route_unresolved",
    "replanned task ID exceeds the queue limit": "replanned_task_id_too_long",
    "replan cannot rewrite a verified completed step": "completed_step_rewrite_rejected",
    "replan must retain every verified completed step id": "completed_step_missing",
    "team is not registered": "planner_team_unregistered",
    "invalid run_id": "planner_run_id_invalid",
    "a team plan must contain at least one step": "empty_team_plan",
    "invalid step_id": "plan_step_id_invalid",
    "duplicate step_id": "plan_step_id_duplicate",
    "step payload must be a JSON object": "plan_step_payload_invalid",
    "worker_id is required": "plan_worker_id_missing",
    "step worker is not a member of this team": "plan_worker_not_in_team",
    "worker is not registered for the requested task type": "plan_worker_task_route_mismatch",
    "task_type is required": "plan_task_type_missing",
    "dependencies must be valid step id strings": "plan_dependency_invalid",
    "dependencies must refer to earlier steps in this plan": "plan_dependency_order_invalid",
}


def _safe_planning_error_code(exc: BaseException) -> str:
    """Return an allowlisted diagnostic code; never persist exception text."""
    message = str(exc).strip()
    known = _SAFE_PLANNING_ERROR_CODES.get(message)
    if known:
        return known
    if isinstance(exc, ValueError):
        return "value_error_unclassified"
    if isinstance(exc, TypeError):
        return "type_error_unclassified"
    return "planning_error_unclassified"


def _is_approval_route_migration_only(old_step: TeamPlanStep, new_step: TeamPlanStep) -> bool:
    """Allow a completed step's legacy task namespace to migrate without changing its work."""
    prefix = "ai.task.approved.openrouter"
    old_type = old_step.task_type
    if not (old_type == "ai.task" or old_type.startswith("ai.task.")):
        return False
    if old_type == prefix or old_type.startswith(prefix + "."):
        return False
    expected_type = prefix + old_type[len("ai.task"):]
    if (new_step.step_id, new_step.worker_id, new_step.task_type, new_step.depends_on) != (
        old_step.step_id, old_step.worker_id, expected_type, old_step.depends_on
    ):
        return False
    try:
        old_payload = json.loads(json.dumps(old_step.payload, ensure_ascii=False))
        new_payload = json.loads(json.dumps(new_step.payload, ensure_ascii=False))
        old_request = old_payload.get("task_request")
        new_request = new_payload.get("task_request")
        if not isinstance(old_request, dict) or not isinstance(new_request, dict):
            return False
        if old_request.get("task_type") != old_type:
            return False
        old_request["task_type"] = expected_type
        return old_payload == new_payload and new_request.get("task_type") == expected_type
    except (TypeError, ValueError, AttributeError):
        return False


PlanBuilder = Callable[[str, dict[str, Any]], Iterable[TeamPlanStep]]
_SECRET_KEY = re.compile(r"(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret|authorization|private[_-]?key)", re.IGNORECASE)


def _reject_secret_fields(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and _SECRET_KEY.search(key):
                raise PlanningError("plan payload must not contain credential-like fields")
            _reject_secret_fields(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _reject_secret_fields(item)


class ContinuousPlanningEngine:
    def __init__(
        self, manager: AgentTeamManager,
        database_path: str | None = "data/continuous_plans.sqlite3",
        *, database_url: str | None = None, planner_owner_id: str | None = None,
        planner_lease_name: str = "continuous-planning", planner_lease_seconds: float = 30.0,
    ) -> None:
        if not isinstance(manager, AgentTeamManager):
            raise TypeError("manager must be an AgentTeamManager")
        if database_url is None:
            if not isinstance(database_path, str) or not database_path.strip() or database_path == ":memory:":
                raise ValueError("a file-backed planning database is required")
        else:
            if not isinstance(database_url, str) or not database_url.startswith(
                ("postgresql://", "postgresql+psycopg://", "postgres://")
            ):
                raise ValueError("database_url must be a PostgreSQL URL")
            if not isinstance(manager.queue, PostgreSQLTaskQueue):
                raise TypeError("PostgreSQL planning metadata requires a PostgreSQLTaskQueue")
            normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1)
            normalized = normalized.replace("postgresql://", "postgresql+psycopg://", 1)
            from sqlalchemy.engine import make_url
            planning_url = make_url(normalized)
            queue_url = manager.queue.engine.url
            if (queue_url.host, queue_url.port, queue_url.database) != (
                planning_url.host, planning_url.port, planning_url.database
            ):
                raise ValueError("planning metadata and task queue must share the same PostgreSQL database")
            if planner_owner_id is None:
                planner_owner_id = "planner-" + uuid.uuid4().hex
            if not isinstance(planner_owner_id, str) or not planner_owner_id.strip() or len(planner_owner_id) > 160:
                raise ValueError("planner_owner_id must contain 1-160 characters")
            if not isinstance(planner_lease_name, str) or not planner_lease_name.strip() or len(planner_lease_name) > 160:
                raise ValueError("planner_lease_name must contain 1-160 characters")
        self.manager = manager
        self.queue = manager.queue
        self.database_path = database_path
        self.database_url = database_url
        self._transition_lock = threading.RLock()
        self._lease_local = threading.local()
        self._pg_engine = None
        self._planner_lease = None
        self._planner_owner_id = planner_owner_id
        self._planner_lease_name = planner_lease_name
        self._planner_lease_seconds = planner_lease_seconds
        if database_url is not None:
            normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1)
            normalized = normalized.replace("postgresql://", "postgresql+psycopg://", 1)
            self._pg_engine = create_engine(normalized, pool_pre_ping=True, future=True)
            self._planner_lease = PostgreSQLPlannerLease(normalized, engine=self._pg_engine)
        else:
            Path(database_path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _planner_lease_scope(self):
        if self._planner_lease is None:
            yield
            return
        depth = getattr(self._lease_local, "depth", 0)
        if depth:
            self._lease_local.depth = depth + 1
            try:
                yield
            finally:
                self._lease_local.depth -= 1
            return
        lease = self._planner_lease.acquire(
            self._planner_lease_name, self._planner_owner_id,
            lease_seconds=self._planner_lease_seconds,
        )
        self._lease_local.depth = 1
        self._lease_local.fencing_token = lease["fencing_token"]
        stop_heartbeat = threading.Event()
        interval = max(0.5, min(float(self._planner_lease_seconds) / 3.0, 30.0))

        def renew_lease() -> None:
            while not stop_heartbeat.wait(interval):
                try:
                    self._planner_lease.heartbeat(
                        self._planner_lease_name, self._planner_owner_id,
                        lease["fencing_token"], lease_seconds=self._planner_lease_seconds,
                    )
                except Exception:
                    # The next planning write revalidates the token inside PostgreSQL.
                    return

        heartbeat_thread = threading.Thread(
            target=renew_lease, name="geolink-planner-lease-heartbeat", daemon=True,
        )
        heartbeat_thread.start()
        try:
            yield
        finally:
            stop_heartbeat.set()
            heartbeat_thread.join(timeout=max(1.0, min(interval + 1.0, 5.0)))
            self._lease_local.depth = 0
            self._lease_local.fencing_token = None
            self._planner_lease.release(
                self._planner_lease_name, self._planner_owner_id, lease["fencing_token"]
            )

    def close(self) -> None:
        """Close planning metadata and lease connection pools."""
        if self._pg_engine is not None:
            self._pg_engine.dispose()

    def _connect(self):
        if self._pg_engine is not None:
            token = getattr(self._lease_local, "fencing_token", None)
            return PostgreSQLPlanningConnection(
                self._pg_engine, lease_name=self._planner_lease_name,
                owner_id=self._planner_owner_id, fencing_token=token or -1,
            )
        conn = sqlite3.connect(self.database_path, timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _initialize(self) -> None:
        if self._pg_engine is not None:
            initialize_postgres_planning_schema(self._pg_engine)
            return
        with closing(self._connect()) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS geolink_goals (
                    goal_id TEXT PRIMARY KEY, objective TEXT NOT NULL, team_id TEXT NOT NULL,
                    active_revision INTEGER NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS geolink_plan_revisions (
                    goal_id TEXT NOT NULL, revision INTEGER NOT NULL, run_id TEXT NOT NULL,
                    plan_json TEXT NOT NULL, status TEXT NOT NULL, created_at REAL NOT NULL,
                    PRIMARY KEY(goal_id, revision), UNIQUE(run_id),
                    FOREIGN KEY(goal_id) REFERENCES geolink_goals(goal_id) ON DELETE CASCADE
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS geolink_plan_jobs (
                    goal_id TEXT NOT NULL, revision INTEGER NOT NULL, step_id TEXT NOT NULL,
                    job_id TEXT NOT NULL, created_at REAL NOT NULL,
                    PRIMARY KEY(goal_id, revision, step_id),
                    FOREIGN KEY(goal_id, revision) REFERENCES geolink_plan_revisions(goal_id, revision)
                    ON DELETE CASCADE
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS geolink_plan_completed (
                    goal_id TEXT NOT NULL, revision INTEGER NOT NULL, step_id TEXT NOT NULL,
                    source_revision INTEGER NOT NULL,
                    PRIMARY KEY(goal_id, revision, step_id),
                    FOREIGN KEY(goal_id, revision) REFERENCES geolink_plan_revisions(goal_id, revision)
                    ON DELETE CASCADE
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS geolink_plan_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT, goal_id TEXT NOT NULL,
                    revision INTEGER NOT NULL, event_type TEXT NOT NULL, detail_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS geolink_plan_outbox (
                    event_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, revision INTEGER NOT NULL,
                    event_type TEXT NOT NULL, payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL, delivered_at REAL
                )
            """)

    @staticmethod
    def _serialize(plan: TeamPlan) -> str:
        for step in plan.steps:
            _reject_secret_fields(step.payload)
        data = {
            "team_id": plan.team_id, "run_id": plan.run_id,
            "steps": [{
                "step_id": s.step_id, "worker_id": s.worker_id, "task_type": s.task_type,
                "payload": s.payload, "depends_on": list(s.depends_on),
            } for s in plan.steps],
        }
        try:
            raw = json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise PlanningError("plan contains non-JSON data") from exc
        if len(raw.encode("utf-8")) > 1024 * 1024:
            raise PlanningError("plan exceeds the 1 MiB size limit")
        return raw

    @staticmethod
    def _deserialize(raw: str) -> TeamPlan:
        try:
            data = json.loads(raw)
            steps = tuple(TeamPlanStep(
                step_id=x["step_id"], worker_id=x["worker_id"], task_type=x["task_type"],
                payload=x["payload"], depends_on=tuple(x["depends_on"]),
            ) for x in data["steps"])
            return TeamPlan(data["team_id"], data["run_id"], steps)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise PlanningError("persisted plan is corrupt") from exc

    @staticmethod
    def _goal_id(value: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{1,63}", value):
            raise ValueError("goal_id must be a lowercase identifier")
        return value

    def _record_event(self, conn: sqlite3.Connection, goal_id: str, revision: int,
                      event_type: str, detail: dict[str, Any]) -> None:
        safe = json.dumps(detail, ensure_ascii=False, allow_nan=False, sort_keys=True)
        conn.execute(
            "INSERT INTO geolink_plan_events(goal_id,revision,event_type,detail_json,created_at) VALUES(?,?,?,?,?)",
            (goal_id, revision, event_type, safe, time.time()),
        )

    @_serialize_transition
    def create_goal(self, goal_id: str, objective: str, team_id: str, builder: PlanBuilder) -> dict[str, Any]:
        goal_id = self._goal_id(goal_id)
        if not isinstance(objective, str) or not objective.strip() or len(objective) > 4000:
            raise ValueError("objective must be 1-4000 characters")
        if not callable(builder):
            raise TypeError("builder must be a trusted callable")
        run_id = f"{goal_id}-r1"
        try:
            proposed = tuple(builder(objective.strip(), {"revision": 1, "previous_status": {}}))
            plan = self.manager.create_plan(team_id, run_id, proposed)
            serialized = self._serialize(plan)
        except PlanningError:
            raise
        except Exception as exc:
            raise PlanningError(
                f"initial plan rejected: {type(exc).__name__}",
                error_code=_safe_planning_error_code(exc),
            ) from None
        now = time.time()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM geolink_goals WHERE goal_id=?", (goal_id,)).fetchone():
                conn.rollback()
                raise PlanningError("goal_id already exists")
            conn.execute(
                "INSERT INTO geolink_goals VALUES(?,?,?,?,?,?)",
                (goal_id, objective.strip(), team_id, 1, now, now),
            )
            conn.execute(
                "INSERT INTO geolink_plan_revisions VALUES(?,?,?,?,?,?)",
                (goal_id, 1, run_id, serialized, "pending", now),
            )
            self._record_event(conn, goal_id, 1, "goal_created", {"step_count": len(plan.steps)})
            conn.commit()
        return self.dispatch_ready(goal_id)

    def _active(self, goal_id: str) -> tuple[dict[str, Any], TeamPlan, int]:
        with self._connect() as conn:
            goal = conn.execute("SELECT * FROM geolink_goals WHERE goal_id=?", (goal_id,)).fetchone()
            if goal is None:
                raise PlanningError("goal was not found")
            revision = int(goal["active_revision"])
            row = conn.execute(
                "SELECT plan_json FROM geolink_plan_revisions WHERE goal_id=? AND revision=?",
                (goal_id, revision),
            ).fetchone()
        if row is None:
            raise PlanningError("active plan revision is missing")
        return dict(goal), self._deserialize(row["plan_json"]), revision

    def _snapshot(self, goal_id: str, plan: TeamPlan, revision: int) -> dict[str, Any]:
        with self._connect() as conn:
            inherited = {r["step_id"] for r in conn.execute(
                "SELECT step_id FROM geolink_plan_completed WHERE goal_id=? AND revision=?",
                (goal_id, revision),
            ).fetchall()}
            mappings = conn.execute(
                "SELECT step_id,job_id FROM geolink_plan_jobs WHERE goal_id=? AND revision=?",
                (goal_id, revision),
            ).fetchall()
        states: dict[str, dict[str, Any]] = {}
        completed = set(inherited)
        for row in mappings:
            job = self.queue.get(row["job_id"])
            status = job.get("status") if job else "missing"
            states[row["step_id"]] = {"status": status, "job_id": row["job_id"]}
            if status == "completed":
                completed.add(row["step_id"])
        for step in plan.steps:
            if step.step_id in completed:
                previous = states.get(step.step_id, {})
                states[step.step_id] = {"status": "completed", **({"job_id": previous["job_id"]} if previous.get("job_id") else {})}
            elif step.step_id not in states:
                deps = set(step.depends_on)
                failed = [d for d in deps if states.get(d, {}).get("status") in {"failed", "missing", "blocked"}]
                if failed:
                    states[step.step_id] = {"status": "blocked", "blocked_by": failed}
                elif deps.issubset(completed):
                    states[step.step_id] = {"status": "pending"}
                else:
                    states[step.step_id] = {"status": "waiting"}
        statuses = [states[s.step_id]["status"] for s in plan.steps]
        if all(s == "completed" for s in statuses):
            run_status = "completed"
        elif any(s in {"failed", "missing"} for s in statuses):
            run_status = "blocked"
        elif any(s == "running" for s in statuses):
            run_status = "running"
        elif any(s == "queued" for s in statuses):
            run_status = "queued"
        else:
            run_status = "pending"
        return {"goal_id": goal_id, "revision": revision, "run_id": plan.run_id,
                "status": run_status, "steps": [
                    {"step_id": s.step_id, **states[s.step_id]} for s in plan.steps
                ]}

    @_serialize_transition
    def dispatch_ready(self, goal_id: str, *, max_parallel_steps: int = 4) -> dict[str, Any]:
        goal_id = self._goal_id(goal_id)
        if (not isinstance(max_parallel_steps, int) or isinstance(max_parallel_steps, bool)
                or not 1 <= max_parallel_steps <= 64):
            raise ValueError("max_parallel_steps must be an integer between 1 and 64")
        goal, plan, revision = self._active(goal_id)
        snapshot = self._snapshot(goal_id, plan, revision)
        completed = {x["step_id"] for x in snapshot["steps"] if x["status"] == "completed"}
        already_scheduled = {x["step_id"] for x in snapshot["steps"] if x.get("job_id")}
        active_count = sum(x["status"] in {"queued", "running"} for x in snapshot["steps"])
        available_slots = max(0, max_parallel_steps - active_count)
        scheduled = self.manager.enqueue_ready_steps(
            plan, completed_step_ids=completed,
            already_scheduled_step_ids=already_scheduled,
            max_new_steps=available_slots,
        ) if available_slots else []

        # Queue insertion is a separate idempotent transaction. Planner metadata,
        # event and outbox are committed in one fenced PostgreSQL transaction.
        states = {item["step_id"]: item["status"] for item in snapshot["steps"]}
        for item in scheduled:
            states[item["step_id"]] = item["job"].get("status", "queued")
        values = [states.get(step.step_id, "pending") for step in plan.steps]
        if values and all(value == "completed" for value in values):
            dispatch_status = "completed"
        elif any(value in {"failed", "missing", "blocked"} for value in values):
            dispatch_status = "blocked"
        elif any(value == "running" for value in values):
            dispatch_status = "running"
        elif any(value == "queued" for value in values):
            dispatch_status = "queued"
        else:
            dispatch_status = "pending"

        mappings = [
            {"step_id": item["step_id"], "job_id": item["job"]["id"]}
            for item in scheduled
        ]
        details = {
            "status": dispatch_status,
            "enqueued_count": len(scheduled),
            "step_ids": sorted(item["step_id"] for item in scheduled),
        }
        event_payload = {
            "goal_id": goal_id, "revision": revision,
            "event_type": "plan_dispatch_recorded", "status": dispatch_status,
            "jobs": sorted(mappings, key=lambda item: item["step_id"]),
            "details": details,
        }
        canonical_payload = json.dumps(
            event_payload, ensure_ascii=False, allow_nan=False,
            sort_keys=True, separators=(",", ":"),
        )
        event_id = "dispatch-" + hashlib.sha256(
            canonical_payload.encode("utf-8")
        ).hexdigest()[:48]
        now = time.time()
        with self._connect() as conn:
            for item in mappings:
                conn.execute(
                    "INSERT OR IGNORE INTO geolink_plan_jobs VALUES(?,?,?,?,?)",
                    (goal_id, revision, item["step_id"], item["job_id"], now),
                )
                existing = conn.execute(
                    "SELECT job_id FROM geolink_plan_jobs WHERE goal_id=? AND revision=? AND step_id=?",
                    (goal_id, revision, item["step_id"]),
                ).fetchone()
                if existing is None or existing["job_id"] != item["job_id"]:
                    raise PlanningError("plan step is already mapped to a different queue job")
            conn.execute(
                "UPDATE geolink_plan_revisions SET status=? WHERE goal_id=? AND revision=?",
                (dispatch_status, goal_id, revision),
            )
            conn.execute(
                "UPDATE geolink_goals SET updated_at=? WHERE goal_id=?",
                (now, goal_id),
            )
            self._record_event(
                conn, goal_id, revision, "plan_refreshed",
                {"status": dispatch_status, "enqueued_count": len(scheduled)},
            )
            conn.execute(
                "INSERT OR IGNORE INTO geolink_plan_outbox "
                "(event_id,goal_id,revision,event_type,payload_json,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (event_id, goal_id, revision, "plan_dispatch_recorded", canonical_payload, now),
            )
        return self._snapshot(goal_id, plan, revision)

    @_serialize_transition
    def replan(self, goal_id: str, builder: PlanBuilder, *, reason: str) -> dict[str, Any]:
        goal_id = self._goal_id(goal_id)
        if not callable(builder) or not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            raise ValueError("a trusted builder and concise replan reason are required")
        goal, old_plan, old_revision = self._active(goal_id)
        old_state = self._snapshot(goal_id, old_plan, old_revision)
        completed = {x["step_id"] for x in old_state["steps"] if x["status"] == "completed"}
        new_revision = old_revision + 1
        run_id = f"{goal_id}-r{new_revision}"
        state_by_id = {x["step_id"]: x for x in old_state["steps"]}
        context = {"revision": new_revision, "previous_revision": old_revision,
                   "previous_status": {x["step_id"]: x["status"] for x in old_state["steps"]},
                   "verified_completed_step_ids": sorted(completed), "replan_reason": reason.strip(),
                   "previous_steps": [
                       {"step_id": step.step_id, "worker_id": step.worker_id,
                        "task_type": step.task_type, "payload": step.payload,
                        "depends_on": list(step.depends_on),
                        "status": state_by_id.get(step.step_id, {}).get("status", "pending")}
                       for step in old_plan.steps
                   ]}
        try:
            proposed = tuple(builder(goal["objective"], context))
            plan = self.manager.create_plan(goal["team_id"], run_id, proposed)
            new_by_id = {s.step_id: s for s in plan.steps}
            old_by_id = {s.step_id: s for s in old_plan.steps}
            if not completed.issubset(new_by_id):
                raise PlanningError("replan must retain every verified completed step id")
            for step_id in completed:
                old_step, new_step = old_by_id[step_id], new_by_id[step_id]
                unchanged = (
                    old_step.worker_id, old_step.task_type, old_step.payload, old_step.depends_on
                ) == (
                    new_step.worker_id, new_step.task_type, new_step.payload, new_step.depends_on
                )
                if not unchanged and not _is_approval_route_migration_only(old_step, new_step):
                    raise PlanningError("replan cannot rewrite a verified completed step")
            serialized = self._serialize(plan)
        except Exception as exc:
            if isinstance(exc, PlanningError):
                raise
            raise PlanningError(
                f"replan rejected: {type(exc).__name__}",
                error_code=_safe_planning_error_code(exc),
            ) from None
        now = time.time()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute("SELECT active_revision FROM geolink_goals WHERE goal_id=?", (goal_id,)).fetchone()
            if current is None or int(current["active_revision"]) != old_revision:
                conn.rollback()
                raise PlanningError("goal changed concurrently; reload before replanning")
            conn.execute(
                "INSERT INTO geolink_plan_revisions VALUES(?,?,?,?,?,?)",
                (goal_id, new_revision, run_id, serialized, "pending", now),
            )
            for step_id in completed:
                conn.execute(
                    "INSERT INTO geolink_plan_completed VALUES(?,?,?,?)",
                    (goal_id, new_revision, step_id, old_revision),
                )
            conn.execute("UPDATE geolink_goals SET active_revision=?,updated_at=? WHERE goal_id=?",
                         (new_revision, now, goal_id))
            self._record_event(conn, goal_id, new_revision, "plan_replanned",
                               {"from_revision": old_revision, "reason": reason.strip(),
                                "preserved_completed_count": len(completed)})
            conn.commit()
        return self.dispatch_ready(goal_id)

    @_serialize_transition
    def advance(self, goal_id: str, builder: PlanBuilder) -> dict[str, Any]:
        """Refresh queue evidence and replan only after prior revision work is quiescent.

        A failed step does not imply that independent queued/running steps have stopped.
        Waiting for those jobs to reach terminal states prevents a new revision from
        dispatching duplicate work while the previous revision still owns active jobs.
        """
        current = self.get_goal(goal_id)
        statuses = {step["status"] for step in current["steps"]}
        if statuses.intersection({"failed", "missing"}):
            if statuses.intersection({"queued", "running"}):
                return current
            return self.replan(
                goal_id, builder,
                reason="automatic recovery after failed or missing queue job",
            )
        return self.dispatch_ready(goal_id)

    def get_goal(self, goal_id: str) -> dict[str, Any]:
        goal_id = self._goal_id(goal_id)
        goal, plan, revision = self._active(goal_id)
        snapshot = self._snapshot(goal_id, plan, revision)
        # Goal intake uses this exact-key read to recover after a crash between
        # plan persistence and queue acknowledgement. Include the immutable objective
        # so a replay cannot silently bind the same goal ID to different work.
        snapshot["objective"] = goal["objective"]
        return snapshot

    def list_goals(self, *, include_completed: bool = False, limit: int = 100) -> list[dict[str, Any]]:
        if not isinstance(include_completed, bool):
            raise ValueError("include_completed must be a boolean")
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        safe_limit = max(1, min(limit, 100))
        query = """
            SELECT g.goal_id,g.objective,g.team_id,g.active_revision,g.updated_at,r.status
            FROM geolink_goals g
            JOIN geolink_plan_revisions r
              ON r.goal_id=g.goal_id AND r.revision=g.active_revision
        """
        if not include_completed:
            query += " WHERE r.status <> 'completed'"
        query += " ORDER BY g.updated_at ASC LIMIT ?"
        with closing(self._connect()) as conn:
            rows = conn.execute(query, (safe_limit,)).fetchall()
        return [dict(row) for row in rows]

    @_serialize_transition
    def advance_all(self, builder: PlanBuilder, *, max_goals: int = 20) -> dict[str, Any]:
        """Run one bounded planning cycle across active goals; suitable for a scheduler."""
        if not callable(builder):
            raise TypeError("builder must be a trusted callable")
        if isinstance(max_goals, bool) or not isinstance(max_goals, int) or not 1 <= max_goals <= 100:
            raise ValueError("max_goals must be an integer between 1 and 100")
        goals = self.list_goals(limit=max_goals)
        outcomes = []
        for goal in goals:
            try:
                state = self.advance(goal["goal_id"], builder)
                outcomes.append({"goal_id": goal["goal_id"], "status": state["status"]})
            except Exception as exc:
                # Emit identifiers and exception classes only; never leak exception
                # text that may contain SQL, credentials, or user-provided content.
                outcomes.append({
                    "goal_id": goal["goal_id"],
                    "status": "error",
                    "error_type": type(exc).__name__,
                    "error_code": getattr(exc, "error_code", _safe_planning_error_code(exc)),
                })
        failed = [item for item in outcomes if item["status"] == "error"]
        return {
            "processed": len(outcomes),
            "completed": sum(item["status"] == "completed" for item in outcomes),
            "blocked": sum(item["status"] == "blocked" for item in outcomes),
            "errors": len(failed),
            "last_error_type": failed[-1]["error_type"] if failed else None,
            "last_error_goal_id": failed[-1]["goal_id"] if failed else None,
            "failed_goals": failed,
            "goals": outcomes,
        }

    def list_events(self, goal_id: str, limit: int = 100) -> list[dict[str, Any]]:
        goal_id = self._goal_id(goal_id)
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        safe_limit = max(1, min(limit, 500))
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT revision,event_type,detail_json,created_at FROM geolink_plan_events "
                "WHERE goal_id=? ORDER BY event_id DESC LIMIT ?", (goal_id, safe_limit)
            ).fetchall()
        return [{"revision": r["revision"], "event_type": r["event_type"],
                 "detail": json.loads(r["detail_json"]), "created_at": r["created_at"]} for r in rows]
