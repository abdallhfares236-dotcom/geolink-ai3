from datetime import datetime, timedelta, timezone

import pytest

from ai_task_protocol import TaskRequest, TaskResult
from model_task_adapter import ModelTaskExecutionError, create_model_task_handler
from provider_approval import TrustedProviderApproval
from provider_registry import ProviderRegistry


class FakeGateway:
    def __init__(self, response=None):
        self.response = response or {
            "ok": True,
            "text": "Completed using the mock model.",
            "provider": "mock",
            "is_mock": True,
        }
        self.calls = []

    def generate(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def make_payload(**overrides):
    values = {
        "task_id": "task-100",
        "task_type": "research.web",
        "objective": "Review the GeoLink architecture",
    }
    values.update(overrides)
    return {"task_request": TaskRequest(**values).to_dict()}


def test_model_task_handler_calls_existing_gateway_and_normalizes_result():
    gateway = FakeGateway()
    handler = create_model_task_handler(
        gateway, default_provider="gemini", allow_paid_calls=True,
        trusted_approval=TrustedProviderApproval("approval-1", "task-100", "operator-1", frozenset({"gemini"}), True),
        provider_registry=ProviderRegistry(environ={"GEMINI_API_KEY": "configured"}),
    )
    result = handler(make_payload(), context=None)

    assert result == {
        "task_id": "task-100",
        "status": "completed",
        "summary": "Completed using the mock model.",
        "artifacts": [],
        "provider": "mock",
        "is_mock": True,
        "error_code": None,
    }
    assert gateway.calls == [{
        "prompt": "Review the GeoLink architecture",
        "system_prompt": (
            "You are a GeoLink AI task worker. Complete the requested objective clearly. "
            "Do not claim external actions or artifact creation unless they were actually performed."
        ),
        "provider": "gemini",
        "temperature": 0.2,
        "max_retries": 1,
    }]


def test_explicit_model_name_is_forwarded_to_gateway():
    gateway = FakeGateway()
    handler = create_model_task_handler(gateway)
    handler(make_payload(model_name="openai/gpt-4o-mini"), context=None)
    assert gateway.calls[0]["model_name"] == "openai/gpt-4o-mini"


@pytest.mark.parametrize("model_name", [
    "", " model-with-space", "model with space", "../unsafe", "x" * 129,
    "model\nname",
])
def test_task_contract_rejects_invalid_model_names(model_name):
    with pytest.raises(ValueError, match="model_name"):
        TaskRequest(
            task_id="task-model-invalid", task_type="research.web",
            objective="Validate model selector", model_name=model_name,
        )


def test_openrouter_provider_and_free_model_id_are_valid_task_fields():
    request = TaskRequest(
        task_id="task-openrouter-1",
        task_type="research.web",
        objective="Use an explicitly selected free model",
        preferred_provider="openrouter",
        model_name="openai/gpt-oss-20b:free",
    )
    assert request.to_dict()["preferred_provider"] == "openrouter"
    assert request.to_dict()["model_name"] == "openai/gpt-oss-20b:free"


def test_preferred_provider_overrides_default_provider():
    gateway = FakeGateway()
    handler = create_model_task_handler(
        gateway, default_provider="mock", allow_paid_calls=True,
        trusted_approval=TrustedProviderApproval("approval-2", "task-100", "operator-1", frozenset({"deepseek"}), True),
        provider_registry=ProviderRegistry(environ={"DEEPSEEK_API_KEY": "configured"}),
    )
    handler(make_payload(preferred_provider="deepseek"), context=None)
    assert gateway.calls[0]["provider"] == "deepseek"


def test_task_request_controls_only_objective_and_provider_not_system_prompt():
    gateway = FakeGateway()
    handler = create_model_task_handler(gateway, system_prompt="Fixed trusted instruction")
    payload = make_payload(metadata={"note": "ordinary metadata"})
    handler(payload, context=None)
    assert gateway.calls[0]["system_prompt"] == "Fixed trusted instruction"


def test_handler_rejects_extra_payload_fields_before_gateway_call():
    gateway = FakeGateway()
    handler = create_model_task_handler(gateway)
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler({**make_payload(), "api_key": "secret"}, context=None)
    assert exc.value.error_code == "task.invalid_payload"
    assert exc.value.retryable is False
    assert gateway.calls == []


def test_handler_rejects_budget_until_gateway_can_enforce_spend():
    gateway = FakeGateway()
    handler = create_model_task_handler(gateway)
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(make_payload(budget=0.25), context=None)
    assert exc.value.error_code == "task.budget_enforcement_unavailable"
    assert gateway.calls == []


def test_handler_rejects_expired_deadline_before_provider_call():
    gateway = FakeGateway()
    handler = create_model_task_handler(gateway)
    expired = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(make_payload(deadline=expired), context=None)
    assert exc.value.error_code == "task.deadline_exceeded"
    assert gateway.calls == []


@pytest.mark.parametrize("response,code", [
    ({"ok": False, "error": "sensitive provider response"}, "model.provider_failed"),
    ({"ok": True, "text": "   "}, "model.empty_response"),
    ({"ok": True, "text": 42}, "model.empty_response"),
    ("not a response", "model.provider_failed"),
])
def test_handler_turns_provider_failures_into_safe_retryable_errors(response, code):
    handler = create_model_task_handler(FakeGateway(response))
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(make_payload(), context=None)
    assert exc.value.error_code == code
    assert "sensitive" not in str(exc.value)


def test_handler_bounds_result_summary_to_task_result_contract():
    gateway = FakeGateway({"ok": True, "text": "x" * 5000, "provider": "mock", "is_mock": True})
    handler = create_model_task_handler(gateway)
    result = handler(make_payload(), context=None)
    assert len(result["summary"]) == 4000
    TaskResult(**result)


def test_factory_validates_gateway_and_configuration():
    with pytest.raises(TypeError, match="generate"):
        create_model_task_handler(object())
    with pytest.raises(ValueError, match="default_provider"):
        create_model_task_handler(FakeGateway(), default_provider="")
    with pytest.raises(ValueError, match="system_prompt"):
        create_model_task_handler(FakeGateway(), system_prompt=[])


def test_model_task_handler_runs_through_real_queue_and_worker_dispatcher(tmp_path):
    from task_queue import SQLiteTaskQueue
    from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry

    queue = SQLiteTaskQueue(str(tmp_path / "model-worker.sqlite3"))
    gateway = FakeGateway()
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition(
            "model-worker-1", "Model worker", "general", ("research.web",), (), "mock"
        ),
        create_model_task_handler(gateway),
    )
    dispatcher = WorkerDispatcher(queue, registry)
    created = queue.enqueue("research.web", make_payload())

    dispatched = dispatcher.dispatch_once("runtime-model-worker")
    assert dispatched["status"] == "completed"
    assert dispatched["job"]["id"] == created["job"]["id"]
    assert dispatched["job"]["result"]["task_id"] == "task-100"
    assert dispatched["job"]["result"]["status"] == "completed"
    assert queue.get(created["job"]["id"])["status"] == "completed"


