import pytest

from scripts.finalize_workforce_staging_evaluation import _candidate_test_cases


def test_candidate_testcase_extractor_keeps_only_trusted_worker_runtime_modules(tmp_path):
    report = tmp_path / "evaluation.xml"
    report.write_text(
        """<testsuite tests="4" failures="0" errors="0" skipped="1">
        <testcase classname="test_worker_service.TestWorkerService" name="routes_skill"/>
        <testcase classname="test_workforce_worker_bindings" name="binds_proposal"/>
        <testcase classname="test_unrelated_module" name="not_candidate"/>
        <testcase classname="test_worker_runtime.TestWorker" name="skipped">
          <skipped/>
        </testcase>
        </testsuite>""",
        encoding="utf-8",
    )
    assert _candidate_test_cases(report) == [
        "test_worker_service.TestWorkerService::routes_skill",
        "test_workforce_worker_bindings::binds_proposal",
    ]


def test_candidate_testcase_extractor_rejects_any_candidate_failure(tmp_path):
    report = tmp_path / "evaluation.xml"
    report.write_text(
        """<testsuite tests="1" failures="1" errors="0">
        <testcase classname="test_worker_service.TestWorkerService" name="routes_skill">
          <failure message="failed"/>
        </testcase>
        </testsuite>""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="candidate test failed"):
        _candidate_test_cases(report)


def test_finalizer_workflow_waits_for_completed_main_staging_run_and_downloads_its_artifact():
    from pathlib import Path

    workflow = Path(
        ".github/workflows/workforce-staging-evaluation-finalizer.yml"
    ).read_text(encoding="utf-8")
    assert 'workflows: ["GeoLink Workforce Staging Evidence"]' in workflow
    assert "github.event.workflow_run.conclusion == 'success'" in workflow
    assert "github.event.workflow_run.head_branch == 'main'" in workflow
    assert "github.event.workflow_run.event == 'workflow_dispatch'" in workflow
    assert "actions: read" in workflow
    assert "actions/download-artifact@v4" in workflow
    assert "ref: ${{ github.event.workflow_run.head_sha }}" in workflow
    assert "run-id: ${{ github.event.workflow_run.id }}" in workflow
    assert "scripts.finalize_workforce_staging_evaluation" in workflow
    finalizer = Path("scripts/finalize_workforce_staging_evaluation.py").read_text(encoding="utf-8")
    assert "worker_code_fingerprint" in finalizer
    assert "evidence_hashes" in finalizer
