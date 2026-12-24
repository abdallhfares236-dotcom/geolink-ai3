from __future__ import annotations

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import create_engine

from postgres_skill_benchmark_evidence import PostgreSQLSkillBenchmarkEvidenceStore
from skill_benchmark import evaluate_paired_benchmark
from skill_benchmark_runner import SkillBenchmarkRunner


class MeasuredExecutor:
    def __init__(self, quality: float, duration_ms: float = 100.0, cost_usd: float = 0.01):
        self.quality = quality
        self.duration_ms = duration_ms
        self.cost_usd = cost_usd
        self.counter = 0

    def execute(self, **kwargs):
        self.counter += 1
        return {
            "skill_content_sha256": "c" * 64,
            "result": {
                "passed": True,
                "quality_score": self.quality,
                "duration_ms": self.duration_ms,
                "cost_usd": self.cost_usd,
                "security_passed": True,
            },
            "sandbox": {
                "executor_id": f"trusted-measured-executor-{self.quality}",
                "execution_id": f"exec-{self.counter}",
                "isolation": "container",
                "image_digest": "sha256:" + "a" * 64,
                "network_access": False,
                "read_only_rootfs": True,
                "cpu_limit": 1,
                "memory_limit_mb": 256,
            },
        }


def _keys():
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


def _runner(executor, private_pem):
    return SkillBenchmarkRunner(
        executor,
        runner_id="verified-ci-runner",
        operator_id="geolink-ci",
        signing_key_id="benchmark-key",
        signing_private_key_pem=private_pem,
    )


def test_signed_evidence_flows_into_paired_benchmark_without_invented_metrics():
    private_pem, public_pem = _keys()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    store = PostgreSQLSkillBenchmarkEvidenceStore(
        "postgresql://unused",
        public_key_pem=public_pem,
        expected_key_id="benchmark-key",
        engine=engine,
    )
    tasks = [{"task_id": f"task-{i}", "payload": {"question": f"q-{i}"}}
             for i in range(5)]

    execution = store.execute_and_compare_revisions(
        _runner(MeasuredExecutor(0.70), private_pem),
        _runner(MeasuredExecutor(0.90, duration_ms=110.0), private_pem),
        skill_id="research-skill",
        benchmark_id="research-core",
        benchmark_version="1.0.0",
        baseline_revision="rev-baseline",
        candidate_revision="rev-candidate",
        tasks=tasks,
    )
    baseline_saved = execution["baseline_evidence"]
    candidate_saved = execution["candidate_evidence"]
    report = execution["report"]
    baseline = store.list_benchmark_observations(
        benchmark_id="research-core",
        benchmark_version="1.0.0",
        skill_revision="rev-baseline",
    )
    candidate = store.list_benchmark_observations(
        benchmark_id="research-core",
        benchmark_version="1.0.0",
        skill_revision="rev-candidate",
    )
    assert len(baseline_saved) == len(candidate_saved) == 5
    assert all(row["verification_status"] == "signature_verified_and_persisted"
               for row in baseline_saved + candidate_saved)

    assert len(baseline) == len(candidate) == 5
    assert all(row["evidence_ref"] for row in baseline + candidate)
    assert report["paired_samples"] == 5
    assert report["eligible_for_human_review"] is True
    assert report["automatic_promotion"] is False
    assert execution["automatic_promotion"] is False
    assert report["verification_status"] == "verified_signed_runner_evidence"
    assert len(report["evidence_refs"]["baseline"]) == 5
    assert len(report["evidence_refs"]["candidate"]) == 5
    engine.dispose()


def test_signed_evidence_bridge_fails_closed_when_metrics_are_missing():
    private_pem, public_pem = _keys()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    store = PostgreSQLSkillBenchmarkEvidenceStore(
        "postgresql://unused",
        public_key_pem=public_pem,
        expected_key_id="benchmark-key",
        engine=engine,
    )
    incomplete = {"passed": True, "quality_score": 0.8}
    # Re-sign through the runner so the incomplete result is still authentic.
    incomplete_executor = MeasuredExecutor(0.8)
    incomplete_executor.execute = lambda **kwargs: {
        "result": incomplete,
        "skill_content_sha256": "d" * 64,
        "sandbox": {
            "executor_id": "trusted-measured-executor-incomplete",
            "execution_id": "exec-incomplete",
            "isolation": "container",
            "image_digest": "sha256:" + "a" * 64,
            "network_access": False,
            "read_only_rootfs": True,
            "cpu_limit": 1,
            "memory_limit_mb": 256,
        },
    }
    signed_incomplete = _runner(incomplete_executor, private_pem).run_task(
        skill_id="research-skill",
        skill_revision="rev-incomplete",
        benchmark_id="research-core",
        benchmark_version="1.0.0",
        task_id="task-1",
        task_payload={"question": "q"},
    )
    store.record(
        attestation=signed_incomplete["attestation"],
        result=signed_incomplete["result"],
    )
    try:
        store.list_benchmark_observations(
            benchmark_id="research-core",
            benchmark_version="1.0.0",
            skill_revision="rev-incomplete",
        )
    except ValueError as exc:
        assert "missing measured fields" in str(exc)
    else:
        raise AssertionError("incomplete signed metrics must not enter the benchmark")
    engine.dispose()


