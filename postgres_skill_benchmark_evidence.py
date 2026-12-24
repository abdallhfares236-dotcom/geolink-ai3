"""Append-only PostgreSQL persistence for verified skill-runner evidence.

The public key and key identity are supplied by trusted deployment configuration.
This store verifies the runner signature before writing and never promotes a skill.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import math
import json
import re
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from skill_benchmark_runner import verify_runner_attestation
from skill_benchmark import BenchmarkPolicy, evaluate_paired_benchmark


class EvidenceConflictError(RuntimeError):
    """A runner execution identity was already recorded with different evidence."""


def _canonical_bytes(value: Any) -> bytes:
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("evidence must contain finite JSON-compatible values") from exc


def _required_text(mapping: dict[str, Any], key: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise ValueError(f"{key} must be a non-empty bounded string")
    return value


class PostgreSQLSkillBenchmarkEvidenceStore:
    """Verify and persist signed attestations in a shared PostgreSQL database."""

    def __init__(
        self,
        database_url: str,
        *,
        public_key_pem: bytes,
        expected_key_id: str,
        engine: Engine | None = None,
    ) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a PostgreSQL database URL is required")
        if not database_url.startswith(
            ("postgresql://", "postgresql+psycopg://", "postgres://")
        ):
            raise ValueError("evidence store requires a PostgreSQL URL")
        if not isinstance(public_key_pem, bytes) or not public_key_pem:
            raise ValueError("trusted Ed25519 public key PEM is required")
        self.expected_key_id = _required_text(
            {"key_id": expected_key_id}, "key_id"
        )
        self.public_key_pem = public_key_pem
        normalized_url = (
            database_url.replace("postgres://", "postgresql+psycopg://", 1)
            .replace("postgresql://", "postgresql+psycopg://", 1)
        )
        self.engine = engine or create_engine(
            normalized_url, pool_pre_ping=True, future=True
        )
        self._initialize()

    def _initialize(self) -> None:
        ddl = """
        CREATE TABLE IF NOT EXISTS geolink_skill_benchmark_evidence (
            evidence_id VARCHAR(64) PRIMARY KEY,
            signing_key_id VARCHAR(200) NOT NULL,
            executor_id VARCHAR(200) NOT NULL,
            execution_id VARCHAR(200) NOT NULL,
            task_id VARCHAR(200) NOT NULL,
            runner_id VARCHAR(200) NOT NULL,
            operator_id VARCHAR(200) NOT NULL,
            skill_id VARCHAR(200) NOT NULL,
            skill_revision VARCHAR(200) NOT NULL,
            skill_content_sha256 VARCHAR(64) NOT NULL,
            benchmark_id VARCHAR(200) NOT NULL,
            benchmark_version VARCHAR(200) NOT NULL,
            task_payload_sha256 VARCHAR(64) NOT NULL,
            result_sha256 VARCHAR(64) NOT NULL,
            attestation_json TEXT NOT NULL,
            result_json TEXT NOT NULL,
            recorded_at VARCHAR(40) NOT NULL,
            UNIQUE(signing_key_id, executor_id, execution_id, task_id)
        )
        """
        with self.engine.begin() as conn:
            conn.execute(text(ddl))
            if self.engine.dialect.name == "postgresql":
                conn.execute(text(
                    "ALTER TABLE geolink_skill_benchmark_evidence "
                    "ADD COLUMN IF NOT EXISTS skill_content_sha256 VARCHAR(64) NOT NULL DEFAULT ''"
                ))
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS idx_geolink_skill_evidence_suite "
                "ON geolink_skill_benchmark_evidence "
                "(benchmark_id, benchmark_version, skill_revision)"
            ))
            if self.engine.dialect.name == "postgresql":
                conn.execute(text("""
                    CREATE OR REPLACE FUNCTION geolink_reject_skill_evidence_mutation()
                    RETURNS trigger LANGUAGE plpgsql AS $geolink$
                    BEGIN
                        RAISE EXCEPTION 'skill benchmark evidence is append-only';
                    END;
                    $geolink$
                """))
                conn.execute(text("""
                    DROP TRIGGER IF EXISTS trg_geolink_skill_evidence_immutable
                    ON geolink_skill_benchmark_evidence
                """))
                conn.execute(text("""
                    CREATE TRIGGER trg_geolink_skill_evidence_immutable
                    BEFORE UPDATE OR DELETE ON geolink_skill_benchmark_evidence
                    FOR EACH ROW EXECUTE FUNCTION geolink_reject_skill_evidence_mutation()
                """))

    def record(
        self,
        *,
        attestation: dict[str, Any],
        result: dict[str, Any],
    ) -> dict[str, Any]:
        if not isinstance(attestation, dict):
            raise ValueError("attestation must be an object")
        if not isinstance(result, dict):
            raise ValueError("result must be an object")
        result_bytes = _canonical_bytes(result)
        result_digest = hashlib.sha256(
            _canonical_bytes({"value": result})
        ).hexdigest()
        if not verify_runner_attestation(
            attestation,
            public_key_pem=self.public_key_pem,
            expected_key_id=self.expected_key_id,
        ):
            raise PermissionError("runner attestation signature is not trusted")
        if attestation.get("result_sha256") != result_digest:
            raise ValueError("result digest does not match signed attestation")

        fields = {
            key: _required_text(attestation, key)
            for key in (
                "signing_key_id", "runner_id", "operator_id", "skill_id",
                "skill_revision", "skill_content_sha256", "benchmark_id", "benchmark_version",
                "task_id", "task_payload_sha256",
            )
        }
        sandbox = attestation.get("sandbox")
        if not isinstance(sandbox, dict):
            raise ValueError("signed sandbox metadata is required")
        fields["executor_id"] = _required_text(sandbox, "executor_id")
        fields["execution_id"] = _required_text(sandbox, "execution_id")
        if sandbox.get("isolation") != "container":
            raise PermissionError("evidence requires container isolation")
        image_digest = sandbox.get("image_digest")
        if not isinstance(image_digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", image_digest):
            raise ValueError("evidence requires a pinned SHA-256 sandbox image")
        if sandbox.get("network_access") is not False or sandbox.get("read_only_rootfs") is not True:
            raise PermissionError("evidence sandbox network and filesystem policy is unsafe")
        cpu_limit = sandbox.get("cpu_limit")
        memory_limit = sandbox.get("memory_limit_mb")
        if isinstance(cpu_limit, bool) or not isinstance(cpu_limit, (int, float)) or not 0 < float(cpu_limit) <= 8:
            raise ValueError("evidence sandbox CPU limit is invalid")
        if isinstance(memory_limit, bool) or not isinstance(memory_limit, int) or not 64 <= memory_limit <= 4096:
            raise ValueError("evidence sandbox memory limit is invalid")
        if not re.fullmatch(r"[a-f0-9]{64}", fields["task_payload_sha256"]):
            raise ValueError("task payload digest must be a SHA-256 hex digest")
        if not re.fullmatch(r"[a-f0-9]{64}", fields["skill_content_sha256"]):
            raise ValueError("skill content digest must be a SHA-256 hex digest")
        if fields["signing_key_id"] != self.expected_key_id:
            raise PermissionError("attestation key identity is not trusted")

        evidence_id = hashlib.sha256(
            _canonical_bytes(attestation)
        ).hexdigest()
        attestation_json = _canonical_bytes(attestation).decode("utf-8")
        result_json = result_bytes.decode("utf-8")
        recorded_at = datetime.now(timezone.utc).isoformat()
        values = {
            "evidence_id": evidence_id,
            **fields,
            "result_sha256": result_digest,
            "attestation_json": attestation_json,
            "result_json": result_json,
            "recorded_at": recorded_at,
        }
        with self.engine.begin() as conn:
            inserted = conn.execute(text("""
                INSERT INTO geolink_skill_benchmark_evidence (
                    evidence_id, signing_key_id, executor_id, execution_id,
                    task_id, runner_id, operator_id, skill_id, skill_revision,
                    skill_content_sha256, benchmark_id, benchmark_version, task_payload_sha256,
                    result_sha256, attestation_json, result_json, recorded_at
                ) VALUES (
                    :evidence_id, :signing_key_id, :executor_id, :execution_id,
                    :task_id, :runner_id, :operator_id, :skill_id, :skill_revision,
                    :skill_content_sha256, :benchmark_id, :benchmark_version, :task_payload_sha256,
                    :result_sha256, :attestation_json, :result_json, :recorded_at
                ) ON CONFLICT DO NOTHING
            """), values)
            row = conn.execute(text("""
                SELECT evidence_id FROM geolink_skill_benchmark_evidence
                WHERE signing_key_id=:signing_key_id
                  AND executor_id=:executor_id
                  AND execution_id=:execution_id
                  AND task_id=:task_id
            """), values).mappings().first()
            if row is None:
                raise RuntimeError("evidence insert did not produce a durable row")
            if row["evidence_id"] != evidence_id:
                raise EvidenceConflictError(
                    "execution identity already exists with different signed evidence"
                )
            return {
                "evidence_id": evidence_id,
                "created": inserted.rowcount == 1,
                "verification_status": "signature_verified_and_persisted",
                "automatic_promotion": False,
            }

    def execute_and_record_suite(
        self,
        runner: Any,
        *,
        skill_id: str,
        skill_revision: str,
        benchmark_id: str,
        benchmark_version: str,
        tasks: Any,
    ) -> list[dict[str, Any]]:
        """Execute a fully prevalidated suite and persist each signed result."""
        run_suite = getattr(runner, "run_suite", None)
        if not callable(run_suite):
            raise TypeError("runner must provide run_suite")
        outputs = run_suite(
            skill_id=skill_id,
            skill_revision=skill_revision,
            benchmark_id=benchmark_id,
            benchmark_version=benchmark_version,
            tasks=tasks,
        )
        persisted: list[dict[str, Any]] = []
        for output in outputs:
            if not isinstance(output, dict):
                raise ValueError("runner suite returned an invalid task result")
            saved = self.record(
                attestation=output.get("attestation"),
                result=output.get("result"),
            )
            persisted.append({
                "task_id": output["attestation"]["task_id"],
                "evidence_id": saved["evidence_id"],
                "created": saved["created"],
                "verification_status": saved["verification_status"],
            })
        return persisted

    def list_benchmark_observations(
        self,
        *,
        benchmark_id: str,
        benchmark_version: str,
        skill_revision: str,
    ) -> list[dict[str, Any]]:
        """Return only signature-verified evidence with complete benchmark metrics.

        Measurement fields must be supplied by the trusted executor inside the
        signed result. This adapter never estimates cost, latency, or security.
        """
        filters = {
            "benchmark_id": _required_text({"value": benchmark_id}, "value"),
            "benchmark_version": _required_text({"value": benchmark_version}, "value"),
            "skill_revision": _required_text({"value": skill_revision}, "value"),
        }
        with self.engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT evidence_id FROM geolink_skill_benchmark_evidence
                WHERE benchmark_id=:benchmark_id
                  AND benchmark_version=:benchmark_version
                  AND skill_revision=:skill_revision
                ORDER BY task_id, evidence_id
            """), filters).mappings().all()

        observations: list[dict[str, Any]] = []
        for row in rows:
            evidence = self.get(row["evidence_id"])
            if evidence is None:
                raise RuntimeError("evidence disappeared during verified retrieval")
            result = evidence["result"]
            required = {
                "passed", "quality_score", "duration_ms", "cost_usd",
                "security_passed",
            }
            missing = required - set(result)
            if missing:
                raise ValueError(
                    "signed benchmark result is missing measured fields: "
                    + ", ".join(sorted(missing))
                )
            if not isinstance(result["passed"], bool) or not isinstance(result["security_passed"], bool):
                raise ValueError("passed and security_passed must be booleans")
            quality = result["quality_score"]
            duration = result["duration_ms"]
            cost = result["cost_usd"]
            for value, name, minimum, maximum in (
                (quality, "quality_score", 0.0, 1.0),
                (duration, "duration_ms", 0.000001, None),
                (cost, "cost_usd", 0.0, None),
            ):
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError(f"{name} must be a measured number")
                if not math.isfinite(float(value)) or value < minimum or (maximum is not None and value > maximum):
                    raise ValueError(f"{name} is outside its valid range")
            attestation = evidence["attestation"]
            observations.append({
                "benchmark_id": attestation["benchmark_id"],
                "benchmark_version": attestation["benchmark_version"],
                "task_id": attestation["task_id"],
                "skill_revision": attestation["skill_revision"],
                "skill_content_sha256": attestation["skill_content_sha256"],
                "passed": result["passed"],
                "quality_score": float(quality),
                "duration_ms": float(duration),
                "cost_usd": float(cost),
                "security_passed": result["security_passed"],
                "runner_id": attestation["runner_id"],
                "run_id": attestation["sandbox"]["execution_id"],
                "evidence_ref": evidence["evidence_id"],
                "signature_verified": True,
                "signing_key_id": attestation["signing_key_id"],
            })
        return observations

    def execute_and_compare_revisions(
        self,
        baseline_runner: Any,
        candidate_runner: Any,
        *,
        skill_id: str,
        benchmark_id: str,
        benchmark_version: str,
        baseline_revision: str,
        candidate_revision: str,
        tasks: Any,
        policy: BenchmarkPolicy | None = None,
    ) -> dict[str, Any]:
        """Run both revisions on one materialized task set, persist, then compare."""
        if baseline_revision == candidate_revision:
            raise ValueError("baseline and candidate revisions must be distinct")
        if isinstance(tasks, (str, bytes, dict)):
            raise TypeError("tasks must be an iterable of task objects")
        materialized_tasks = list(tasks)
        if not materialized_tasks:
            raise ValueError("benchmark suite must contain at least one task")
        # Preflight the shared task identity and payload shape before either runner
        # crosses its execution boundary.
        seen: set[str] = set()
        for task in materialized_tasks:
            if not isinstance(task, dict):
                raise ValueError("each benchmark task must be an object")
            task_id = task.get("task_id")
            if not isinstance(task_id, str) or not task_id.strip():
                raise ValueError("each benchmark task needs a non-empty task_id")
            if task_id in seen:
                raise ValueError("benchmark task IDs must be unique strings")
            seen.add(task_id)
            if not isinstance(task.get("payload", {}), dict):
                raise ValueError("benchmark task payload must be a JSON object")

        baseline_evidence = self.execute_and_record_suite(
            baseline_runner,
            skill_id=skill_id,
            skill_revision=baseline_revision,
            benchmark_id=benchmark_id,
            benchmark_version=benchmark_version,
            tasks=materialized_tasks,
        )
        candidate_evidence = self.execute_and_record_suite(
            candidate_runner,
            skill_id=skill_id,
            skill_revision=candidate_revision,
            benchmark_id=benchmark_id,
            benchmark_version=benchmark_version,
            tasks=materialized_tasks,
        )
        report = self.evaluate_revisions(
            benchmark_id=benchmark_id,
            benchmark_version=benchmark_version,
            baseline_revision=baseline_revision,
            candidate_revision=candidate_revision,
            policy=policy,
        )
        return {
            "baseline_evidence": baseline_evidence,
            "candidate_evidence": candidate_evidence,
            "report": report,
            "automatic_promotion": False,
        }

    def evaluate_revisions(
        self,
        *,
        benchmark_id: str,
        benchmark_version: str,
        baseline_revision: str,
        candidate_revision: str,
        policy: BenchmarkPolicy | None = None,
    ) -> dict[str, Any]:
        """Compare two revisions using only evidence verified at retrieval time."""
        if baseline_revision == candidate_revision:
            raise ValueError("baseline and candidate revisions must be distinct")
        baseline = self.list_benchmark_observations(
            benchmark_id=benchmark_id,
            benchmark_version=benchmark_version,
            skill_revision=baseline_revision,
        )
        candidate = self.list_benchmark_observations(
            benchmark_id=benchmark_id,
            benchmark_version=benchmark_version,
            skill_revision=candidate_revision,
        )
        report = evaluate_paired_benchmark(
            baseline,
            candidate,
            baseline_revision=baseline_revision,
            candidate_revision=candidate_revision,
            policy=policy,
        )
        # The evaluator itself is deliberately provenance-agnostic. This wrapper
        # upgrades provenance only because every input was fetched and re-verified
        # by this store immediately above.
        report["verification_status"] = "verified_signed_runner_evidence"
        report["evidence_refs"] = {
            "baseline": [row["evidence_ref"] for row in baseline],
            "candidate": [row["evidence_ref"] for row in candidate],
        }
        report["automatic_promotion"] = False
        report["skill_mutated"] = False
        return report

    def get(self, evidence_id: str) -> dict[str, Any] | None:
        if not isinstance(evidence_id, str) or len(evidence_id) != 64:
            raise ValueError("evidence_id must be a SHA-256 hex digest")
        with self.engine.connect() as conn:
            row = conn.execute(text("""
                SELECT * FROM geolink_skill_benchmark_evidence
                WHERE evidence_id=:evidence_id
            """), {"evidence_id": evidence_id}).mappings().first()
        if row is None:
            return None
        item = dict(row)
        item["attestation"] = json.loads(item.pop("attestation_json"))
        item["result"] = json.loads(item.pop("result_json"))
        attestation = item["attestation"]
        if not verify_runner_attestation(
            attestation,
            public_key_pem=self.public_key_pem,
            expected_key_id=self.expected_key_id,
        ):
            raise PermissionError("persisted evidence signature verification failed")
        expected_evidence_id = hashlib.sha256(
            _canonical_bytes(attestation)
        ).hexdigest()
        if expected_evidence_id != item["evidence_id"]:
            raise ValueError("persisted evidence identity does not match its signed attestation")
        sandbox = attestation.get("sandbox")
        signed_columns = {
            "signing_key_id": attestation.get("signing_key_id"),
            "executor_id": sandbox.get("executor_id") if isinstance(sandbox, dict) else None,
            "execution_id": sandbox.get("execution_id") if isinstance(sandbox, dict) else None,
            "task_id": attestation.get("task_id"),
            "runner_id": attestation.get("runner_id"),
            "operator_id": attestation.get("operator_id"),
            "skill_id": attestation.get("skill_id"),
            "skill_revision": attestation.get("skill_revision"),
            "skill_content_sha256": attestation.get("skill_content_sha256"),
            "benchmark_id": attestation.get("benchmark_id"),
            "benchmark_version": attestation.get("benchmark_version"),
            "task_payload_sha256": attestation.get("task_payload_sha256"),
        }
        mismatched_columns = [
            name for name, signed_value in signed_columns.items()
            if item.get(name) != signed_value
        ]
        if mismatched_columns:
            raise ValueError(
                "persisted evidence columns differ from signed attestation: "
                + ", ".join(mismatched_columns)
            )
        actual_digest = hashlib.sha256(
            _canonical_bytes({"value": item["result"]})
        ).hexdigest()
        if actual_digest != item["result_sha256"]:
            raise ValueError("persisted evidence result digest verification failed")
        return item
