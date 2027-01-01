import hashlib
import json
from pathlib import Path

import pytest

from scripts.record_workforce_staging_evidence import (
    _junit_passed,
    _license_passed,
    _security_passed,
    build_evidence_payloads,
)


def test_junit_report_requires_real_passing_tests(tmp_path):
    report = tmp_path / "junit.xml"
    report.write_text('<testsuite tests="3" failures="0" errors="0" skipped="0"/>')
    assert _junit_passed(str(report))
    report.write_text('<testsuite tests="3" failures="1" errors="0" skipped="0"/>')
    assert not _junit_passed(str(report))
    report.write_text('<testsuite tests="0" failures="0" errors="0" skipped="0"/>')
    assert not _junit_passed(str(report))


def test_license_report_fails_closed_for_unknown_metadata(tmp_path):
    report = tmp_path / "licenses.json"
    report.write_text(json.dumps([{"Name": "safe", "License": "MIT"}]))
    assert _license_passed(str(report))
    report.write_text(json.dumps([{"Name": "unknown", "License": "UNKNOWN"}]))
    assert not _license_passed(str(report))


def test_security_report_requires_no_dependency_vulnerabilities_or_high_bandit_findings(tmp_path):
    audit = tmp_path / "audit.json"
    bandit = tmp_path / "bandit.json"
    audit.write_text(json.dumps({"dependencies": [{"name": "x", "vulns": []}]}))
    bandit.write_text(json.dumps({"results": []}))
    assert _security_passed(str(audit), str(bandit))
    audit.write_text(json.dumps({"dependencies": [{"name": "x", "vulns": [{"id": "CVE-1"}]}]}))
    assert not _security_passed(str(audit), str(bandit))


def test_evidence_payloads_bind_four_reports_to_exact_proposal_run_and_sha(tmp_path):
    evaluation = tmp_path / "evaluation.xml"
    sandbox = tmp_path / "sandbox.xml"
    audit = tmp_path / "audit.json"
    bandit = tmp_path / "bandit.json"
    licenses = tmp_path / "licenses.json"
    evaluation.write_text('<testsuite tests="8" failures="0" errors="0"/>')
    sandbox.write_text('<testsuite tests="4" failures="0" errors="0"/>')
    audit.write_text(json.dumps({"dependencies": [{"name": "x", "vulns": []}]}))
    bandit.write_text(json.dumps({"results": []}))
    licenses.write_text(json.dumps([{"Name": "safe", "License": "MIT"}]))

    payloads = build_evidence_payloads(
        proposal_id="proposal-1", run_id="123456", head_sha="a" * 40,
        evaluation_report=str(evaluation), pip_audit_report=str(audit),
        bandit_report=str(bandit), license_report=str(licenses),
        sandbox_report=str(sandbox),
    )
    assert set(payloads) == {"evaluation", "security", "license", "sandbox"}
    assert all(item["passed"] and item["verified"] for item in payloads.values())
    assert all(item["head_sha"] == "a" * 40 for item in payloads.values())
    assert all(len(item["report_sha256"]) == 64 for item in payloads.values())
