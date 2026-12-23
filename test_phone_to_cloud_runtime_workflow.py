from pathlib import Path


def test_phone_to_cloud_runtime_remains_manual_and_mock_only():
    workflow = Path(".github/workflows/phone-to-cloud-runtime.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert "push:\n    branches:\n      - feature/executive-management-kernel-rebased-v1\n  workflow_dispatch:" in workflow
    push_triggers = workflow.split("  workflow_dispatch:", 1)[0]
    assert "      - main" not in push_triggers
    assert 'GEOLINK_QUEUE_BACKEND: postgresql' in workflow
    assert 'GEOLINK_WORKER_PROVIDER: mock' in workflow
    assert 'GEOLINK_ALLOW_MOCK_CLOUD_TASKS: "true"' in workflow
    assert 'GEOLINK_ALLOW_PAID_CALLS: "false"' in workflow
    assert 'GEOLINK_ALLOW_FREE_CALLS: "false"' in workflow
    assert "for step in 1 2 3;" in workflow
