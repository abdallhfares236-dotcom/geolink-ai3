from pathlib import Path

import pytest

from institutional_control_plane import (
    ControlPlaneError,
    build_control_plane,
    render_markdown,
)


ROOT = Path(__file__).resolve().parents[1]


def test_control_plane_builds_complete_portfolio_snapshot():
    report = build_control_plane(ROOT)
    assert report["schema_version"] == 1
    assert report["source_validation"] == {
        "architecture_registry_valid": True,
        "traceability_inventory_valid": True,
    }
    assert report["portfolio"]["system_count"] == 20
    assert report["portfolio"]["maturity_counts"] == {"designed": 20}
    assert report["portfolio"]["inventory_counts"] == {"gap": 3, "mapped": 17}
    assert report["portfolio"]["priority_counts"] == {
        "P0": 5, "P1": 4, "P2": 4, "P3": 7
    }
    assert report["portfolio"]["p0_systems_below_tested"] == 5
    assert len(report["systems"]) == 20


def test_control_plane_prioritizes_p0_before_lower_priorities():
    report = build_control_plane(ROOT)
    priorities = [item["priority"] for item in report["systems"]]
    assert priorities == sorted(priorities, key={"P0": 0, "P1": 1, "P2": 2, "P3": 3}.get)


def test_dependency_blockers_are_explicit_and_not_hidden():
    report = build_control_plane(ROOT)
    long_running = next(item for item in report["systems"] if item["id"] == "long_running_execution")
    assert len(long_running["dependency_blockers"]) == 4
    assert all("maturity below tested" in item["reason"] for item in long_running["dependency_blockers"])


def test_action_queue_includes_p0_p1_and_explicit_gaps():
    report = build_control_plane(ROOT)
    queued = {item["system"] for item in report["action_queue"]}
    assert {"core_engineering", "tool_integration", "long_running_execution"} <= queued
    assert {"multimodal", "robotics", "agi_future"} <= queued


def test_control_plane_does_not_promote_capability_maturity():
    report = build_control_plane(ROOT)
    assert {item["maturity"] for item in report["systems"]} == {"designed"}


def test_markdown_report_is_useful_and_contains_safeguards():
    markdown = render_markdown(build_control_plane(ROOT))
    assert "# Institutional Control Plane Snapshot" in markdown
    assert "P0 systems below tested" in markdown
    assert "No tasks are dispatched" in markdown
    assert "long_running_execution" in markdown


def test_invalid_repository_root_fails_closed(tmp_path):
    with pytest.raises(ControlPlaneError):
        build_control_plane(tmp_path)
