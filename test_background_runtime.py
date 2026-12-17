import threading
import time

import pytest

from background_runtime import BackgroundRuntime, BackgroundRuntimeError


class LoopService:
    def __init__(self, *, fail=False):
        self.stop_event = threading.Event()
        self.started = threading.Event()
        self.fail = fail
        self.closed = 0

    def run_forever(self):
        self.started.set()
        if self.fail:
            raise RuntimeError("private-token-must-not-leak")
        while not self.stop_event.wait(0.01):
            pass
        return {"status": "stopped", "cycles": 1}

    def request_stop(self):
        self.stop_event.set()

    def close(self):
        self.closed += 1


def test_supervisor_runs_planner_and_worker_concurrently_and_stops_cleanly():
    worker = LoopService()
    planner = LoopService()
    runtime = BackgroundRuntime(worker, planner, join_timeout_seconds=2)
    result_holder = {}
    runner = threading.Thread(target=lambda: result_holder.setdefault("result", runtime.run_forever()))
    runner.start()

    assert worker.started.wait(1)
    assert planner.started.wait(1)
    assert runtime.health_snapshot()["status"] == "running"

    runtime.request_stop()
    runner.join(2)

    assert not runner.is_alive()
    assert result_holder["result"]["status"] == "stopped"
    assert result_holder["result"]["components"]["worker"]["result"]["status"] == "stopped"
    assert worker.closed == 1


def test_unexpected_component_failure_stops_the_other_component_without_leaking_error_text():
    worker = LoopService()
    planner = LoopService(fail=True)
    runtime = BackgroundRuntime(worker, planner, join_timeout_seconds=2)

    result = runtime.run_forever()

    assert result["status"] == "failed"
    assert result["components"]["planner"]["error_type"] == "RuntimeError"
    assert "private-token" not in str(result)
    assert worker.stop_event.is_set()
    assert worker.closed == 1


def test_runtime_cannot_be_restarted_or_stopped_before_start():
    runtime = BackgroundRuntime(LoopService(), LoopService())
    with pytest.raises(BackgroundRuntimeError):
        runtime.request_stop()
    runtime.request_stop = lambda: None
    # Use a component that exits only after it is asked to stop.
    runtime.worker_service.request_stop()
    runtime.planning_service.request_stop()
    result = runtime.run_forever()
    assert result["status"] in {"failed", "stopped"}
    with pytest.raises(BackgroundRuntimeError):
        runtime.run_forever()


@pytest.mark.parametrize("timeout", [0, 0.01, 601, True, "2"])
def test_rejects_invalid_join_timeout(timeout):
    with pytest.raises(ValueError):
        BackgroundRuntime(LoopService(), LoopService(), join_timeout_seconds=timeout)