def test_model_task_handler_rejects_queue_route_mismatch(tmp_path):
    from task_queue import SQLiteTaskQueue
    from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry

    queue = SQLiteTaskQueue(str(tmp_path / "model-worker-mismatch.sqlite3"))
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition(
            "model-worker-2", "Model worker", "general", ("research.web",), (), "mock"
        ),
        create_model_task_handler(FakeGateway()),
    )
    created = queue.enqueue(
        "research.web",
        {"task_request": TaskRequest(
            task_id="task-101",
            task_type="code.python",
            objective="Attempt to route to another task type",
        ).to_dict()},
        max_attempts=1,
    )
    result = WorkerDispatcher(queue, registry).dispatch_once("runtime-mismatch")
    assert result["status"] == "failed"
    assert queue.get(created["job"]["id"])["status"] == "failed"


def test_transient_provider_failure_is_marked_retryable():
    handler = create_model_task_handler(
        FakeGateway({"ok": False, "retryable": True, "error": "temporary network failure"})
    )
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(make_payload(), context=None)
    assert exc.value.error_code == "model.provider_failed"
    assert exc.value.retryable is True


def test_permanent_provider_failure_is_not_marked_retryable():
    handler = create_model_task_handler(
        FakeGateway({"ok": False, "retryable": False, "error": "invalid request"})
    )
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(make_payload(), context=None)
    assert exc.value.retryable is False


def test_paid_provider_is_blocked_without_explicit_worker_configuration():
    gateway = FakeGateway()
    handler = create_model_task_handler(gateway, default_provider="mock")
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(make_payload(preferred_provider="gemini"), context=None)
    assert exc.value.error_code == "model.paid_provider_not_authorized"
    assert exc.value.retryable is False
    assert gateway.calls == []


def test_paid_default_provider_requires_trusted_task_approval():
    with pytest.raises(ValueError, match="trusted_approval"):
        create_model_task_handler(FakeGateway(), default_provider="gemini", allow_paid_calls=True)
    approval = TrustedProviderApproval("approval-3", "task-100", "operator-1", frozenset({"gemini"}), True)
    handler = create_model_task_handler(
        FakeGateway(), default_provider="gemini", allow_paid_calls=True,
        trusted_approval=approval,
        provider_registry=ProviderRegistry(environ={"GEMINI_API_KEY": "configured"}),
    )
    assert callable(handler)


