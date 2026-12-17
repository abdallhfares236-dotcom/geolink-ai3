import pytest

from external_task_protocol import (
    ExternalTaskEnvelope, ExternalTaskError, ExternalTaskResultEnvelope,
    validate_external_result, validate_external_task,
)

def request(**overrides):
    value = {
        "task_id": "task-101", "task_type": "research.web",
        "objective": "Compare queue backends",
        "idempotency_key": "idem-task-101",
    }
    value.update(overrides)
    return value

def envelope(**overrides):
    value = {
        "correlation_id": "corr-101", "idempotency_key": "idem-envelope-101",
        "actor_id": "operator-1", "created_at": "2026-12-17T12:00:00Z",
        "request": request(), "input_artifacts": ["artifact:brief-1"],
        "provenance": {"source": "geolink", "revision": "r1"},
    }
    value.update(overrides)
    return value

def test_external_task_round_trips_versioned_contract():
    parsed = validate_external_task(envelope())
    encoded = parsed.to_dict()
    assert encoded["schema_version"] == "1.0"
    assert encoded["request"]["task_id"] == "task-101"
    assert encoded["input_artifacts"] == ["artifact:brief-1"]

@pytest.mark.parametrize("changes", [
    {"correlation_id": "bad id"},
    {"actor_id": ""},
    {"schema_version": "99.0"},
    {"created_at": "2026-12-17T12:00:00"},
    {"idempotency_key": "bad key with spaces"},
    {"request": request(idempotency_key=None)},
    {"input_artifacts": ["bad artifact ref with spaces"]},
    {"provenance": {"api_key": "never"}},
])
def test_external_task_rejects_invalid_or_secret_data(changes):
    with pytest.raises((ValueError, TypeError)):
        validate_external_task(envelope(**changes))

def test_external_result_round_trips_usage_and_provenance():
    result = validate_external_result({
        "correlation_id": "corr-101", "task_id": "task-101",
        "status": "completed", "completed_at": "2026-12-17T12:10:00Z",
        "provider_id": "gemini", "summary": "Compared three options",
        "artifacts": ["report:queue-options"],
        "usage": {"input_tokens": 120, "output_tokens": 60},
        "provenance": {"adapter": "mock-adapter", "attempt": 1},
    })
    assert result.to_dict()["usage"]["input_tokens"] == 120
    assert result.to_dict()["artifacts"] == ["report:queue-options"]

def test_failed_result_requires_structured_safe_error():
    with pytest.raises(ValueError):
        ExternalTaskResultEnvelope(
            correlation_id="corr-102", task_id="task-102", status="failed",
            completed_at="2026-12-17T12:00:00Z",
        )
    result = ExternalTaskResultEnvelope(
        correlation_id="corr-102", task_id="task-102", status="failed",
        completed_at="2026-12-17T12:00:00Z",
        error=ExternalTaskError("provider.timeout", "Provider request timed out", False),
    )
    assert result.to_dict()["error"]["code"] == "provider.timeout"

@pytest.mark.parametrize("usage", [
    {"access_token": "never"}, {"nested": {"client_secret": "never"}},
    {"cost": float("nan")}, {"unsupported": object()},
])
def test_external_result_rejects_secret_or_non_json_usage(usage):
    with pytest.raises(ValueError):
        ExternalTaskResultEnvelope(
            correlation_id="corr-103", task_id="task-103", status="completed",
            completed_at="2026-12-17T12:00:00Z", summary="done", usage=usage,
        )

def test_result_rejects_error_on_non_failed_status():
    with pytest.raises(ValueError):
        ExternalTaskResultEnvelope(
            correlation_id="corr-104", task_id="task-104", status="completed",
            completed_at="2026-12-17T12:00:00Z", summary="done",
            error={"code": "task.failed", "message": "failed"},
        )


@pytest.mark.parametrize("usage", [
    {"input_tokens": -1}, {"output_tokens": True},
    {"latency_ms": float("nan")}, {"api_key": "never"},
    {"provider_payload": {"ok": True}},
])
def test_usage_accepts_only_safe_measured_fields(usage):
    with pytest.raises(ValueError):
        ExternalTaskResultEnvelope(
            correlation_id="corr-105", task_id="task-105", status="completed",
            completed_at="2026-12-17T12:00:00Z", summary="done", usage=usage,
        )


def test_usage_accepts_non_negative_token_counts_and_latency():
    result = ExternalTaskResultEnvelope(
        correlation_id="corr-106", task_id="task-106", status="completed",
        completed_at="2026-12-17T12:00:00Z", summary="done",
        usage={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15, "latency_ms": 12.5},
    )
    assert result.to_dict()["usage"]["total_tokens"] == 15


def test_artifact_references_reject_path_traversal():
    with pytest.raises(ValueError):
        validate_external_task(envelope(input_artifacts=["../../private/key"]))


def test_completed_result_requires_summary():
    with pytest.raises(ValueError):
        ExternalTaskResultEnvelope(
            correlation_id="corr-107", task_id="task-107", status="completed",
            completed_at="2026-12-17T12:00:00Z",
        )
