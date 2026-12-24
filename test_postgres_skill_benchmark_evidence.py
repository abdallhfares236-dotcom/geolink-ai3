from __future__ import annotations

import copy
import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from skill_benchmark_runner import SkillBenchmarkRunner
from signed_skill_evidence_evaluation_bridge import evaluate_postgres_signed_skill_revisions
from postgres_skill_benchmark_evidence import (
    EvidenceConflictError,
    PostgreSQLSkillBenchmarkEvidenceStore,
)


class FakeExecutor:
    def __init__(self, execution_id="exec-001", quality_score=0.93):
        self.execution_id = execution_id
        self.quality_score = quality_score

    def execute(self, **kwargs):
        result = {
            "passed": True,
            "quality_score": self.quality_score,
            "duration_ms": 25.0,
            "cost_usd": 0.001,
            "security_passed": True,
        }
        content_digest = "1" * 64 if kwargs["skill_revision"] == "baseline-rev" else "2" * 64
        return {
            "result": result,
            "skill_content_sha256": content_digest,
            "sandbox": {
                "executor_id": "trusted-executor",
                "execution_id": self.execution_id,
                "isolation": "container",
                "image_digest": "sha256:" + "a" * 64,
                "network_access": False,
                "read_only_rootfs": True,
                "cpu_limit": 1,
                "memory_limit_mb": 256,
            },
        }


def make_keys():
    private = Ed25519PrivateKey.generate()
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def make_store(engine, public_pem):
    return PostgreSQLSkillBenchmarkEvidenceStore(
        "postgresql://unused",
        public_key_pem=public_pem,
        expected_key_id="bench-key-2026-01",
        engine=engine,
    )


def make_run(executor, private_pem):
    runner = SkillBenchmarkRunner(
        executor,
        runner_id="ci-runner",
        operator_id="geolink-ci",
        signing_key_id="bench-key-2026-01",
        signing_private_key_pem=private_pem,
    )
    return runner.run_task(
        skill_id="research-skill",
        skill_revision="rev-2026-12-24",
        benchmark_id="research-core",
        benchmark_version="1.0.0",
        task_id="task-001",
        task_payload={"question": "verify a primary source"},
    )


def test_store_verifies_and_persists_signed_evidence_idempotently():
    private_pem, public_pem = make_keys()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    store = make_store(engine, public_pem)
    output = make_run(FakeExecutor(), private_pem)

    first = store.record(
        attestation=output["attestation"], result=output["result"]
    )
    replay = store.record(
        attestation=output["attestation"], result=output["result"]
    )

    assert first["created"] is True
    assert replay["created"] is False
    assert first["evidence_id"] == replay["evidence_id"]
    assert first["verification_status"] == "signature_verified_and_persisted"
    saved = store.get(first["evidence_id"])
    assert saved["result"] == output["result"]
    assert saved["attestation"] == output["attestation"]
    assert saved["skill_revision"] == "rev-2026-12-24"
    engine.dispose()


def test_store_rejects_tampered_attestation_and_result():
    private_pem, public_pem = make_keys()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    store = make_store(engine, public_pem)
    output = make_run(FakeExecutor(), private_pem)

    tampered = copy.deepcopy(output["attestation"])
    tampered["operator_id"] = "forged"
    with pytest.raises(PermissionError, match="signature"):
        store.record(attestation=tampered, result=output["result"])

    with pytest.raises(ValueError, match="digest"):
        store.record(
            attestation=output["attestation"],
            result={"passed": False, "quality_score": 0.1},
        )
    engine.dispose()


def test_store_rejects_untrusted_signing_key():
    private_pem, _ = make_keys()
    _, wrong_public = make_keys()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    store = make_store(engine, wrong_public)
    output = make_run(FakeExecutor(), private_pem)
    with pytest.raises(PermissionError, match="signature"):
        store.record(attestation=output["attestation"], result=output["result"])
    engine.dispose()


def test_store_rejects_conflicting_replay_for_same_executor_execution_task():
    private_pem, public_pem = make_keys()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    store = make_store(engine, public_pem)
    first = make_run(FakeExecutor("same-execution"), private_pem)
    conflict = make_run(FakeExecutor("same-execution"), private_pem)

    assert first["attestation"]["sandbox"]["execution_id"] == conflict["attestation"]["sandbox"]["execution_id"]
    assert store.record(attestation=first["attestation"], result=first["result"])["created"] is True
    with pytest.raises(EvidenceConflictError, match="different signed evidence"):
        store.record(attestation=conflict["attestation"], result=conflict["result"])
    engine.dispose()


