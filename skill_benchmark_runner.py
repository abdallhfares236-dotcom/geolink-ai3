"""Execute benchmark tasks through an approved sandbox adapter and sign provenance.

The adapter is an explicitly trusted deployment boundary. It must execute the
selected approved skill revision in an isolated container and return measured
sandbox metadata plus `skill_content_sha256`, the digest of the exact skill bytes
mounted for that execution. This module validates the digest and signs it into
the attestation; it does not treat portable skill instructions as executable code.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from typing import Any, Iterable, Protocol

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


class SkillSandboxExecutor(Protocol):
    """Trusted adapter to a separately hardened container execution service."""

    def execute(
        self,
        *,
        skill_id: str,
        skill_revision: str,
        task_id: str,
        task_payload: dict[str, Any],
        timeout_seconds: float,
    ) -> dict[str, Any]: ...


_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$")
_IMAGE_DIGEST = re.compile(r"^sha256:[a-f0-9]{64}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_ATTESTATION_SCHEMA = "geolink.skill-benchmark-attestation.v1"


def _canonical_bytes(value: dict[str, Any]) -> bytes:
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("attestation values must be finite JSON data") from exc


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes({"value": value})).hexdigest()


def _identifier(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"{name} must be a non-empty bounded identifier")
    return value


def _load_private_key(pem: bytes) -> Ed25519PrivateKey:
    if not isinstance(pem, bytes) or not pem:
        raise ValueError("an Ed25519 private key in PEM format is required")
    try:
        key = serialization.load_pem_private_key(pem, password=None)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid Ed25519 private key PEM") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("benchmark signing key must use Ed25519")
    return key


def _validate_sandbox_metadata(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("sandbox metadata is required")
    executor_id = _identifier(value.get("executor_id"), "executor_id")
    execution_id = _identifier(value.get("execution_id"), "execution_id")
    isolation = value.get("isolation")
    if isolation != "container":
        raise PermissionError("benchmark execution requires container isolation")
    image_digest = value.get("image_digest")
    if not isinstance(image_digest, str) or not _IMAGE_DIGEST.fullmatch(image_digest):
        raise ValueError("sandbox image must be pinned by a sha256 digest")
    if value.get("network_access") is not False:
        raise PermissionError("benchmark sandbox network access must be disabled")
    if value.get("read_only_rootfs") is not True:
        raise PermissionError("benchmark sandbox root filesystem must be read-only")
    cpu_limit = value.get("cpu_limit")
    if isinstance(cpu_limit, bool) or not isinstance(cpu_limit, (int, float)):
        raise ValueError("sandbox cpu_limit must be numeric")
    if not math.isfinite(float(cpu_limit)) or not 0 < float(cpu_limit) <= 8:
        raise ValueError("sandbox cpu_limit is outside the allowed range")
    memory_limit_mb = value.get("memory_limit_mb")
    if isinstance(memory_limit_mb, bool) or not isinstance(memory_limit_mb, int):
        raise ValueError("sandbox memory_limit_mb must be an integer")
    if not 64 <= memory_limit_mb <= 4096:
        raise ValueError("sandbox memory_limit_mb is outside the allowed range")
    return {
        "executor_id": executor_id,
        "execution_id": execution_id,
        "isolation": isolation,
        "image_digest": image_digest,
        "network_access": False,
        "read_only_rootfs": True,
        "cpu_limit": float(cpu_limit),
        "memory_limit_mb": memory_limit_mb,
    }


class SkillBenchmarkRunner:
    """Run approved benchmark tasks through a trusted isolated executor."""

    def __init__(
        self,
        executor: SkillSandboxExecutor,
        *,
        runner_id: str,
        operator_id: str,
        signing_key_id: str,
        signing_private_key_pem: bytes,
        timeout_seconds: float = 120.0,
    ) -> None:
        if not callable(getattr(executor, "execute", None)):
            raise TypeError("executor must implement execute")
        self.executor = executor
        self.runner_id = _identifier(runner_id, "runner_id")
        self.operator_id = _identifier(operator_id, "operator_id")
        self.signing_key_id = _identifier(signing_key_id, "signing_key_id")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
            raise ValueError("timeout_seconds must be numeric")
        if not math.isfinite(float(timeout_seconds)) or not 1 <= float(timeout_seconds) <= 900:
            raise ValueError("timeout_seconds must be between 1 and 900")
        self.timeout_seconds = float(timeout_seconds)
        self._private_key = _load_private_key(signing_private_key_pem)

    def run_task(
        self,
        *,
        skill_id: str,
        skill_revision: str,
        benchmark_id: str,
        benchmark_version: str,
        task_id: str,
        task_payload: dict[str, Any],
    ) -> dict[str, Any]:
        skill_id = _identifier(skill_id, "skill_id")
        skill_revision = _identifier(skill_revision, "skill_revision")
        benchmark_id = _identifier(benchmark_id, "benchmark_id")
        benchmark_version = _identifier(benchmark_version, "benchmark_version")
        task_id = _identifier(task_id, "task_id")
        if not isinstance(task_payload, dict):
            raise ValueError("task_payload must be a JSON object")
        # Validate before crossing the execution boundary; payloads are data only.
        payload_digest = _digest(task_payload)
        execution = self.executor.execute(
            skill_id=skill_id,
            skill_revision=skill_revision,
            task_id=task_id,
            task_payload=task_payload,
            timeout_seconds=self.timeout_seconds,
        )
        if not isinstance(execution, dict):
            raise ValueError("sandbox executor returned an invalid result")
        result = execution.get("result")
        if not isinstance(result, dict):
            raise ValueError("sandbox result must be a JSON object")
        skill_content_sha256 = execution.get("skill_content_sha256")
        if not isinstance(skill_content_sha256, str) or not _SHA256.fullmatch(skill_content_sha256):
            raise ValueError("sandbox executor must attest the exact skill content SHA-256")
        result_digest = _digest(result)
        sandbox = _validate_sandbox_metadata(execution.get("sandbox"))
        attestation = {
            "schema": _ATTESTATION_SCHEMA,
            "runner_id": self.runner_id,
            "operator_id": self.operator_id,
            "signing_key_id": self.signing_key_id,
            "skill_id": skill_id,
            "skill_revision": skill_revision,
            "skill_content_sha256": skill_content_sha256,
            "benchmark_id": benchmark_id,
            "benchmark_version": benchmark_version,
            "task_id": task_id,
            "task_payload_sha256": payload_digest,
            "result_sha256": result_digest,
            "sandbox": sandbox,
            "issued_at": datetime.now(timezone.utc).isoformat(),
        }
        signature = self._private_key.sign(_canonical_bytes(attestation))
        signed = {
            **attestation,
            "signature_algorithm": "Ed25519",
            "signature": base64.b64encode(signature).decode("ascii"),
        }
        return {
            "result": result,
            "attestation": signed,
            "verification_status": "signed_runner_attestation",
        }

    def run_suite(
        self,
        *,
        skill_id: str,
        skill_revision: str,
        benchmark_id: str,
        benchmark_version: str,
        tasks: Iterable[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        if isinstance(tasks, (str, bytes, dict)):
            raise TypeError("tasks must be an iterable of task objects")

        # Validate the complete suite before crossing the executor boundary. A
        # malformed later task must never leave earlier tasks partially executed.
        skill_id = _identifier(skill_id, "skill_id")
        skill_revision = _identifier(skill_revision, "skill_revision")
        benchmark_id = _identifier(benchmark_id, "benchmark_id")
        benchmark_version = _identifier(benchmark_version, "benchmark_version")
        prepared_tasks: list[tuple[str, dict[str, Any]]] = []
        seen: set[str] = set()
        for task in tasks:
            if not isinstance(task, dict):
                raise ValueError("each benchmark task must be an object")
            task_id = _identifier(task.get("task_id"), "task_id")
            if task_id in seen:
                raise ValueError("benchmark task IDs must be unique strings")
            seen.add(task_id)
            payload = task.get("payload", {})
            if not isinstance(payload, dict):
                raise ValueError("benchmark task payload must be a JSON object")
            _canonical_bytes({"value": payload})
            prepared_tasks.append((task_id, payload))
        if not prepared_tasks:
            raise ValueError("benchmark suite must contain at least one task")

        results: list[dict[str, Any]] = []
        for task_id, payload in prepared_tasks:
            results.append(self.run_task(
                skill_id=skill_id,
                skill_revision=skill_revision,
                benchmark_id=benchmark_id,
                benchmark_version=benchmark_version,
                task_id=task_id,
                task_payload=payload,
            ))
        return results


def verify_runner_attestation(
    attestation: dict[str, Any],
    *,
    public_key_pem: bytes,
    expected_key_id: str,
) -> bool:
    """Verify signature and schema; caller must separately trust the public key."""
    if not isinstance(attestation, dict):
        return False
    if attestation.get("schema") != _ATTESTATION_SCHEMA:
        return False
    if attestation.get("signature_algorithm") != "Ed25519":
        return False
    if attestation.get("signing_key_id") != expected_key_id:
        return False
    signature_text = attestation.get("signature")
    if not isinstance(signature_text, str):
        return False
    try:
        signature = base64.b64decode(signature_text, validate=True)
        public_key = serialization.load_pem_public_key(public_key_pem)
        if not isinstance(public_key, Ed25519PublicKey):
            return False
        unsigned = {
            key: value for key, value in attestation.items()
            if key not in {"signature", "signature_algorithm"}
        }
        public_key.verify(signature, _canonical_bytes(unsigned))
        return True
    except (ValueError, TypeError, InvalidSignature):
        return False
