import json

import pytest

from institutional_audit_runner import build_report


def observed_snapshot():
    return {
        "queue": {"observed": True, "failed_tasks": 0, "expired_leases": 0, "stale_owner_writes": 0},
        "workers": {"observed": True, "expired_presence_leases": 0, "fencing_rejections": 0},
        "approvals": {"observed": True},
        "budgets": {"observed": True},
        "workflows": {"observed": True, "failed_runs": 0},
    }


def test_complete_clean_snapshot_is_explicitly_observed():
    report = build_report(observed_snapshot())
    assert report["status"] == "observed_no_findings"
    assert report["finding_count"] == 0
    assert report["safety"]["read_only"] is True
    assert report["safety"]["auto_remediation"] is False


def test_missing_telemetry_is_a_finding_not_a_healthy_result():
    report = build_report({"queue": {"observed": True, "failed_tasks": 0,
                                     "expired_leases": 0, "stale_owner_writes": 0}})
    codes = {item["code"] for item in report["findings"]}
    assert "telemetry_missing_workers" in codes
    assert "telemetry_missing_approvals" in codes
    assert "telemetry_missing_budgets" in codes
    assert "telemetry_missing_workflows" in codes
    assert report["status"] == "attention_required"


def test_nonzero_risk_metrics_are_classified_with_evidence():
    snapshot = observed_snapshot()
    snapshot["queue"]["stale_owner_writes"] = 1
    snapshot["workers"]["expired_presence_leases"] = 2
    snapshot["workflows"]["failed_runs"] = 3
    report = build_report(snapshot)
    by_code = {item["code"]: item for item in report["findings"]}
    assert by_code["queue_stale_owner_writes"]["severity"] == "critical"
    assert by_code["workers_expired_presence_leases"]["confidence"] == "high"
    assert by_code["workflow_failures"]["evidence"] == "workflows.failed_runs=3"
    assert all(item["mutation"] == "none" for item in report["findings"])


@pytest.mark.parametrize("bad", [-1, True, "0", None])
def test_invalid_metrics_fail_closed(bad):
    snapshot = observed_snapshot()
    snapshot["queue"]["failed_tasks"] = bad
    report = build_report(snapshot)
    assert any(item["code"] == "invalid_queue_metric_failed_tasks"
               for item in report["findings"])


def test_malformed_snapshot_is_rejected():
    with pytest.raises(TypeError):
        build_report([])


def test_no_auto_repair_or_secret_capability_is_exposed():
    report = build_report(observed_snapshot())
    assert report["safety"] == {
        "read_only": True, "auto_remediation": False, "secrets_access": False,
        "paid_calls": False, "production_mutation": False,
        "missing_telemetry_is_healthy": False,
    }