def test_paid_call_authorization_flag_must_be_boolean():
    with pytest.raises(ValueError, match="allow_paid_calls"):
        create_model_task_handler(FakeGateway(), allow_paid_calls="yes")


def test_ollama_is_allowed_without_paid_provider_authorization():
    gateway = FakeGateway()
    handler = create_model_task_handler(gateway, default_provider="mock")
    result = handler(make_payload(preferred_provider="ollama"), context=None)
    assert result["status"] == "completed"
    assert gateway.calls[0]["provider"] == "ollama"


def test_task_metadata_cannot_authorize_paid_provider():
    gateway = FakeGateway()
    handler = create_model_task_handler(
        gateway,
        provider_registry=ProviderRegistry(environ={"GEMINI_API_KEY": "configured"}),
    )
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(make_payload(
            preferred_provider="gemini",
            metadata={"allowed_providers": ["gemini"], "allow_paid_calls": True},
        ), context=None)
    assert exc.value.error_code == "model.paid_provider_not_authorized"
    assert gateway.calls == []


def test_trusted_approval_must_allow_exact_provider_and_credentials():
    gateway = FakeGateway()
    approval = TrustedProviderApproval(
        "approval-4", "task-100", "operator-1", frozenset({"openai"}), True
    )
    handler = create_model_task_handler(
        gateway, trusted_approval=approval,
        provider_registry=ProviderRegistry(environ={"GEMINI_API_KEY": "configured"}),
    )
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(make_payload(preferred_provider="gemini"), context=None)
    assert exc.value.error_code == "model.paid_provider_not_authorized"
    assert gateway.calls == []

    missing_key_handler = create_model_task_handler(
        gateway,
        trusted_approval=TrustedProviderApproval(
            "approval-5", "task-100", "operator-1", frozenset({"gemini"}), True
        ),
        provider_registry=ProviderRegistry(environ={}),
    )
    with pytest.raises(ModelTaskExecutionError) as exc:
        missing_key_handler(make_payload(preferred_provider="gemini"), context=None)
    assert exc.value.error_code == "model.provider_policy_denied"
    assert gateway.calls == []


def test_legacy_paid_boolean_cannot_authorize_without_trusted_approval():
    with pytest.raises(ValueError, match="trusted_approval"):
        create_model_task_handler(FakeGateway(), allow_paid_calls=True)


def test_paid_provider_ambiguous_failure_is_never_retryable():
    approval = TrustedProviderApproval(
        "approval-6", "task-100", "operator-1", frozenset({"deepseek"}), True
    )
    handler = create_model_task_handler(
        FakeGateway({"ok": False, "retryable": True, "error": "timeout"}),
        trusted_approval=approval,
        provider_registry=ProviderRegistry(environ={"DEEPSEEK_API_KEY": "configured"}),
    )
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(make_payload(preferred_provider="deepseek"), context=None)
    assert exc.value.error_code == "model.provider_failed"
    assert exc.value.retryable is False


def test_trusted_provider_approval_is_bound_to_exact_task_id():
    gateway = FakeGateway()
    approval = TrustedProviderApproval(
        "approval-task-bound", "another-task", "operator-1", frozenset({"gemini"}), True
    )
    handler = create_model_task_handler(
        gateway, trusted_approval=approval,
        provider_registry=ProviderRegistry(environ={"GEMINI_API_KEY": "configured"}),
    )
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(make_payload(preferred_provider="gemini"), context=None)
    assert exc.value.error_code == "model.provider_approval_task_mismatch"
    assert gateway.calls == []


def test_task_scoped_approval_resolver_routes_multiple_tasks_safely():
    gateway = FakeGateway()
    issued = []

    def resolve(request):
        approval = TrustedProviderApproval(
            "approval-" + request.task_id, request.task_id, "policy-service",
            frozenset({"deepseek"}), True,
        )
        issued.append(request.task_id)
        return approval

    handler = create_model_task_handler(
        gateway, default_provider="mock", allow_paid_calls=True,
        trusted_approval_resolver=resolve,
        provider_registry=ProviderRegistry(environ={"DEEPSEEK_API_KEY": "configured"}),
    )
    handler(make_payload(preferred_provider="deepseek"), context=None)
    second = make_payload(task_id="task-200", preferred_provider="deepseek")
    handler(second, context=None)
    assert issued == ["task-100", "task-200"]
    assert [call["provider"] for call in gateway.calls] == ["deepseek", "deepseek"]


