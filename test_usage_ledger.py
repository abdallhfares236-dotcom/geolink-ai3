import pytest

from usage_ledger import UsageLedger, UsageLedgerError


def test_records_usage_without_inventing_cost(tmp_path):
    ledger = UsageLedger(str(tmp_path / "usage.sqlite3"))
    event = ledger.record(
        event_id="task-001", task_id="task-001", provider="openai",
        model="gpt-test", input_tokens=12, output_tokens=8,
        latency_ms=125.5, is_mock=False,
    )
    assert event["total_tokens"] == 20
    assert event["estimated_cost"] is None
    assert event["is_mock"] is False


def test_event_id_is_idempotent(tmp_path):
    ledger = UsageLedger(str(tmp_path / "usage.sqlite3"))
    first = ledger.record(event_id="same", provider="mock", is_mock=True)
    second = ledger.record(event_id="same", provider="openai", is_mock=False)
    assert first == second
    assert ledger.summary()["calls"] == 1


def test_mock_and_live_usage_are_separated(tmp_path):
    ledger = UsageLedger(str(tmp_path / "usage.sqlite3"))
    ledger.record(event_id="mock-1", provider="mock", is_mock=True)
    ledger.record(event_id="live-1", provider="gemini", input_tokens=3, output_tokens=4)
    summary = ledger.summary()
    assert summary["calls"] == 2
    assert summary["mock_calls"] == 1
    assert summary["live_calls"] == 1
    assert summary["total_tokens"] == 7


@pytest.mark.parametrize("value", [-1, True, 1.5, "10"])
def test_rejects_invalid_token_counts(tmp_path, value):
    ledger = UsageLedger(str(tmp_path / "usage.sqlite3"))
    with pytest.raises(UsageLedgerError):
        ledger.record(event_id="bad", provider="test", input_tokens=value)


def test_rejects_non_finite_latency(tmp_path):
    ledger = UsageLedger(str(tmp_path / "usage.sqlite3"))
    with pytest.raises(UsageLedgerError):
        ledger.record(event_id="bad", provider="test", latency_ms=float("nan"))


def test_requires_file_backed_database():
    with pytest.raises(ValueError):
        UsageLedger(":memory:")

def test_usage_persists_after_connection_closes_and_ledger_reopens(tmp_path):
    database = str(tmp_path / "usage.sqlite3")
    first_ledger = UsageLedger(database)
    first_ledger.record(
        event_id="persistent-event", task_id="persistent-task",
        provider="gemini", input_tokens=9, output_tokens=6,
    )

    reopened_ledger = UsageLedger(database)
    summary = reopened_ledger.summary()
    assert summary["calls"] == 1
    assert summary["input_tokens"] == 9
    assert summary["output_tokens"] == 6
    assert summary["total_tokens"] == 15
