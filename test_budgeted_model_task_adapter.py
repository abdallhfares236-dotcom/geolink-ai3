import pytest

from budget_ledger import BudgetLedger
from budgeted_model_task_adapter import create_budgeted_model_task_handler
from model_task_adapter import ModelTaskExecutionError, create_model_task_handler
from provider_approval import TrustedProviderApproval
from provider_registry import ProviderRegistry


class FakeGateway:
    def __init__(self, response=None, error=None):
        self.response = response or {
            "ok": True, "text": "Paid model result", "provider": "gemini",
            "is_mock": False, "input_tokens": 10, "output_tokens": 5,
        }
        self.error = error
        self.calls = []

    def generate(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


def payload(**changes):
    request = {
        "task_id": "task-budget-1", "task_type": "research.web",
        "objective": "Research safely", "project_id": "project-budget-1",
        "preferred_provider": "gemini",
    }
    request.update(changes)
    return {"task_request": request}


def dependencies(tmp_path, *, gateway=None, quote=None, settlement=None, ledger_class=BudgetLedger):
    gateway = gateway or FakeGateway()
    ledger = ledger_class(str(tmp_path / "budgeted.sqlite3"))
    ledger.configure_budget(
        scope_type="project", scope_id="project-budget-1",
        limit_minor=1000, currency="USD", policy_ref="policy-1",
    )
    ledger.configure_budget(
        scope_type="run", scope_id="task-budget-1",
        limit_minor=500, currency="USD", policy_ref="policy-1",
    )
    approval = TrustedProviderApproval(
        "approval-budget-1", "task-budget-1", "operator-1",
        frozenset({"gemini", "mock", "ollama", "local", "offline"}), True,
    )
    registry = ProviderRegistry(environ={"GEMINI_API_KEY": "configured"})
    inner = create_model_task_handler(
        gateway, default_provider="mock", trusted_approval=approval,
        allow_paid_calls=True, provider_registry=registry,
    )
    wrapped = create_budgeted_model_task_handler(
        inner, ledger=ledger, provider_registry=registry,
        trusted_approval=approval,
        quote_resolver=quote or (lambda req, provider: {
            "amount_minor": 100, "currency": "USD", "quote_ref": "quote-1",
        }),
        settlement_resolver=settlement or (lambda req, provider, result: {
            "actual_minor": 80, "settlement_ref": "settlement-1",
        }),
    )
    return wrapped, ledger, gateway


def test_paid_call_reserves_then_settles_project_and_run_budgets(tmp_path):
    handler, ledger, gateway = dependencies(tmp_path)
    result = handler(payload(), context=None)
    assert result["status"] == "completed"
    assert len(gateway.calls) == 1
    project = ledger.summary(scope_type="project", scope_id="project-budget-1")
    run = ledger.summary(scope_type="run", scope_id="task-budget-1")
    assert project["reserved_minor"] == 0 and project["spent_minor"] == 80
    assert run["reserved_minor"] == 0 and run["spent_minor"] == 80


def test_missing_project_budget_fails_before_provider_call(tmp_path):
    handler, ledger, gateway = dependencies(tmp_path)
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(payload(project_id=None), context=None)
    assert exc.value.error_code == "budget.project_scope_required"
    assert gateway.calls == []


def test_untrusted_legacy_budget_field_is_not_treated_as_a_quote(tmp_path):
    handler, ledger, gateway = dependencies(tmp_path)
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(payload(budget=0.01), context=None)
    assert exc.value.error_code == "budget.use_trusted_quote_policy"
    assert gateway.calls == []


def test_missing_or_invalid_quote_blocks_paid_call(tmp_path):
    handler, ledger, gateway = dependencies(
        tmp_path, quote=lambda req, provider: {"amount_minor": 10, "currency": "USD"}
    )
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(payload(), context=None)
    assert exc.value.error_code == "budget.invalid_trusted_quote"
    assert gateway.calls == []


def test_insufficient_budget_blocks_paid_call(tmp_path):
    handler, ledger, gateway = dependencies(
        tmp_path, quote=lambda req, provider: {
            "amount_minor": 600, "currency": "USD", "quote_ref": "quote-large",
        }
    )
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(payload(), context=None)
    assert exc.value.error_code == "budget.reservation_denied"
    assert gateway.calls == []


def test_ambiguous_provider_exception_keeps_reservation_and_disables_retry(tmp_path):
    handler, ledger, gateway = dependencies(tmp_path, gateway=FakeGateway(error=TimeoutError()))
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(payload(), context=None)
    assert exc.value.error_code == "model.provider_outcome_ambiguous"
    assert exc.value.retryable is False
    summary = ledger.summary(scope_type="project", scope_id="project-budget-1")
    assert summary["reserved_minor"] == 100
    assert summary["spent_minor"] == 0


def test_settlement_failure_keeps_reservation_and_disables_retry(tmp_path):
    handler, ledger, gateway = dependencies(
        tmp_path, settlement=lambda req, provider, result: (_ for _ in ()).throw(RuntimeError())
    )
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(payload(), context=None)
    assert exc.value.error_code == "budget.settlement_pending"
    assert exc.value.retryable is False
    assert ledger.summary(scope_type="project", scope_id="project-budget-1")["reserved_minor"] == 100


def test_task_payload_cannot_select_unapproved_provider(tmp_path):
    handler, ledger, gateway = dependencies(tmp_path)
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(payload(preferred_provider="openai"), context=None)
    assert exc.value.error_code == "model.provider_policy_denied"
    assert gateway.calls == []


def test_local_mock_task_bypasses_money_reservation(tmp_path):
    gateway = FakeGateway({
        "ok": True, "text": "Local result", "provider": "mock", "is_mock": True,
    })
    handler, ledger, gateway = dependencies(tmp_path, gateway=gateway)
    result = handler(payload(preferred_provider="mock"), context=None)
    assert result["status"] == "completed"
    assert ledger.summary(scope_type="project", scope_id="project-budget-1")["spent_minor"] == 0


def test_trusted_resolvers_are_required():
    with pytest.raises(TypeError):
        create_budgeted_model_task_handler(
            lambda p, c: {}, ledger=object(), provider_registry=object(),
            trusted_approval=object(), quote_resolver=None, settlement_resolver=None,
        )


def test_missing_explicit_provider_is_blocked_before_wrapped_default_can_run(tmp_path):
    handler, ledger, gateway = dependencies(tmp_path)
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(payload(preferred_provider=None), context=None)
    assert exc.value.error_code == "task.explicit_provider_required"
    assert gateway.calls == []


def test_database_failure_during_post_call_settlement_is_non_retryable(tmp_path):
    class BrokenSettleLedger(BudgetLedger):
        def settle(self, *args, **kwargs):
            raise OSError("simulated storage failure")

    handler, ledger, gateway = dependencies(tmp_path, ledger_class=BrokenSettleLedger)
    with pytest.raises(ModelTaskExecutionError) as exc:
        handler(payload(), context=None)
    assert exc.value.error_code == "budget.settlement_pending"
    assert exc.value.retryable is False
    assert len(gateway.calls) == 1
    assert ledger.summary(scope_type="project", scope_id="project-budget-1")["reserved_minor"] == 100


def test_task_scoped_approval_resolver_reserves_and_settles_each_task(tmp_path):
    gateway = FakeGateway()
    ledger = BudgetLedger(str(tmp_path / "dynamic-approval.sqlite3"))
    ledger.configure_budget(
        scope_type="project", scope_id="project-budget-1",
        limit_minor=1000, currency="USD", policy_ref="policy-1",
    )
    ledger.configure_budget(
        scope_type="run", scope_id="task-budget-1",
        limit_minor=500, currency="USD", policy_ref="policy-1",
    )
    ledger.configure_budget(
        scope_type="run", scope_id="task-budget-2",
        limit_minor=500, currency="USD", policy_ref="policy-1",
    )
    approvals = []

    def resolve(request):
        approvals.append(request.task_id)
        return TrustedProviderApproval(
            "approval-" + request.task_id, request.task_id, "policy-service",
            frozenset({"gemini"}), True,
        )

    registry = ProviderRegistry(environ={"GEMINI_API_KEY": "configured"})
    inner = create_model_task_handler(
        gateway, default_provider="mock", allow_paid_calls=True,
        trusted_approval_resolver=resolve, provider_registry=registry,
    )
    wrapped = create_budgeted_model_task_handler(
        inner, ledger=ledger, provider_registry=registry,
        trusted_approval_resolver=resolve,
        quote_resolver=lambda req, provider: {
            "amount_minor": 100, "currency": "USD", "quote_ref": "quote-" + req.task_id,
        },
        settlement_resolver=lambda req, provider, result: {
            "actual_minor": 80, "settlement_ref": "settle-" + req.task_id,
        },
    )
    first = wrapped(payload(), context=None)
    second_payload = payload()
    second_payload["task_request"]["task_id"] = "task-budget-2"
    second = wrapped(second_payload, context=None)
    assert first["status"] == second["status"] == "completed"
    assert ledger.summary(scope_type="project", scope_id="project-budget-1")["spent_minor"] == 160
    assert approvals == ["task-budget-1", "task-budget-2"]


def test_dynamic_approval_resolver_allows_local_mock_without_reservation(tmp_path):
    gateway = FakeGateway({
        "ok": True, "text": "Local result", "provider": "mock", "is_mock": True,
    })
    ledger = BudgetLedger(str(tmp_path / "mock-no-approval.sqlite3"))
    registry = ProviderRegistry(environ={})
    inner = create_model_task_handler(
        gateway, default_provider="mock", allow_paid_calls=True,
        trusted_approval_resolver=lambda request: None,
        provider_registry=registry,
    )
    wrapped = create_budgeted_model_task_handler(
        inner, ledger=ledger, provider_registry=registry,
        trusted_approval_resolver=lambda request: None,
        quote_resolver=lambda request, provider: {},
        settlement_resolver=lambda request, provider, result: {},
    )
    result = wrapped(payload(preferred_provider="mock"), context=None)
    assert result["status"] == "completed"
    assert gateway.calls[0]["provider"] == "mock"


def test_approved_openrouter_free_call_skips_monetary_budget(tmp_path):
    gateway = FakeGateway({
        "ok": True, "text": "Free model result", "provider": "openrouter",
        "model": "openai/gpt-oss-20b:free", "is_mock": False,
    })
    ledger = BudgetLedger(str(tmp_path / "free-no-budget.sqlite3"))
    approval = TrustedProviderApproval(
        "approval-free-task", "task-budget-1", "operator-1",
        frozenset({"openrouter"}), False, True,
    )
    registry = ProviderRegistry(environ={"OPENROUTER_API_KEY": "configured"})
    inner = create_model_task_handler(
        gateway, default_provider="mock", trusted_approval=approval,
        provider_registry=registry,
    )
    wrapped = create_budgeted_model_task_handler(
        inner, ledger=ledger, provider_registry=registry,
        trusted_approval=approval,
        quote_resolver=lambda req, provider: (_ for _ in ()).throw(AssertionError("free route must not quote")),
        settlement_resolver=lambda req, provider, result: (_ for _ in ()).throw(AssertionError("free route must not settle")),
    )
    result = wrapped(payload(
        preferred_provider="openrouter",
        model_name="openai/gpt-oss-20b:free",
        project_id=None,
    ), context=None)
    assert result["status"] == "completed"
    assert gateway.calls[0]["provider"] == "openrouter"
    assert gateway.calls[0]["model_name"] == "openai/gpt-oss-20b:free"


def test_openrouter_paid_model_is_denied_before_gateway_and_without_fallback(tmp_path):
    gateway = FakeGateway()
    ledger = BudgetLedger(str(tmp_path / "free-paid-denied.sqlite3"))
    approval = TrustedProviderApproval(
        "approval-free-task-2", "task-budget-1", "operator-1",
        frozenset({"openrouter"}), True, True,
    )
    registry = ProviderRegistry(environ={"OPENROUTER_API_KEY": "configured"})
    inner = create_model_task_handler(
        gateway, default_provider="mock", trusted_approval=approval,
        provider_registry=registry,
    )
    wrapped = create_budgeted_model_task_handler(
        inner, ledger=ledger, provider_registry=registry,
        trusted_approval=approval,
        quote_resolver=lambda req, provider: {"amount_minor": 10, "currency": "USD", "quote_ref": "q"},
        settlement_resolver=lambda req, provider, result: {"actual_minor": 10, "settlement_ref": "s"},
    )
    with pytest.raises(ModelTaskExecutionError) as exc:
        wrapped(payload(preferred_provider="openrouter", model_name="openai/gpt-4o"), context=None)
    assert exc.value.error_code == "model.provider_policy_denied"
    assert gateway.calls == []
