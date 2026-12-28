"""Long-running planning loop for a GeoLink control-plane process.

SQLite remains a single-host metadata backend. PostgreSQL mode requires the
ContinuousPlanningEngine and PostgreSQLTaskQueue to share one database; its fenced
planner lease serializes state transitions and permits safe ownership handoff.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable


class PlanningService:
    def __init__(
        self,
        engine: Any,
        builder: Callable[[str, dict[str, Any]], Any],
        *,
        interval_seconds: float = 10.0,
        max_goals_per_cycle: int = 20,
        before_cycle: Callable[[], Any] | None = None,
    ) -> None:
        if not callable(getattr(engine, "advance_all", None)):
            raise TypeError("engine must expose advance_all")
        if not callable(builder):
            raise TypeError("builder must be a trusted callable")
        if (isinstance(interval_seconds, bool)
                or not isinstance(interval_seconds, (int, float))
                or not 1.0 <= float(interval_seconds) <= 3600.0):
            raise ValueError("interval_seconds must be between 1 and 3600")
        if (isinstance(max_goals_per_cycle, bool)
                or not isinstance(max_goals_per_cycle, int)
                or not 1 <= max_goals_per_cycle <= 100):
            raise ValueError("max_goals_per_cycle must be between 1 and 100")
        self.engine = engine
        self.builder = builder
        self.interval_seconds = float(interval_seconds)
        self.max_goals_per_cycle = max_goals_per_cycle
        if before_cycle is not None and not callable(before_cycle):
            raise TypeError("before_cycle must be callable or None")
        self.before_cycle = before_cycle
        self._stop_event = threading.Event()

    def request_stop(self) -> None:
        """Request graceful shutdown after the current bounded cycle."""
        self._stop_event.set()

    def close(self) -> None:
        """Close the planning engine after its loop has stopped."""
        close = getattr(self.engine, "close", None)
        if callable(close):
            close()

    def run_forever(self, *, max_cycles: int | None = None) -> dict[str, Any]:
        if max_cycles is not None and (
            isinstance(max_cycles, bool) or not isinstance(max_cycles, int) or max_cycles < 1
        ):
            raise ValueError("max_cycles must be a positive integer or None")
        cycles = processed = completed = blocked = errors = 0
        intake_errors = planning_errors = 0
        last_error_stage: str | None = None
        last_error_type: str | None = None
        last_error_at: float | None = None
        last_error_goal_id: str | None = None
        failed_goals: list[dict[str, str]] = []
        last_cycle_goal_status_counts = {status: 0 for status in ('pending', 'queued', 'running', 'completed', 'blocked', 'error', 'unknown')}
        self._stop_event.clear()
        while not self._stop_event.is_set():
            if self.before_cycle is not None:
                try:
                    self.before_cycle()
                except Exception as exc:
                    errors += 1
                    intake_errors += 1
                    last_error_stage = "intake"
                    last_error_type = type(exc).__name__
                    last_error_at = time.time()
            try:
                outcome = self.engine.advance_all(
                    self.builder, max_goals=self.max_goals_per_cycle
                )
                cycles += 1
                status_counts = {
                    status: 0 for status in ("pending", "queued", "running", "completed", "blocked", "error", "unknown")
                }
                reported_goals = outcome.get("goals")
                if isinstance(reported_goals, list):
                    for goal in reported_goals:
                        if not isinstance(goal, dict):
                            continue
                        goal_status = goal.get("status")
                        if not isinstance(goal_status, str) or goal_status not in status_counts:
                            goal_status = "unknown"
                        status_counts[goal_status] += 1
                last_cycle_goal_status_counts = status_counts
                processed += int(outcome.get("processed", 0))
                completed += int(outcome.get("completed", 0))
                blocked += int(outcome.get("blocked", 0))
                reported_errors = int(outcome.get("errors", 0))
                errors += reported_errors
                if reported_errors:
                    planning_errors += reported_errors
                    last_error_stage = "planning"
                    reported_type = outcome.get("last_error_type")
                    last_error_type = (
                        reported_type if isinstance(reported_type, str) and reported_type
                        else "PlanningEngineReportedError"
                    )
                    last_error_goal_id = outcome.get("last_error_goal_id")
                    if isinstance(last_error_goal_id, str) and last_error_goal_id:
                        last_error_goal_id = last_error_goal_id[:120]
                    else:
                        last_error_goal_id = None
                    reported_failed = outcome.get("failed_goals")
                    if isinstance(reported_failed, list):
                        for item in reported_failed:
                            if not isinstance(item, dict) or item.get("status") != "error":
                                continue
                            goal_id = item.get("goal_id")
                            if not isinstance(goal_id, str) or not goal_id:
                                continue
                            error_type = item.get("error_type")
                            if not isinstance(error_type, str) or not error_type:
                                error_type = "PlanningEngineReportedError"
                            failed_item = {
                                "goal_id": goal_id[:120],
                                "status": "error",
                                "error_type": error_type[:80],
                            }
                            error_code = item.get("error_code")
                            if isinstance(error_code, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", error_code):
                                failed_item["error_code"] = error_code
                            failed_goals.append(failed_item)
                        if len(failed_goals) > 100:
                            del failed_goals[:-100]
                    last_error_at = time.time()
            except Exception as exc:
                cycles += 1
                errors += 1
                planning_errors += 1
                last_error_stage = "planning"
                last_error_type = type(exc).__name__
                last_error_at = time.time()
            if max_cycles is not None and cycles >= max_cycles:
                break
            self._stop_event.wait(self.interval_seconds)
        return {
            "status": "stopped",
            "cycles": cycles,
            "processed_goals": processed,
            "completed_goals": completed,
            "blocked_goals": blocked,
            "errors": errors,
            "intake_errors": intake_errors,
            "planning_errors": planning_errors,
            "last_error_stage": last_error_stage,
            "last_error_type": last_error_type,
            "last_error_goal_id": last_error_goal_id,
            "failed_goals": failed_goals,
            "goal_status_counts": last_cycle_goal_status_counts,
            "last_error_at": last_error_at,
        }
