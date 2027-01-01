"""Persist evidence from the protected, successful workforce staging workflow."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

from postgres_workforce_staging_evidence import WORKFLOW_PATH
from workforce_worker_bindings import binding_for_proposal, worker_code_fingerprint


_EVIDENCE_FILES = ("evaluation", "security", "license", "sandbox")
_SHA = re.compile(r"^[0-9a-f]{40}$")


def _sha256_file(path: str) -> str:
    data = Path(path).read_bytes()
    if not data:
        raise ValueError("evidence report is empty")
    return hashlib.sha256(data).hexdigest()


def _junit_passed(path: str) -> bool:
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    tests = sum(int(item.attrib.get("tests", "0")) for item in suites)
    failures = sum(int(item.attrib.get("failures", "0")) for item in suites)
    errors = sum(int(item.attrib.get("errors", "0")) for item in suites)
    skipped = sum(int(item.attrib.get("skipped", "0")) for item in suites)
    return tests > 0 and failures == 0 and errors == 0 and tests > skipped


def _security_passed(pip_audit_path: str, bandit_path: str) -> bool:
    audit = json.loads(Path(pip_audit_path).read_text(encoding="utf-8"))
    bandit = json.loads(Path(bandit_path).read_text(encoding="utf-8"))
    dependencies = audit.get("dependencies", []) if isinstance(audit, dict) else []
    findings = bandit.get("results", []) if isinstance(bandit, dict) else []
    if not isinstance(dependencies, list) or not dependencies or not isinstance(findings, list):
        return False
    vulnerabilities = [
        vulnerability
        for dependency in dependencies if isinstance(dependency, dict)
        for vulnerability in dependency.get("vulns", [])
    ]
    high_findings = [
        finding for finding in findings
        if isinstance(finding, dict) and str(finding.get("issue_severity", "")).upper() == "HIGH"
    ]
    return not vulnerabilities and not high_findings


def _license_passed(path: str) -> bool:
    licenses = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(licenses, list) or not licenses:
        return False
    for package in licenses:
        if not isinstance(package, dict):
            return False
        license_name = next(
            (value for key, value in package.items() if str(key).casefold() == "license"),
            None,
        )
        if not isinstance(license_name, str) or not license_name.strip():
            return False
        if license_name.strip().casefold() in {"unknown", "n/a", "none", "license unknown"}:
            return False
    return True


def build_evidence_payloads(
    *, proposal_id: str, run_id: str, head_sha: str,
    evaluation_report: str, pip_audit_report: str, bandit_report: str,
    license_report: str, sandbox_report: str,
) -> dict[str, dict[str, Any]]:
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", proposal_id):
        raise ValueError("proposal_id is invalid")
    if not isinstance(run_id, str) or not run_id.isdigit():
        raise ValueError("run_id is invalid")
    if not isinstance(head_sha, str) or not _SHA.fullmatch(head_sha):
        raise ValueError("head_sha is invalid")
    checks = {
        "evaluation": _junit_passed(evaluation_report),
        "security": _security_passed(pip_audit_report, bandit_report),
        "license": _license_passed(license_report),
        "sandbox": _junit_passed(sandbox_report),
    }
    if not all(checks.values()):
        raise ValueError("one or more staging evidence checks did not pass")
    report_hashes = {
        "evaluation": _sha256_file(evaluation_report),
        "security": hashlib.sha256(
            (_sha256_file(pip_audit_report) + _sha256_file(bandit_report)).encode()
        ).hexdigest(),
        "license": _sha256_file(license_report),
        "sandbox": _sha256_file(sandbox_report),
    }
    return {
        kind: {
            "proposal_id": proposal_id,
            "evidence_type": kind,
            "run_id": run_id,
            "head_sha": head_sha,
            "workflow_path": WORKFLOW_PATH,
            "passed": True,
            "verified": True,
            "report_sha256": report_hashes[kind],
        }
        for kind in _EVIDENCE_FILES
    }


def persist_evidence(database_url: str, payloads: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    raw = database_url.strip()
    if raw.startswith("postgres://"):
        raw = raw.replace("postgres://", "postgresql+psycopg://", 1)
    elif raw.startswith("postgresql://"):
        raw = raw.replace("postgresql://", "postgresql+psycopg://", 1)
    if not raw.startswith("postgresql+psycopg://"):
        raise ValueError("GEOLINK_DATABASE_URL must use PostgreSQL")
    engine = create_engine(raw, pool_pre_ping=True, pool_timeout=5,
                           connect_args={"connect_timeout": 5}, future=True)
    stored = []
    try:
        with engine.begin() as connection:
            for kind in _EVIDENCE_FILES:
                payload = payloads[kind]
                canonical = json.dumps(payload, ensure_ascii=False, allow_nan=False,
                                       sort_keys=True, separators=(",", ":"))
                digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
                values = {
                    **payload,
                    "evidence_sha256": digest,
                    "evidence_json": canonical,
                }
                connection.execute(text("""
                    INSERT INTO geolink_workforce_staging_evidence
                        (proposal_id,evidence_type,run_id,head_sha,workflow_path,
                         passed,verified,evidence_sha256,evidence_json)
                    VALUES (:proposal_id,:evidence_type,:run_id,:head_sha,:workflow_path,
                            :passed,:verified,:evidence_sha256,:evidence_json)
                    ON CONFLICT (proposal_id,evidence_type,run_id) DO NOTHING
                """), values)
                row = connection.execute(text("""
                    SELECT head_sha,workflow_path,passed,verified,evidence_sha256,evidence_json
                    FROM geolink_workforce_staging_evidence
                    WHERE proposal_id=:proposal_id AND evidence_type=:evidence_type AND run_id=:run_id
                """), values).mappings().one()
                raw_stored_json = row["evidence_json"]
                stored_canonical = (
                    json.dumps(raw_stored_json, ensure_ascii=False, allow_nan=False,
                               sort_keys=True, separators=(",", ":"))
                    if isinstance(raw_stored_json, dict) else raw_stored_json
                )
                if (row["head_sha"] != values["head_sha"]
                        or row["workflow_path"] != values["workflow_path"]
                        or row["passed"] is not True or row["verified"] is not True
                        or row["evidence_sha256"] != digest or stored_canonical != canonical):
                    raise ValueError("staging evidence identity was reused with different content")
                stored.append({"evidence_type": kind, "evidence_sha256": digest, "stored": True})
    finally:
        engine.dispose()
    return stored


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--proposal-id", required=True)
    parser.add_argument("--evaluation-report", required=True)
    parser.add_argument("--pip-audit-report", required=True)
    parser.add_argument("--bandit-report", required=True)
    parser.add_argument("--license-report", required=True)
    parser.add_argument("--sandbox-report", required=True)
    parser.add_argument("--manifest-path", default="workforce-staging-manifest.json")
    args = parser.parse_args(argv)
    env = os.environ
    if (env.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or env.get("GITHUB_REF") != "refs/heads/main"
            or env.get("GITHUB_WORKFLOW") != "GeoLink Workforce Staging Evidence"
            or env.get("GITHUB_RUN_ATTEMPT") != "1"
            or not env.get("GITHUB_REPOSITORY")):
        raise SystemExit("staging evidence may only be recorded by the first main-branch manual workflow run")
    binding = binding_for_proposal(
        args.proposal_id,
        code_fingerprint=worker_code_fingerprint(),
    )
    if binding is None:
        raise SystemExit(
            "proposal_id is not present in the code-reviewed workforce-to-skill binding registry"
        )
    payloads = build_evidence_payloads(
        proposal_id=args.proposal_id,
        run_id=env.get("GITHUB_RUN_ID", ""),
        head_sha=env.get("GITHUB_SHA", ""),
        evaluation_report=args.evaluation_report,
        pip_audit_report=args.pip_audit_report,
        bandit_report=args.bandit_report,
        license_report=args.license_report,
        sandbox_report=args.sandbox_report,
    )
    result = persist_evidence(env.get("GEOLINK_DATABASE_URL", ""), payloads)
    evidence_hashes = {
        item["evidence_type"]: item["evidence_sha256"] for item in result
    }
    manifest = {
        "proposal_id": args.proposal_id,
        "worker_id": binding.worker_id,
        "base_worker_id": binding.base_worker_id,
        "worker_code_fingerprint": binding.worker_code_fingerprint,
        "skill_id": binding.skill_id,
        "run_id": env["GITHUB_RUN_ID"],
        "head_sha": env["GITHUB_SHA"],
        "workflow_path": WORKFLOW_PATH,
        "report_sha256": {
            "evaluation": _sha256_file(args.evaluation_report),
            "sandbox": _sha256_file(args.sandbox_report),
            "security": hashlib.sha256(
                (_sha256_file(args.pip_audit_report) + _sha256_file(args.bandit_report)).encode()
            ).hexdigest(),
            "license": _sha256_file(args.license_report),
        },
        "evidence_sha256": evidence_hashes,
    }
    Path(args.manifest_path).write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )
    print(json.dumps({
        **manifest,
        "evidence": result,
        "worker_activation": False,
        "provider_calls": False,
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
