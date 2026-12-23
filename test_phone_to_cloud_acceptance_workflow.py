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
    assert "pull_request:" in workflow
    assert "github.event_name == 'pull_request' || github.ref == 'refs/heads/main'" in workflow
    assert "GOAL_ID: geolink-smoke-${{ github.run_id }}" in workflow
    assert 'GEOLINK_QUEUE_BACKEND: postgresql' in workflow
    assert 'GEOLINK_ALLOW_MOCK_CLOUD_TASKS: "true"' in workflow
    assert 'GEOLINK_ALLOW_PAID_CALLS: "false"' in workflow
    assert 'GEOLINK_ALLOW_FREE_CALLS: "false"' in workflow
    assert "timeout-minutes: 12" in workflow
    assert "Require the persisted goal to be completed" in workflow



def test_phone_to_cloud_workflows_use_supported_job_level_workspace_context():
    runtime = Path(".github/workflows/phone-to-cloud-runtime.yml").read_text(encoding="utf-8")
    acceptance = Path(".github/workflows/phone-to-cloud-acceptance.yml").read_text(encoding="utf-8")
    for workflow in (runtime, acceptance):
        assert "GEOLINK_USAGE_DB_PATH: ${{ github.workspace }}/geolink-usage.sqlite3" in workflow
        assert "GEOLINK_USAGE_DB_PATH: ${{ runner.temp }}" not in workflow