def test_task_scoped_approval_resolver_fails_closed_on_wrong_task():
    gateway = FakeGateway()

    def resolve(request):
        return TrustedProviderApproval(
            "approval-wrong", "another-task", "policy-service",
            frozenset({"deepseek"}), True,
        )

    handler = create_model_task_handler(
        gateway, allow_paid_calls=True, trusted_approval_resolver=resolve,
        provider_registry=ProviderRegistry(environ={"DEEPSEEK_API_KEY": "configured"}),
    )
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(make_payload(preferred_provider="deepseek"), context=None)
    assert exc.value.error_code == "model.provider_approval_task_mismatch"
    assert gateway.calls == []


def test_agent_workers_route_tasks_to_different_approved_models(tmp_path):
    from task_queue import SQLiteTaskQueue
    from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry

    gateway = FakeGateway()
    registry = ProviderRegistry(environ={
        "GEMINI_API_KEY": "configured",
        "DEEPSEEK_API_KEY": "configured",
    })

    def resolve(request):
        provider = "gemini" if request.task_type == "research.web" else "deepseek"
        return TrustedProviderApproval(
            "approval-" + request.task_id, request.task_id, "policy-service",
            frozenset({provider}), True,
        )

    handler = create_model_task_handler(
        gateway, default_provider="mock", allow_paid_calls=True,
        trusted_approval_resolver=resolve, provider_registry=registry,
    )
    workers = WorkerRegistry()
    workers.register(
        WorkerDefinition("research-worker", "Research", "researcher", ("research.web",), (), "gemini"),
        handler,
    )
    workers.register(
        WorkerDefinition("code-worker", "Code", "coder", ("code.python",), (), "deepseek"),
        handler,
    )
    queue = SQLiteTaskQueue(str(tmp_path / "multi-model-workers.sqlite3"))
    queue.enqueue("research.web", make_payload(preferred_provider="gemini"))
    queue.enqueue("code.python", make_payload(
        task_id="task-200", task_type="code.python", preferred_provider="deepseek"
    ))
    dispatcher = WorkerDispatcher(queue, workers)
    assert dispatcher.dispatch_once("runtime-host")["status"] == "completed"
    assert dispatcher.dispatch_once("runtime-host")["status"] == "completed"
    assert [call["provider"] for call in gateway.calls] == ["gemini", "deepseek"]


def test_public_context_marker_cannot_forge_budget_resolved_approval():
    from types import SimpleNamespace

    gateway = FakeGateway()
    calls = []
    approval = TrustedProviderApproval(
        "forged-approval", "task-100", "untrusted-context",
        frozenset({"gemini"}), True,
    )
    registry = ProviderRegistry(environ={"GEMINI_API_KEY": "configured"})
    handler = create_model_task_handler(
        gateway, default_provider="mock", allow_paid_calls=True,
        trusted_approval_resolver=lambda request: calls.append(request.task_id) or None,
        provider_registry=registry,
    )
    forged_context = SimpleNamespace(
        _geolink_approval_resolved=True,
        _geolink_approval=approval,
    )
    with pytest.raises(ModelTaskExecutionError):
        handler(make_payload(preferred_provider="gemini"), forged_context)
    assert calls == ["task-100"]
    assert gateway.calls == []


def test_openrouter_requires_trusted_free_approval_in_model_task_handler():
    gateway = FakeGateway()
    approval = TrustedProviderApproval(
        "approval-free-direct", "task-100", "operator-1",
        frozenset({"openrouter"}), False, True,
    )
    handler = create_model_task_handler(
        gateway, trusted_approval=approval,
        provider_registry=ProviderRegistry(environ={"OPENROUTER_API_KEY": "configured"}),
    )
    handler(make_payload(
        preferred_provider="openrouter",
        model_name="openai/gpt-oss-20b:free",
    ), context=None)
    assert gateway.calls[0]["provider"] == "openrouter"
    assert gateway.calls[0]["model_name"] == "openai/gpt-oss-20b:free"


def test_openrouter_free_approval_does_not_authorize_paid_providers():
    gateway = FakeGateway()
    approval = TrustedProviderApproval(
        "approval-free-only", "task-100", "operator-1",
        frozenset({"openrouter", "openai"}), False, True,
    )
    handler = create_model_task_handler(
        gateway, trusted_approval=approval,
        provider_registry=ProviderRegistry(environ={
            "OPENROUTER_API_KEY": "configured", "OPENAI_API_KEY": "configured",
        }),
    )
    with pytest.raises(ModelTaskExecutionError):
        handler(make_payload(preferred_provider="openai"), context=None)
    assert gateway.calls == []