def test_verified_retrieval_detects_database_column_and_identity_tampering():
    from sqlalchemy import text

    private_pem, public_pem = _keys()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    store = PostgreSQLSkillBenchmarkEvidenceStore(
        "postgresql://unused",
        public_key_pem=public_pem,
        expected_key_id="benchmark-key",
        engine=engine,
    )
    executor = MeasuredExecutor(0.8)
    runner = _runner(executor, private_pem)
    outputs = [
        runner.run_task(
            skill_id="research-skill",
            skill_revision="rev-protected",
            benchmark_id="research-core",
            benchmark_version="1.0.0",
            task_id=f"task-{index}",
            task_payload={"question": f"q-{index}"},
        )
        for index in range(2)
    ]
    saved = [
        store.record(attestation=item["attestation"], result=item["result"])
        for item in outputs
    ]
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE geolink_skill_benchmark_evidence "
                "SET skill_revision='forged-revision' WHERE evidence_id=:id"
            ),
            {"id": saved[0]["evidence_id"]},
        )
        conn.execute(
            text(
                "UPDATE geolink_skill_benchmark_evidence "
                "SET evidence_id=:replacement WHERE evidence_id=:original"
            ),
            {"replacement": "f" * 64, "original": saved[1]["evidence_id"]},
        )

    try:
        store.get(saved[0]["evidence_id"])
    except ValueError as exc:
        assert "columns differ" in str(exc)
    else:
        raise AssertionError("tampered denormalized columns must be rejected")

    try:
        store.get("f" * 64)
    except ValueError as exc:
        assert "identity does not match" in str(exc)
    else:
        raise AssertionError("tampered evidence identity must be rejected")
    engine.dispose()


def test_pipeline_rejects_invalid_late_task_before_any_execution_or_persistence():
    private_pem, public_pem = _keys()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    store = PostgreSQLSkillBenchmarkEvidenceStore(
        "postgresql://unused",
        public_key_pem=public_pem,
        expected_key_id="benchmark-key",
        engine=engine,
    )
    executor = MeasuredExecutor(0.8)
    runner = _runner(executor, private_pem)
    tasks = [
        {"task_id": "task-1", "payload": {"question": "first"}},
        {"task_id": "task-1", "payload": {"question": "duplicate"}},
    ]
    try:
        store.execute_and_record_suite(
            runner,
            skill_id="research-skill",
            skill_revision="rev-invalid",
            benchmark_id="research-core",
            benchmark_version="1.0.0",
            tasks=tasks,
        )
    except ValueError as exc:
        assert "unique" in str(exc)
    else:
        raise AssertionError("duplicate task suite must be rejected")
    assert executor.counter == 0
    assert store.list_benchmark_observations(
        benchmark_id="research-core",
        benchmark_version="1.0.0",
        skill_revision="rev-invalid",
    ) == []
    engine.dispose()


def test_paired_pipeline_preflights_both_revisions_before_dispatch():
    private_pem, public_pem = _keys()
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    store = PostgreSQLSkillBenchmarkEvidenceStore(
        "postgresql://unused",
        public_key_pem=public_pem,
        expected_key_id="benchmark-key",
        engine=engine,
    )
    baseline_executor = MeasuredExecutor(0.7)
    candidate_executor = MeasuredExecutor(0.9)
    tasks = [
        {"task_id": "task-1", "payload": {"question": "valid"}},
        {"task_id": "task-1", "payload": {"question": "duplicate"}},
    ]
    try:
        store.execute_and_compare_revisions(
            _runner(baseline_executor, private_pem),
            _runner(candidate_executor, private_pem),
            skill_id="research-skill",
            benchmark_id="research-core",
            benchmark_version="1.0.0",
            baseline_revision="rev-baseline",
            candidate_revision="rev-candidate",
            tasks=tasks,
        )
    except ValueError as exc:
        assert "unique" in str(exc)
    else:
        raise AssertionError("paired suite with duplicate tasks must be rejected")
    assert baseline_executor.counter == candidate_executor.counter == 0
    assert store.list_benchmark_observations(
        benchmark_id="research-core",
        benchmark_version="1.0.0",
        skill_revision="rev-baseline",
    ) == []
    assert store.list_benchmark_observations(
        benchmark_id="research-core",
        benchmark_version="1.0.0",
        skill_revision="rev-candidate",
    ) == []
    engine.dispose()
