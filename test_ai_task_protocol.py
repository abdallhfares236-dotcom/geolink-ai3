import math

import pytest

from ai_task_protocol import (
    TaskRequest,
    TaskResult,
    validate_task_request,
    validate_task_result,
    validate_task_payload,
)


def test_task_request_accepts_and_normalizes_valid_contract():
    request = validate_task_request({
        "task_id": "task-001",
        "project_id": "project-01",
        "task_type": "research.web",
        "objective": "Compare durable queue options",
        "requested_capabilities": ["web-search", "source-review"],
        "preferred_provider": "gemini",
        "budget": 2,
        "deadline": "2026-12-17T12:30:00+03:00",
        "idempotency_key": "project-01:research-1",
        "metadata": {"priority": "normal", "attempt": 1},
    })

    assert isinstance(request, TaskRequest)
    assert request.budget == 2.0
    assert request.requested_capabilities == ("web-search", "source-review")
    assert request.to_dict()["requested_capabilities"] == ["web-search", "source-review"]


@pytest.mark.parametrize("field,value", [
    ("task_id", ""),
    ("task_id", "bad id with spaces"),
    ("task_type", "Research"),
    ("objective", "  "),
    ("preferred_provider", "unknown-provider"),
    ("budget", True),
    ("budget", math.nan),
    ("budget", math.inf),
    ("deadline", "2026-12-17T12:30:00"),
    ("idempotency_key", "contains spaces"),
])
def test_task_request_rejects_invalid_contract_fields(field, value):
    payload = {
        "task_id": "task-002",
        "task_type": "research.web",
        "objective": "Inspect the current architecture",
    }
    payload[field] = value
    with pytest.raises(ValueError):
        TaskRequest(**payload)


def test_task_request_rejects_duplicate_or_invalid_capabilities():
    base = {
        "task_id": "task-003",
        "task_type": "research.web",
        "objective": "Inspect architecture",
    }
    with pytest.raises(ValueError, match="duplicates"):
        TaskRequest(**base, requested_capabilities=["web", "web"])
    with pytest.raises(ValueError, match="invalid or excessive"):
        TaskRequest(**base, requested_capabilities=["contains spaces"])


@pytest.mark.parametrize("metadata", [
    {"api_key": "do-not-store"},
    {"nested": {"Authorization": "Bearer example"}},
    {"bad_number": math.nan},
    {"unsupported": object()},
    {"too_deep": {"a": {"b": {"c": {"d": {"e": {"f": "x"}}}}}}},
])
def test_task_request_rejects_unsafe_metadata(metadata):
    with pytest.raises(ValueError):
        TaskRequest(
            task_id="task-004",
            task_type="plan",
            objective="Create a safe plan",
            metadata=metadata,
        )


def test_task_request_rejects_metadata_over_size_limit():
    with pytest.raises(ValueError, match="16 KiB"):
        TaskRequest(
            task_id="task-005",
            task_type="plan",
            objective="Create a plan",
            metadata={"notes": ["x" * 4000 for _ in range(5)]},
        )


def test_task_result_accepts_completed_provider_and_artifacts():
    result = validate_task_result({
        "task_id": "task-001",
        "status": "completed",
        "summary": "Reviewed three candidate designs",
        "artifacts": ["docs/design.md", "commit:abc123"],
        "provider": "mock",
        "is_mock": True,
    })

    assert isinstance(result, TaskResult)
    assert result.to_dict()["artifacts"] == ["docs/design.md", "commit:abc123"]


@pytest.mark.parametrize("payload", [
    {"task_id": "task-006", "status": "completed"},
    {"task_id": "task-006", "status": "failed", "summary": "failed"},
    {"task_id": "task-006", "status": "unknown"},
    {"task_id": "task-006", "status": "completed", "summary": "ok", "is_mock": "false"},
    {"task_id": "task-006", "status": "completed", "summary": "ok", "provider": "custom"},
    {"task_id": "task-006", "status": "completed", "summary": "ok", "error_code": "Unsafe code"},
])
def test_task_result_rejects_invalid_contract(payload):
    with pytest.raises(ValueError):
        TaskResult(**payload)


def test_failed_result_requires_safe_error_code():
    result = TaskResult(
        task_id="task-007",
        status="failed",
        summary="Provider request failed",
        error_code="provider.unavailable",
    )
    assert result.error_code == "provider.unavailable"


def test_validators_reject_non_mapping_inputs():
    with pytest.raises(TypeError):
        validate_task_request("not a request")
    with pytest.raises(TypeError):
        validate_task_result("not a result")



def test_task_request_model_name_round_trips_through_serialization():
    request = TaskRequest(
        task_id="task-model-route", task_type="ai.task",
        objective="Route to an explicitly selected model",
        preferred_provider="gemini", model_name="gemini-2.5-flash",
    )
    restored = validate_task_request(request.to_dict())
    assert restored.model_name == "gemini-2.5-flash"
    assert restored.to_dict()["model_name"] == "gemini-2.5-flash"


@pytest.mark.parametrize("model_name", ["", "model name", "bad?query", "x" * 129])
def test_task_request_rejects_invalid_model_names(model_name):
    with pytest.raises(ValueError, match="model_name"):
        TaskRequest(
            task_id="task-model-invalid", task_type="ai.task",
            objective="Reject invalid model id", model_name=model_name,
        )



def test_task_payload_accepts_only_valid_planner_correlation_metadata():
    request = TaskRequest(
        task_id="task-planner-envelope", task_type="ai.task",
        objective="Validate planner correlation fields",
    )
    payload = {
        "task_request": request.to_dict(),
        "_geolink": {
            "team_id": "research-team",
            "run_id": "goal-1-r1",
            "step_id": "step-a",
            "depends_on": ["step-root"],
        },
    }
    assert validate_task_payload(payload).task_id == request.task_id


@pytest.mark.parametrize("metadata", [
    {"team_id": "team", "run_id": "run", "step_id": "step"},
    {"team_id": "team", "run_id": "run", "step_id": "step", "depends_on": ["bad id"]},
    {"team_id": "team", "run_id": "run", "step_id": "step", "depends_on": ["root", "root"]},
    {"team_id": "team", "run_id": "run", "step_id": "step", "depends_on": [], "admin": True},
])
def test_task_payload_rejects_invalid_planner_metadata(metadata):
    request = TaskRequest(
        task_id="task-planner-envelope-invalid", task_type="ai.task",
        objective="Reject invalid planner correlation fields",
    )
    with pytest.raises(ValueError):
        validate_task_payload({"task_request": request.to_dict(), "_geolink": metadata})
