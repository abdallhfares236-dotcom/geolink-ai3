"""Finalize proposal-bound staging evaluation after the source run has completed."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text

from postgres_agent_evaluation_ledger import PostgreSQLEvaluationLedger
from postgres_workforce_staging_evidence import (
    PostgreSQLWorkforceStagingEvidenceVerifier,
    WORKFLOW_PATH,
)
from workforce_worker_bindings import binding_for_proposal, worker_code_fingerprint


_CANDIDATE_TEST_MODULES = (
    "test_agent_capability_framework",
    "test_workforce_worker_bindings",
    "test_workforce_runtime_gate",
    "test_postgres_workforce_readiness_adapters",
    "test_worker_service",
    "test_worker_runtime",
    "test_sandbox_runtime",
    "test_postgres_worker_presence",
)


def _sha256_file(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _candidate_test_cases(path: str | Path) -> list[str]:
    root = ET.parse(path).getroot()
    cases: list[str] = []
    for case in root.iter("testcase"):
        classname = str(case.attrib.get("classname", ""))
        name = str(case.attrib.get("name", ""))
        if not any(module in classname for module in _CANDIDATE_TEST_MODULES):
            continue
        if case.find("failure") is not None or case.find("error") is not None:
            raise ValueError(f"candidate test failed: {classname}::{name}")
        if case.find("skipped") is not None:
            continue
        if not classname or not name:
            raise ValueError("candidate test case is missing a stable identity")
        cases.append(f"{classname}::{name}")
    return sorted(set(cases))


def _canonical_hash(value: dict[str, Any]) -> str:
    canonical = json.dumps(
        value, ensure_ascii=False, allow_nan=False,
        sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def finalize(
    *,
    artifact_dir: str,
    database_url: str,
    github_token: str,
    repository: str,
    source_run_id: str,
    source_head_sha: str,
    source_head_branch: str,
    source_conclusion: str,
) -> dict[str, Any]:
    if source_conclusion != "success" or source_head_branch != "main":
        raise ValueError("only successful staging runs from protected main may be finalized")
    if not source_run_id.isdigit() or len(source_head_sha) != 40:
        raise ValueError("source workflow identity is invalid")

    root = Path(artifact_dir)
    manifest = json.loads((root / "workforce-staging-manifest.json").read_text(encoding="utf-8"))
    proposal_id = manifest.get("proposal_id")
    code_fingerprint = worker_code_fingerprint()
    if manifest.get("worker_code_fingerprint") != code_fingerprint:
        raise ValueError("staging artifact worker code fingerprint does not match the checked-out source commit")
    binding = binding_for_proposal(proposal_id, code_fingerprint=code_fingerprint)
    if binding is None:
        raise ValueError("staging proposal is not bound to a code-reviewed worker skill")
    if (
        manifest.get("worker_id") != binding.worker_id
        or manifest.get("base_worker_id") != binding.base_worker_id
        or manifest.get("skill_id") != binding.skill_id
        or str(manifest.get("run_id")) != source_run_id
        or manifest.get("head_sha") != source_head_sha
        or manifest.get("workflow_path") != WORKFLOW_PATH
    ):
        raise ValueError("staging artifact identity does not match the completed source workflow")

    report_paths = {
        "evaluation": root / "workforce-evaluation.xml",
        "sandbox": root / "workforce-sandbox.xml",
        "security": root / "pip-audit.json",
        "security_bandit": root / "bandit.json",
        "license": root / "licenses.json",
    }
    expected_report_hashes = manifest.get("report_sha256", {})
    observed_report_hashes = {
        "evaluation": _sha256_file(report_paths["evaluation"]),
        "sandbox": _sha256_file(report_paths["sandbox"]),
        "security": hashlib.sha256(
            (
                _sha256_file(report_paths["security"])
                + _sha256_file(report_paths["security_bandit"])
            ).encode()
        ).hexdigest(),
        "license": _sha256_file(report_paths["license"]),
    }
    if observed_report_hashes != expected_report_hashes:
        raise ValueError("downloaded staging reports do not match the persisted evidence manifest")

    raw = database_url.strip()
    if raw.startswith("postgres://"):
        raw = raw.replace("postgres://", "postgresql+psycopg://", 1)
    elif raw.startswith("postgresql://"):
        raw = raw.replace("postgresql://", "postgresql+psycopg://", 1)
    if not raw.startswith("postgresql+psycopg://"):
        raise ValueError("GEOLINK_DATABASE_URL must use PostgreSQL")
    engine = create_engine(
        raw, pool_pre_ping=True, pool_timeout=5,
        connect_args={"connect_timeout": 5}, future=True,
    )
    try:
        staging_verifier = PostgreSQLWorkforceStagingEvidenceVerifier(
            engine, repository=repository, token=github_token,
        )
        approval_details = staging_verifier.approval_details(proposal_id)
        bundle = approval_details.get("evidence_bundle", {})
        if (
            not all(approval_details.get(key) is True for key in (
                "evaluation_passed", "security_review_passed",
                "license_verified", "sandbox_tests_passed",
            ))
            or bundle.get("proposal_id") != proposal_id
            or bundle.get("run_id") != source_run_id
            or bundle.get("head_sha") != source_head_sha
            or bundle.get("workflow_path") != WORKFLOW_PATH
            or bundle.get("evidence_hashes") != manifest.get("evidence_sha256")
        ):
            raise ValueError("independent staging verifier returned a different evidence bundle")

        with engine.connect() as connection:
            evidence_rows = connection.execute(text("""
                SELECT evidence_type, evidence_json, evidence_sha256
                FROM geolink_workforce_staging_evidence
                WHERE proposal_id=:proposal_id AND run_id=:run_id
            """), {"proposal_id": proposal_id, "run_id": source_run_id}).mappings().all()
        stored_reports: dict[str, str] = {}
        stored_hashes: dict[str, str] = {}
        for row in evidence_rows:
            raw_payload = row["evidence_json"]
            payload = raw_payload if isinstance(raw_payload, dict) else json.loads(raw_payload)
            stored_reports[str(row["evidence_type"])] = str(payload.get("report_sha256", ""))
            stored_hashes[str(row["evidence_type"])] = str(row["evidence_sha256"])
        if stored_reports != {
            "evaluation": expected_report_hashes["evaluation"],
            "security": expected_report_hashes["security"],
            "license": expected_report_hashes["license"],
            "sandbox": expected_report_hashes["sandbox"],
        } or stored_hashes != manifest.get("evidence_sha256"):
            raise ValueError("staging report hashes do not match append-only database evidence")

        evaluation_cases = _candidate_test_cases(report_paths["evaluation"])
        sandbox_cases = _candidate_test_cases(report_paths["sandbox"])
        if len(evaluation_cases) + len(sandbox_cases) < 8:
            raise ValueError("at least eight candidate-specific verified tests are required")

        def verify_record(record: dict[str, Any]) -> bool:
            try:
                reference = json.loads(record.get("evidence_ref", ""))
            except (TypeError, json.JSONDecodeError):
                return False
            source = record.get("source")
            report_kind = "evaluation" if source == "unit_test" else "sandbox"
            return bool(
                record.get("agent_id") == binding.worker_id
                and record.get("verified") is True
                and record.get("passed") is True
                and source in {"unit_test", "integration_test"}
                and reference.get("scheme") == "geolink-workforce-staging-v1"
                and reference.get("proposal_id") == proposal_id
                and reference.get("worker_id") == binding.worker_id
                and reference.get("run_id") == source_run_id
                and reference.get("head_sha") == source_head_sha
                and reference.get("worker_code_fingerprint") == binding.worker_code_fingerprint
                and reference.get("workflow_path") == WORKFLOW_PATH
                and reference.get("evidence_hashes") == bundle.get("evidence_hashes")
                and reference.get("report_sha256") == observed_report_hashes[report_kind]
                and isinstance(reference.get("test_case"), str)
                and bool(reference.get("test_case"))
            )

        ledger = PostgreSQLEvaluationLedger(engine, evidence_verifier=verify_record)
        inserted = 0
        replayed = 0
        for source, cases in (("unit_test", evaluation_cases), ("integration_test", sandbox_cases)):
            report_kind = "evaluation" if source == "unit_test" else "sandbox"
            for case_name in cases:
                reference = {
                    "scheme": "geolink-workforce-staging-v1",
                    "proposal_id": proposal_id,
                    "worker_id": binding.worker_id,
                    "run_id": source_run_id,
                    "head_sha": source_head_sha,
                    "worker_code_fingerprint": binding.worker_code_fingerprint,
                    "workflow_path": WORKFLOW_PATH,
                    "evidence_hashes": bundle["evidence_hashes"],
                    "report_sha256": observed_report_hashes[report_kind],
                    "source": source,
                    "test_case": case_name,
                }
                evidence_ref = json.dumps(
                    reference, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                )
                identity = hashlib.sha256(
                    f"{source_run_id}:{proposal_id}:{binding.worker_id}:{source}:{case_name}".encode()
                ).hexdigest()[:32]
                record = ledger.record(
                    agent_id=binding.worker_id,
                    source=source,
                    passed=True,
                    verified=True,
                    evidence_ref=evidence_ref,
                    record_id=f"stg-{source_run_id}-{identity}",
                )
                if record.get("replayed"):
                    replayed += 1
                else:
                    inserted += 1

        decision = ledger.promotion_decision(binding.worker_id)
        if (
            not decision.get("eligible_for_review")
            or decision.get("agent_id") != binding.worker_id
        ):
            raise ValueError(
                "staging evaluation evidence is not eligible for human review: "
                + json.dumps(decision, sort_keys=True)
            )
        return {
            "proposal_id": proposal_id,
            "worker_id": binding.worker_id,
            "skill_id": binding.skill_id,
            "source_run_id": source_run_id,
            "samples_inserted": inserted,
            "samples_replayed": replayed,
            "promotion_decision": decision,
            "human_approval_required": True,
            "worker_activation": False,
            "provider_calls": False,
        }
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--artifact-dir", required=True)
    args = parser.parse_args(argv)
    env = os.environ
    result = finalize(
        artifact_dir=args.artifact_dir,
        database_url=env["GEOLINK_DATABASE_URL"],
        github_token=env["GITHUB_TOKEN"],
        repository=env["GITHUB_REPOSITORY"],
        source_run_id=env["GEOLINK_STAGING_SOURCE_RUN_ID"],
        source_head_sha=env["GEOLINK_STAGING_SOURCE_HEAD_SHA"],
        source_head_branch=env["GEOLINK_STAGING_SOURCE_HEAD_BRANCH"],
        source_conclusion=env["GEOLINK_STAGING_SOURCE_CONCLUSION"],
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
