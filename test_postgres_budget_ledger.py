"""Integration tests require a dedicated disposable PostgreSQL database."""
import os
import threading
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from budget_ledger import BudgetConflict, BudgetUnavailable
from postgres_budget_ledger import PostgreSQLBudgetLedger


@pytest.fixture
def pg_ledger():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    schema = "geolink_budget_test_" + uuid.uuid4().hex[:12]
    parsed = make_url(url)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    admin = create_engine(parsed, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped = parsed.set(query=query)
    ledger = PostgreSQLBudgetLedger(scoped.render_as_string(hide_password=False))
    try:
        yield ledger
    finally:
        ledger.close()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_postgres_ledger_reserves_and_settles_atomically(pg_ledger):
    pg_ledger.configure_budget(scope_type="project", scope_id="project-a",
                               limit_minor=500, currency="USD", policy_ref="policy-a")
    pg_ledger.configure_budget(scope_type="run", scope_id="run-a",
                               limit_minor=300, currency="USD", policy_ref="policy-a")
    reservation = pg_ledger.reserve(
        reservation_id="reserve-a", task_id="task-a",
        scopes={"project": "project-a", "run": "run-a"},
        amount_minor=200, currency="USD", quote_ref="quote-a",
    )
    assert reservation["state"] == "reserved"
    settled = pg_ledger.settle("reserve-a", actual_minor=250, settlement_ref="settle-a")
    assert settled["state"] == "settled_overrun"
    assert pg_ledger.settle("reserve-a", actual_minor=250, settlement_ref="settle-a")["state"] == "settled_overrun"
    assert pg_ledger.summary(scope_type="project", scope_id="project-a")["spent_minor"] == 250


def test_postgres_ledger_rejects_conflicting_idempotency_replay(pg_ledger):
    pg_ledger.configure_budget(scope_type="project", scope_id="project-b",
                               limit_minor=500, currency="USD", policy_ref="policy-b")
    args = dict(reservation_id="reserve-b", task_id="task-b",
                scopes={"project": "project-b"}, amount_minor=100,
                currency="USD", quote_ref="quote-b")
    pg_ledger.reserve(**args)
    with pytest.raises(BudgetConflict):
        pg_ledger.reserve(**{**args, "amount_minor": 200})


def test_postgres_ledger_serializes_concurrent_reservations(pg_ledger):
    pg_ledger.configure_budget(scope_type="project", scope_id="project-c",
                               limit_minor=300, currency="USD", policy_ref="policy-c")
    successes = []
    lock = threading.Lock()

    def reserve(index):
        try:
            result = pg_ledger.reserve(
                reservation_id=f"reserve-c-{index}", task_id=f"task-c-{index}",
                scopes={"project": "project-c"}, amount_minor=100,
                currency="USD", quote_ref=f"quote-c-{index}",
            )
            with lock:
                successes.append(result["reservation_id"])
        except BudgetUnavailable:
            pass

    threads = [threading.Thread(target=reserve, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(successes) == 3
    summary = pg_ledger.summary(scope_type="project", scope_id="project-c")
    assert summary["reserved_minor"] == 300
    assert summary["available_minor"] == 0


def test_postgres_ledger_duplicate_reservation_is_idempotent_under_race(pg_ledger):
    pg_ledger.configure_budget(scope_type="project", scope_id="project-d",
                               limit_minor=100, currency="USD", policy_ref="policy-d")
    results = []
    errors = []
    lock = threading.Lock()

    def reserve():
        try:
            result = pg_ledger.reserve(
                reservation_id="reserve-d", task_id="task-d",
                scopes={"project": "project-d"}, amount_minor=100,
                currency="USD", quote_ref="quote-d",
            )
            with lock:
                results.append(result["reservation_id"])
        except Exception as exc:
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=reserve) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == 6
    assert errors == []
    assert pg_ledger.summary(scope_type="project", scope_id="project-d")["reserved_minor"] == 100


def test_postgres_budget_ledger_integrates_with_model_task_gate(pg_ledger):
    from budgeted_model_task_adapter import create_budgeted_model_task_handler
    from model_task_adapter import create_model_task_handler
    from provider_approval import TrustedProviderApproval
    from provider_registry import ProviderRegistry

    class ActiveWorkerLeaseContext:
        def __init__(self):
            self.confirmations = 0

        def ensure_lease(self):
            self.confirmations += 1

    class Gateway:
        def generate(self, **kwargs):
            return {
                "ok": True, "text": "approved result", "provider": "gemini",
                "is_mock": False, "input_tokens": 10, "output_tokens": 5,
            }

    pg_ledger.configure_budget(scope_type="project", scope_id="pg-project",
                               limit_minor=500, currency="USD", policy_ref="pg-policy")
    pg_ledger.configure_budget(scope_type="run", scope_id="pg-budget-task",
                               limit_minor=300, currency="USD", policy_ref="pg-policy")
    approval = TrustedProviderApproval(
        "pg-approval", "pg-budget-task", "policy-service", frozenset({"gemini"}), True,
        allowed_models=frozenset({"gemini-2.5-flash"}),
    )
    registry = ProviderRegistry(environ={"GEMINI_API_KEY": "configured"})
    inner = create_model_task_handler(
        Gateway(), allow_paid_calls=True, trusted_approval=approval,
        provider_registry=registry,
    )
    handler = create_budgeted_model_task_handler(
        inner, ledger=pg_ledger, provider_registry=registry, trusted_approval=approval,
        quote_resolver=lambda request, provider: {
            "amount_minor": 100, "currency": "USD", "quote_ref": "pg-quote",
        },
        settlement_resolver=lambda request, provider, result: {
            "actual_minor": 75, "settlement_ref": "pg-settlement",
        },
    )
    context = ActiveWorkerLeaseContext()
    result = handler({"task_request": {
        "task_id": "pg-budget-task", "task_type": "research.web",
        "objective": "Research", "project_id": "pg-project", "preferred_provider": "gemini",
    }}, context=context)
    assert context.confirmations == 2
    assert result["status"] == "completed"
    assert pg_ledger.summary(scope_type="project", scope_id="pg-project")["spent_minor"] == 75


def test_postgres_budget_release_is_idempotent(pg_ledger):
    pg_ledger.configure_budget(scope_type="project", scope_id="project-release",
                               limit_minor=200, currency="USD", policy_ref="policy-release")
    pg_ledger.reserve(
        reservation_id="reserve-release", task_id="task-release",
        scopes={"project": "project-release"}, amount_minor=100,
        currency="USD", quote_ref="quote-release",
    )
    first = pg_ledger.release("reserve-release", reason_code="verified_no_charge")
    replay = pg_ledger.release("reserve-release", reason_code="verified_no_charge")
    assert first["state"] == replay["state"] == "released"
    assert pg_ledger.summary(scope_type="project", scope_id="project-release")["reserved_minor"] == 0
