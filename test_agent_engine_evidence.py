from __future__ import annotations

from agent_engine import GeoLinkAgentEngine


def _engine():
    engine = GeoLinkAgentEngine.__new__(GeoLinkAgentEngine)
    from agent_evaluation import AgentEvaluationLedger
    engine.evaluation_ledger = AgentEvaluationLedger()
    return engine


def _run(sha: str, conclusion: str = "success"):
    return {
        "id": 12345,
        "name": "GeoLink AI - Baseline CI",
        "head_sha": sha,
        "status": "completed",
        "conclusion": conclusion,
        "html_url": "https://github.com/abdallhfares236-dotcom/geolink-ai3/actions/runs/12345",
        "repository": {"full_name": "abdallhfares236-dotcom/geolink-ai3"},
    }


def test_agent_engine_records_only_exact_successful_github_run():
    engine = _engine()
    sha = "a" * 40
    result = engine.record_verified_github_run(
        "coder", _run(sha),
        expected_repository="abdallhfares236-dotcom/geolink-ai3",
        expected_commit_sha=sha,
    )
    assert result["recorded"] is True
    assert result["verified"] is True
    assert result["evaluation"]["verified_samples"] == 1
    assert result["evaluation"]["verified_test_records"] == 1


def test_agent_engine_records_failed_ci_as_verified_negative_evidence_and_rejects_wrong_sha():
    engine = _engine()
    sha = "b" * 40
    failed = engine.record_verified_github_run(
        "tester", _run(sha, "failure"),
        expected_repository="abdallhfares236-dotcom/geolink-ai3",
        expected_commit_sha=sha,
    )
    mismatched = engine.record_verified_github_run(
        "tester", _run("c" * 40),
        expected_repository="abdallhfares236-dotcom/geolink-ai3",
        expected_commit_sha=sha,
    )
    assert failed["recorded"] is True
    assert failed["verified"] is True
    assert failed["passed"] is False
    assert mismatched["recorded"] is False
    report = engine.evaluation_ledger.report("tester")
    assert report["verified_samples"] == 1
    assert report["failures"] == 1
    assert report["failed_test_records"] == 1


def test_verified_ci_evidence_is_idempotent():
    engine = _engine()
    sha = "d" * 40
    args = dict(
        agent_id="researcher", run=_run(sha),
        expected_repository="abdallhfares236-dotcom/geolink-ai3",
        expected_commit_sha=sha,
    )
    first = engine.record_verified_github_run(**args)
    second = engine.record_verified_github_run(**args)
    assert first["record_id"] == second["record_id"]
    assert second["evaluation"]["verified_samples"] == 1

def test_agent_engine_rejects_unrelated_successful_workflow():
    engine = _engine()
    sha = "e" * 40
    run = _run(sha)
    run["name"] = "GeoLink Cloud Evolution"
    result = engine.record_verified_github_run(
        "coder", run,
        expected_repository="abdallhfares236-dotcom/geolink-ai3",
        expected_commit_sha=sha,
    )
    assert result["recorded"] is False
    assert result["reason"] == "unsupported_workflow"
