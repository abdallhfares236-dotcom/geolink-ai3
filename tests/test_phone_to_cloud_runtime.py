"""End-to-end acceptance test for the phone-triggered PostgreSQL runtime.

Runs the same planner/worker CLI sequence as the GitHub Actions workflow against
the isolated PostgreSQL service provisioned by CI. No external model calls occur.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest


DATABASE_URL = os.getenv("GEOLINK_TEST_POSTGRES_URL", "").strip()
pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="requires the PostgreSQL integration database configured by CI",
)


def _run(module: str, *args: str, env: dict[str, str]) -> str:
    completed = subprocess.run(
        [sys.executable, "-m", module, *args],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=45,
    )
    assert completed.returncode == 0, (
        f"{module} exited {completed.returncode}\n"
        f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
    )
    return completed.stdout


def test_phone_cloud_cli_completes_three_step_postgres_goal(tmp_path: Path) -> None:
    goal_id = "phone-cloud-" + uuid.uuid4().hex[:16]
    env = os.environ.copy()
    env.update(
        {
            "GEOLINK_QUEUE_BACKEND": "postgresql",
            "GEOLINK_DATABASE_URL": DATABASE_URL,
            "GEOLINK_WORKER_PROVIDER": "mock",
            "GEOLINK_ALLOW_PAID_CALLS": "false",
            "GEOLINK_ALLOW_FREE_CALLS": "false",
            "GEOLINK_WORKER_ID": "phone-cloud-test-worker",
            "GEOLINK_USAGE_DB_PATH": str(tmp_path / "usage.sqlite3"),
        }
    )
    objective = "Verify bounded three-step cloud task orchestration"
    steps = (
        "Validate the PostgreSQL-backed goal submission",
        "Execute the first worker task and advance the plan",
        "Execute the final worker task and verify completion",
    )

    create_args = ["create-goal", "--goal-id", goal_id, "--objective", objective]
    for step in steps:
        create_args.extend(["--step", step])
    created = _run("cloud_planner_service", *create_args, env=env)
    assert json.loads(created)

    # Each worker consumes one ready task; one planner cycle then releases the
    # next dependency only after the prior task has been persisted as completed.
    for _ in steps:
        worker_output = _run(
            "worker_service",
            "--max-tasks",
            "1",
            "--max-runtime-seconds",
            "10",
            env=env,
        )
        assert "completed=1" in worker_output
        _run("cloud_planner_service", "run", "--max-cycles", "1", env=env)

    status_output = _run(
        "cloud_planner_service",
        "status",
        "--include-completed",
        env=env,
    )
    payload = json.loads(status_output)
    goals = payload if isinstance(payload, list) else payload.get("goals", [])
    goal = next((item for item in goals if item.get("goal_id") == goal_id), None)
    assert goal is not None, status_output
    assert goal.get("status") == "completed", status_output
