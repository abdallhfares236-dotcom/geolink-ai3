"""Long-running planning loop for a GeoLink control-plane process.

SQLite remains a single-host metadata backend. PostgreSQL mode requires the
ContinuousPlanningEngine and PostgreSQLTaskQueue to share one database; its fenced
planner lease serializes state transitions and permits safe ownership handoff.
"""
from __future__ import annotations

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
        self._stop_event.clear()
        while not self._stop_event.is_set():
            if self.before_cycle is not None:
                try:
                    self.before_cycle()
                except Exception:
                    errors += 1
            try:
                outcome = self.engine.advance_all(
                    self.builder, max_goals=self.max_goals_per_cycle
                )
                cycles += 1
                processed += int(outcome.get("processed", 0))
                completed += int(outcome.get("completed", 0))
                blocked += int(outcome.get("blocked", 0))
                errors += int(outcome.get("errors", 0))
            except Exception:
                cycles += 1
                errors += 1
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
        }
