from pathlib import Path


def test_phone_to_cloud_acceptance_runs_on_main_push_and_manual_dispatch():
    workflow = Path(".github/workflows/phone-to-cloud-runtime.yml").read_text(encoding="utf-8")
    assert "push:" in workflow
    assert "      - main" in workflow
    assert "workflow_dispatch:" in workflow
    assert "format('geolink-smoke-{0}', github.run_id)" in workflow


def test_phone_to_cloud_acceptance_is_bounded_and_mock_only():
    workflow = Path(".github/workflows/phone-to-cloud-runtime.yml").read_text(encoding="utf-8")
    assert "timeout-minutes: 12" in workflow
    assert 'GEOLINK_QUEUE_BACKEND: postgresql' in workflow
    assert 'GEOLINK_WORKER_PROVIDER: mock' in workflow
    assert 'GEOLINK_ALLOW_PAID_CALLS: "false"' in workflow
    assert 'GEOLINK_ALLOW_FREE_CALLS: "false"' in workflow
    assert "for step in 1 2 3;" in workflow
    assert 'match.get("status") != "completed"' in workflow
