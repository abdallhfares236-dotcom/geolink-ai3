import pytest

from budget_ledger import BudgetConflict, BudgetLedger, BudgetUnavailable


def setup(ledger):
    ledger.configure_budget(
        scope_type="project", scope_id="project-1",
        limit_minor=1000, currency="USD", policy_ref="policy-1",
    )
    ledger.configure_budget(
        scope_type="run", scope_id="run-1",
        limit_minor=600, currency="USD", policy_ref="policy-1",
    )


def reserve(ledger, reservation_id="reservation-1", amount=400):
    return ledger.reserve(
        reservation_id=reservation_id, task_id="task-1",
        scopes={"project": "project-1", "run": "run-1"},
        amount_minor=amount, currency="USD", quote_ref="quote-verified-1",
    )


def test_reservation_is_atomic_across_project_and_run_budgets(tmp_path):
    ledger = BudgetLedger(str(tmp_path / "budgets.sqlite3"))
    setup(ledger)
    reserve(ledger)
    assert ledger.summary(scope_type="project", scope_id="project-1")["reserved_minor"] == 400
    assert ledger.summary(scope_type="run", scope_id="run-1")["available_minor"] == 200


def test_insufficient_or_missing_budget_fails_closed(tmp_path):
    ledger = BudgetLedger(str(tmp_path / "budgets.sqlite3"))
    setup(ledger)
    with pytest.raises(BudgetUnavailable):
        reserve(ledger, amount=700)
    with pytest.raises(BudgetUnavailable):
        ledger.reserve(
            reservation_id="missing-budget", task_id="task-2",
            scopes={"project": "unknown-project"}, amount_minor=10,
            currency="USD", quote_ref="quote-2",
        )


def test_reservation_idempotency_and_conflicting_reuse(tmp_path):
    ledger = BudgetLedger(str(tmp_path / "budgets.sqlite3"))
    setup(ledger)
    first = reserve(ledger)
    second = reserve(ledger)
    assert first == second
    with pytest.raises(BudgetConflict):
        reserve(ledger, amount=300)


def test_settlement_releases_reserve_and_records_actual_usage(tmp_path):
    ledger = BudgetLedger(str(tmp_path / "budgets.sqlite3"))
    setup(ledger)
    reserve(ledger)
    settled = ledger.settle("reservation-1", actual_minor=350, settlement_ref="provider-bill-1")
    assert settled["state"] == "settled"
    summary = ledger.summary(scope_type="project", scope_id="project-1")
    assert summary["reserved_minor"] == 0
    assert summary["spent_minor"] == 350


def test_actual_overrun_is_recorded_without_hiding_budget_breach(tmp_path):
    ledger = BudgetLedger(str(tmp_path / "budgets.sqlite3"))
    setup(ledger)
    reserve(ledger, amount=300)
    settled = ledger.settle("reservation-1", actual_minor=450, settlement_ref="provider-bill-2")
    assert settled["state"] == "settled_overrun"
    assert ledger.summary(scope_type="run", scope_id="run-1")["over_budget"] is False
    reserve(ledger, reservation_id="reservation-2", amount=150)
    over = ledger.settle("reservation-2", actual_minor=250, settlement_ref="provider-bill-3")
    assert over["state"] == "settled_overrun"
    assert ledger.summary(scope_type="run", scope_id="run-1")["over_budget"] is True


def test_release_is_idempotent_but_only_for_reserved_work(tmp_path):
    ledger = BudgetLedger(str(tmp_path / "budgets.sqlite3"))
    setup(ledger)
    reserve(ledger)
    assert ledger.release("reservation-1", reason_code="provider.not_started")["state"] == "released"
    assert ledger.release("reservation-1", reason_code="provider.not_started")["state"] == "released"
    with pytest.raises(BudgetConflict):
        ledger.settle("reservation-1", actual_minor=0, settlement_ref="bill-1")


def test_settlement_is_idempotent_and_conflicting_replay_is_rejected(tmp_path):
    ledger = BudgetLedger(str(tmp_path / "budgets.sqlite3"))
    setup(ledger)
    reserve(ledger)
    first = ledger.settle("reservation-1", actual_minor=350, settlement_ref="bill-1")
    assert ledger.settle("reservation-1", actual_minor=350, settlement_ref="bill-1") == first
    with pytest.raises(BudgetConflict):
        ledger.settle("reservation-1", actual_minor=300, settlement_ref="bill-2")


def test_budget_limit_cannot_be_reduced_below_committed_amounts(tmp_path):
    ledger = BudgetLedger(str(tmp_path / "budgets.sqlite3"))
    setup(ledger)
    reserve(ledger, amount=300)
    with pytest.raises(BudgetConflict):
        ledger.configure_budget(
            scope_type="project", scope_id="project-1",
            limit_minor=200, currency="USD", policy_ref="policy-2",
        )


def test_currency_and_amount_validation(tmp_path):
    ledger = BudgetLedger(str(tmp_path / "budgets.sqlite3"))
    setup(ledger)
    with pytest.raises(ValueError):
        reserve(ledger, amount=True)
    with pytest.raises(ValueError):
        ledger.reserve(
            reservation_id="bad-currency", task_id="task-2",
            scopes={"project": "project-1"}, amount_minor=10,
            currency="usd", quote_ref="quote-3",
        )
    with pytest.raises(BudgetConflict):
        ledger.configure_budget(
            scope_type="project", scope_id="project-1",
            limit_minor=1000, currency="EUR", policy_ref="policy-3",
        )


def test_settlement_rejects_sqlite_integer_overflow_atomically(tmp_path):
    ledger = BudgetLedger(str(tmp_path / "budgets.sqlite3"))
    ledger.configure_budget(
        scope_type="project", scope_id="project-1",
        limit_minor=9_000_000_000_000_000_000, currency="USD", policy_ref="policy-1",
    )
    ledger.reserve(
        reservation_id="overflow-1", task_id="task-1",
        scopes={"project": "project-1"}, amount_minor=1,
        currency="USD", quote_ref="quote-1",
    )
    ledger.settle("overflow-1", actual_minor=1, settlement_ref="bill-1")
    ledger.reserve(
        reservation_id="overflow-2", task_id="task-2",
        scopes={"project": "project-1"}, amount_minor=1,
        currency="USD", quote_ref="quote-2",
    )
    with pytest.raises(BudgetConflict):
        ledger.settle(
            "overflow-2", actual_minor=9_000_000_000_000_000_000,
            settlement_ref="bill-2",
        )
    summary = ledger.summary(scope_type="project", scope_id="project-1")
    assert summary["spent_minor"] == 1
    assert summary["reserved_minor"] == 1