def test_store_persists_independent_rows_for_distinct_execution_ids():
    private_pem, public_pem = make_keys()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    store = make_store(engine, public_pem)
    first = make_run(FakeExecutor("exec-a"), private_pem)
    second = make_run(FakeExecutor("exec-b"), private_pem)
    a = store.record(attestation=first["attestation"], result=first["result"])
    b = store.record(attestation=second["attestation"], result=second["result"])
    assert a["evidence_id"] != b["evidence_id"]
    with engine.connect() as conn:
        count = conn.execute(text(
            "SELECT COUNT(*) FROM geolink_skill_benchmark_evidence"
        )).scalar_one()
    assert count == 2
    engine.dispose()



def test_postgres_evidence_is_durable_and_database_enforced_append_only():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    private_pem, public_pem = make_keys()
    schema = "geolink_evidence_" + uuid.uuid4().hex[:12]
    admin = create_engine(url, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    parsed = make_url(url)
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query)
    engine = create_engine(scoped_url, future=True)
    try:
        store = PostgreSQLSkillBenchmarkEvidenceStore(
            scoped_url.render_as_string(hide_password=False),
            public_key_pem=public_pem,
            expected_key_id="bench-key-2026-01",
            engine=engine,
        )
        output = make_run(FakeExecutor(), private_pem)
        saved = store.record(
            attestation=output["attestation"], result=output["result"]
        )
        assert saved["created"] is True
        assert store.get(saved["evidence_id"])["result"] == output["result"]
        with pytest.raises(DBAPIError):
            with engine.begin() as conn:
                conn.execute(text(
                    "UPDATE geolink_skill_benchmark_evidence "
                    "SET operator_id='tampered' WHERE evidence_id=:id"
                ), {"id": saved["evidence_id"]})
        with pytest.raises(DBAPIError):
            with engine.begin() as conn:
                conn.execute(text(
                    "DELETE FROM geolink_skill_benchmark_evidence "
                    "WHERE evidence_id=:id"
                ), {"id": saved["evidence_id"]})
        assert store.get(saved["evidence_id"])["operator_id"] == "geolink-ci"
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()



def test_postgres_store_observations_feed_signed_skill_evaluation_bridge():
    private_pem, public_pem = make_keys()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    store = make_store(engine, public_pem)

    for revision, score, execution_id in (
        ("baseline-rev", 0.50, "baseline-exec"),
        ("candidate-rev", 0.80, "candidate-exec"),
    ):
        runner = SkillBenchmarkRunner(
            FakeExecutor(execution_id=execution_id, quality_score=score),
            runner_id="ci-runner",
            operator_id="geolink-ci",
            signing_key_id="bench-key-2026-01",
            signing_private_key_pem=private_pem,
        )
        for index in range(8):
            output = runner.run_task(
                skill_id="research-skill",
                skill_revision=revision,
                benchmark_id="research-core",
                benchmark_version="1.0.0",
                task_id=f"case-{index}",
                task_payload={"question": f"verify source {index}"},
            )
            store.record(attestation=output["attestation"], result=output["result"])

    baseline = store.list_benchmark_observations(
        benchmark_id="research-core",
        benchmark_version="1.0.0",
        skill_revision="baseline-rev",
    )
    assert len(baseline) == 8
    assert all(row["signature_verified"] is True for row in baseline)
    assert all(row["signing_key_id"] == "bench-key-2026-01" for row in baseline)
    assert all(row["skill_content_sha256"] == "1" * 64 for row in baseline)

    report = evaluate_postgres_signed_skill_revisions(
        evidence_store=store,
        expected_signing_key_id="bench-key-2026-01",
        benchmark_id="research-core",
        benchmark_version="1.0.0",
        baseline_revision="baseline-rev",
        candidate_revision="candidate-rev",
        baseline_fingerprint="1" * 64,
        candidate_fingerprint="2" * 64,
        minimum_pairs=8,
    )
    assert report["status"] == "candidate_improved"
    assert report["verification_status"] == "trusted_signed_benchmark_loader"
    assert report["signing_key_id"] == "bench-key-2026-01"
    assert report["automatic_promotion"] is False
    assert report["human_review_required"] is True
    engine.dispose()


def test_postgres_bridge_rejects_store_with_wrong_trusted_key():
    private_pem, public_pem = make_keys()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    store = make_store(engine, public_pem)
    with pytest.raises(PermissionError, match="expected signing key"):
        evaluate_postgres_signed_skill_revisions(
            evidence_store=store,
            expected_signing_key_id="untrusted-key",
            benchmark_id="research-core",
            benchmark_version="1.0.0",
            baseline_revision="baseline-rev",
            candidate_revision="candidate-rev",
            baseline_fingerprint="1" * 64,
            candidate_fingerprint="2" * 64,
        )
    engine.dispose()
