from __future__ import annotations

import copy

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from skill_benchmark_runner import SkillBenchmarkRunner, verify_runner_attestation


class FakeSandboxExecutor:
    def __init__(self, *, sandbox=None, result=None):
        self.sandbox = sandbox or {
            "executor_id": "sandbox-host-a",
            "execution_id": "exec-001",
            "isolation": "container",
            "image_digest": "sha256:" + "a" * 64,
            "network_access": False,
            "read_only_rootfs": True,
            "cpu_limit": 1,
            "memory_limit_mb": 256,
        }
        self.result = result or {"passed": True, "quality_score": 0.9}
        self.calls = []

    def execute(self, **kwargs):
        self.calls.append(kwargs)
        return {"result": self.result, "sandbox": self.sandbox, "skill_content_sha256": "b" * 64}


def keys():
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


def runner(executor, private_pem):
    return SkillBenchmarkRunner(
        executor,
        runner_id="ci-runner-01",
        operator_id="geolink-ci",
        signing_key_id="bench-key-2026-01",
        signing_private_key_pem=private_pem,
    )


def test_runner_executes_task_and_signs_bound_provenance():
    private_pem, public_pem = keys()
    executor = FakeSandboxExecutor()
    result = runner(executor, private_pem).run_task(
        skill_id="research-skill",
        skill_revision="sha256:" + "b" * 64,
        benchmark_id="research-core",
        benchmark_version="1.2.0",
        task_id="task-01",
        task_payload={"question": "find primary source"},
    )

    assert result["result"]["passed"] is True
    assert result["verification_status"] == "signed_runner_attestation"
    assert len(executor.calls) == 1
    assert executor.calls[0]["timeout_seconds"] == 120.0
    attestation = result["attestation"]
    assert attestation["runner_id"] == "ci-runner-01"
    assert attestation["operator_id"] == "geolink-ci"
    assert attestation["skill_id"] == "research-skill"
    assert attestation["skill_content_sha256"] == "b" * 64
    assert attestation["benchmark_id"] == "research-core"
    assert attestation["sandbox"]["network_access"] is False
    assert verify_runner_attestation(
        attestation, public_key_pem=public_pem, expected_key_id="bench-key-2026-01"
    )


def test_attestation_rejects_tampering_and_wrong_key_identity():
    private_pem, public_pem = keys()
    output = runner(FakeSandboxExecutor(), private_pem).run_task(
        skill_id="coding-skill",
        skill_revision="rev-7",
        benchmark_id="coding-core",
        benchmark_version="1.0.0",
        task_id="task-02",
        task_payload={"input": "safe"},
    )
    tampered = copy.deepcopy(output["attestation"])
    tampered["operator_id"] = "forged-operator"
    assert not verify_runner_attestation(
        tampered, public_key_pem=public_pem, expected_key_id="bench-key-2026-01"
    )
    assert not verify_runner_attestation(
        output["attestation"], public_key_pem=public_pem, expected_key_id="other-key"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"network_access": True},
        {"read_only_rootfs": False},
        {"isolation": "process"},
        {"image_digest": "latest"},
        {"memory_limit_mb": 8192},
    ],
)
def test_runner_fails_closed_on_unsafe_sandbox_metadata(change):
    private_pem, _ = keys()
    sandbox = {
        "executor_id": "sandbox-host-a",
        "execution_id": "exec-002",
        "isolation": "container",
        "image_digest": "sha256:" + "c" * 64,
        "network_access": False,
        "read_only_rootfs": True,
        "cpu_limit": 1,
        "memory_limit_mb": 256,
    }
    sandbox.update(change)
    executor = FakeSandboxExecutor(sandbox=sandbox)
    with pytest.raises((PermissionError, ValueError)):
        runner(executor, private_pem).run_task(
            skill_id="test-skill",
            skill_revision="rev-1",
            benchmark_id="suite",
            benchmark_version="1",
            task_id="task-03",
            task_payload={},
        )


def test_runner_suite_rejects_duplicate_task_ids():
    private_pem, _ = keys()
    executor = FakeSandboxExecutor()
    benchmark_runner = runner(executor, private_pem)
    with pytest.raises(ValueError, match="unique"):
        benchmark_runner.run_suite(
            skill_id="test-skill",
            skill_revision="rev-1",
            benchmark_id="suite",
            benchmark_version="1",
            tasks=[
                {"task_id": "same", "payload": {}},
                {"task_id": "same", "payload": {}},
            ],
        )
    assert executor.calls == []


def test_runner_suite_prevalidates_all_payloads_before_execution():
    private_pem, _ = keys()
    executor = FakeSandboxExecutor()
    benchmark_runner = runner(executor, private_pem)
    with pytest.raises(ValueError, match="payload"):
        benchmark_runner.run_suite(
            skill_id="test-skill",
            skill_revision="rev-1",
            benchmark_id="suite",
            benchmark_version="1",
            tasks=[
                {"task_id": "valid-first", "payload": {"input": "safe"}},
                {"task_id": "invalid-second", "payload": ["not", "an", "object"]},
            ],
        )
    assert executor.calls == []


def test_runner_rejects_missing_skill_content_fingerprint():
    private_pem, _ = keys()

    class MissingFingerprintExecutor:
        def execute(self, **kwargs):
            return {
                "result": {"passed": True, "quality_score": 0.8},
                "sandbox": FakeSandboxExecutor().sandbox,
            }

    with pytest.raises(ValueError, match="exact skill content SHA-256"):
        runner(MissingFingerprintExecutor(), private_pem).run_task(
            skill_id="test-skill",
            skill_revision="rev-1",
            benchmark_id="suite",
            benchmark_version="1",
            task_id="task-fingerprint",
            task_payload={},
        )


def test_runner_rejects_non_ed25519_key():
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    with pytest.raises(ValueError, match="Ed25519"):
        runner(FakeSandboxExecutor(), pem)
