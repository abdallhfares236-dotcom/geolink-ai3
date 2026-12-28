"""PostgreSQL end-to-end worker dispatch with trusted approval and budget gates."""
from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from postgres_budget_ledger import PostgreSQLBudgetLedger

pytestmark = pytest.mark.skipif(
    not os.getenv("GEOLINK_TEST_POSTGRES_URL", "").strip(),
    reason="GEOLINK_TEST_POSTGRES_URL is not configured",
)


def test_postgres_worker_dispatch_requires_task_approval_and_settles_budget(tmp_path, monkeypatch):
    from ai_task_protocol import TaskRequest
    from provider_approval import TrustedProviderApproval
    from worker_service import build_default_service

    raw_url = os.environ["GEOLINK_TEST_POSTGRES_URL"]
    parsed = make_url(raw_url)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    schema = "geolink_paid_worker_" + uuid.uuid4().hex[:12]
    admin = create_engine(parsed, future=True)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query).render_as_string(hide_password=False)

    from postgres_task_queue import PostgreSQLTaskQueue
    schema_queue = PostgreSQLTaskQueue(scoped_url, initialize=True)
    schema_queue.close()

    ledger = PostgreSQLBudgetLedger(scoped_url)
    service = None

    class FakeGateway:
        def __init__(self):
            self.calls = []

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "ok": True,
                "text": "approved worker result",
                "provider": "gemini",
                "model": kwargs.get("model_name", "gemini-2.5-flash"),
                "is_mock": False,
                "input_tokens": 12,
                "output_tokens": 8,
            }

    gateway = FakeGateway()
    approved_task_id = "approved-" + uuid.uuid4().hex[:12]
    denied_task_id = "denied-" + uuid.uuid4().hex[:12]
    mismatched_task_id = "mismatched-" + uuid.uuid4().hex[:12]
    over_budget_task_id = "over-budget-" + uuid.uuid4().hex[:12]
    project_id = "project-" + uuid.uuid4().hex[:10]

    def make_approval(task_id):
        return TrustedProviderApproval(
            approval_id="approval-" + uuid.uuid4().hex[:12],
            task_id=task_id,
            approved_by="integration-admin",
            allowed_providers=frozenset({"gemini"}),
            allow_paid_calls=True,
            allowed_models=frozenset({"gemini-2.5-flash"}),
            allow_free_calls=False,
        )

    approvals = {
        approved_task_id: make_approval(approved_task_id),
        over_budget_task_id: make_approval(over_budget_task_id),
    }

    try:
        ledger.configure_budget(
            scope_type="project", scope_id=project_id,
            limit_minor=500, currency="USD", policy_ref="integration-policy",
        )
        for task_id in (approved_task_id, denied_task_id, mismatched_task_id):
            ledger.configure_budget(
                scope_type="run", scope_id=task_id,
                limit_minor=250, currency="USD", policy_ref="integration-policy",
            )
        ledger.configure_budget(
            scope_type="run", scope_id=over_budget_task_id,
            limit_minor=1000, currency="USD", policy_ref="integration-policy",
        )

        import worker_service
        monkeypatch.setattr(worker_service, "ModelGateway", lambda: gateway)
        monkeypatch.setenv("GEOLINK_QUEUE_BACKEND", "postgresql")
        monkeypatch.setenv("GEOLINK_DATABASE_URL", scoped_url)
        monkeypatch.setenv("GEOLINK_WORKER_PROVIDER", "gemini")
        monkeypatch.setenv("GEOLINK_WORKER_ID", "postgres-paid-integration-worker")
        monkeypatch.setenv("GEMINI_API_KEY", "integration-test-only")
        monkeypatch.setenv("GEOLINK_USAGE_DB_PATH", str(tmp_path / "usage.sqlite3"))
        monkeypatch.delenv("GEOLINK_ALLOW_PAID_CALLS", raising=False)
        monkeypatch.delenv("GEOLINK_ALLOW_FREE_CALLS", raising=False)

        def resolve_approval(request):
            if request.task_id == mismatched_task_id:
                return approvals[approved_task_id]
            return approvals.get(request.task_id)

        service = build_default_service(
            budget_ledger=ledger,
            trusted_approval_resolver=resolve_approval,
            quote_resolver=lambda request, provider: {
                # The first approved task fits. The final approved task deliberately
                # exceeds the remaining project budget, but not its run-level budget.
                "amount_minor": 450 if request.task_id == over_budget_task_id else 120,
                "currency": "USD",
                "quote_ref": "quote-" + request.task_id,
            },
            settlement_resolver=lambda request, provider, result: {
                "actual_minor": 95,
                "settlement_ref": "settlement-" + request.task_id,
            },
        )
        queue = service.dispatcher.queue
        approved_request = TaskRequest(
            task_id=approved_task_id,
            task_type="ai.task",
            objective="Execute only with a task-bound approval and budget",
            preferred_provider="gemini",
            model_name="gemini-2.5-flash",
            project_id=project_id,
            idempotency_key=approved_task_id,
        )
        queue.enqueue(
            "ai.task", {"task_request": approved_request.to_dict()},
            idempotency_key=approved_task_id,
        )

        accepted = service.run_forever(max_tasks=1)
        approved_job = queue.get_by_task_id(approved_task_id)
        assert accepted["jobs_completed"] == 1
        assert approved_job["status"] == "completed"
        assert approved_job["result"]["provider"] == "gemini"
        assert len(gateway.calls) == 1
        assert ledger.summary(scope_type="project", scope_id=project_id)["spent_minor"] == 95
        assert ledger.summary(scope_type="run", scope_id=approved_task_id)["spent_minor"] == 95
        assert ledger.summary(scope_type="project", scope_id=project_id)["reserved_minor"] == 0

        denied_request = TaskRequest(
            task_id=denied_task_id,
            task_type="ai.task",
            objective="Must not execute without a matching trusted approval",
            preferred_provider="gemini",
            model_name="gemini-2.5-flash",
            project_id=project_id,
            idempotency_key=denied_task_id,
        )
        queue.enqueue(
            "ai.task", {"task_request": denied_request.to_dict()},
            idempotency_key=denied_task_id,
        )
        rejected = service.run_forever(max_tasks=1)
        denied_job = queue.get_by_task_id(denied_task_id)
        assert rejected["jobs_failed"] == 1
        assert denied_job["status"] == "failed"
        assert len(gateway.calls) == 1, "denied task must not reach the model gateway"
        assert ledger.summary(scope_type="project", scope_id=project_id)["spent_minor"] == 95
        assert ledger.summary(scope_type="run", scope_id=denied_task_id)["reserved_minor"] == 0

        mismatched_request = TaskRequest(
            task_id=mismatched_task_id,
            task_type="ai.task",
            objective="Must reject an approval bound to a different task identity",
            preferred_provider="gemini",
            model_name="gemini-2.5-flash",
            project_id=project_id,
            idempotency_key=mismatched_task_id,
        )
        queue.enqueue(
            "ai.task", {"task_request": mismatched_request.to_dict()},
            idempotency_key=mismatched_task_id,
        )
        mismatch_rejected = service.run_forever(max_tasks=1)
        mismatched_job = queue.get_by_task_id(mismatched_task_id)
        assert mismatch_rejected["jobs_failed"] == 1
        assert mismatched_job["status"] == "failed"
        assert len(gateway.calls) == 1, "task-mismatched approval must not reach the model gateway"
        assert ledger.summary(scope_type="run", scope_id=mismatched_task_id)["reserved_minor"] == 0

        over_budget_request = TaskRequest(
            task_id=over_budget_task_id,
            task_type="ai.task",
            objective="Must not execute when the project budget cannot reserve the trusted quote",
            preferred_provider="gemini",
            model_name="gemini-2.5-flash",
            project_id=project_id,
            idempotency_key=over_budget_task_id,
        )
        queue.enqueue(
            "ai.task", {"task_request": over_budget_request.to_dict()},
            idempotency_key=over_budget_task_id,
        )
        budget_rejected = service.run_forever(max_tasks=1)
        over_budget_job = queue.get_by_task_id(over_budget_task_id)
        assert budget_rejected["jobs_failed"] == 1
        assert over_budget_job["status"] == "failed"
        assert len(gateway.calls) == 1, "budget-denied task must not reach the model gateway"
        project_summary = ledger.summary(scope_type="project", scope_id=project_id)
        run_summary = ledger.summary(scope_type="run", scope_id=over_budget_task_id)
        assert project_summary["spent_minor"] == 95
        assert project_summary["reserved_minor"] == 0
        assert run_summary["spent_minor"] == 0
        assert run_summary["reserved_minor"] == 0
    finally:
        if service is not None:
            service.close()
        else:
            ledger.close()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()
