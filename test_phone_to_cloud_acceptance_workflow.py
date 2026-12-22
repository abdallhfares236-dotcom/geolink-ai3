from pathlib import Path


def test_phone_to_cloud_manual_workflow_explicitly_allows_only_its_mock_worker():
    workflow = Path(".github/workflows/phone-to-cloud-runtime.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert 'GEOLINK_WORKER_PROVIDER: mock' in workflow
    assert 'GEOLINK_ALLOW_MOCK_CLOUD_TASKS: "true"' in workflow
    assert 'GEOLINK_ALLOW_PAID_CALLS: "false"' in workflow
    assert 'GEOLINK_ALLOW_FREE_CALLS: "false"' in workflow


def test_automatic_phone_to_cloud_acceptance_is_separate_bounded_and_unique():
    workflow = Path(".github/workflows/phone-to-cloud-acceptance.yml").read_text(encoding="utf-8")
    assert "push:" in workflow and "      - main" in workflow
    assert "GOAL_ID: geolink-smoke-${{ github.run_id }}" in workflow
    assert 'GEOLINK_QUEUE_BACKEND: postgresql' in workflow
    assert 'GEOLINK_ALLOW_MOCK_CLOUD_TASKS: "true"' in workflow
    assert 'GEOLINK_ALLOW_PAID_CALLS: "false"' in workflow
    assert 'GEOLINK_ALLOW_FREE_CALLS: "false"' in workflow
    assert "timeout-minutes: 12" in workflow
    assert "Require the persisted goal to be completed" in workflow

def test_acceptance_branch_runs_both_baseline_and_cloud_evolution_on_push():
    baseline = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    evolution = Path(".github/workflows/cloud-evolution.yml").read_text(encoding="utf-8")
    branch = "ops/phone-cloud-acceptance-workflow-v2"
    assert branch in baseline
    assert branch in evolution
