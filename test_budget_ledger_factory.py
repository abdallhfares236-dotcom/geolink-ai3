import pytest
from budget_ledger import BudgetLedger
from budget_ledger_factory import create_budget_ledger_from_environment

def test_budget_factory_defaults_to_durable_sqlite(tmp_path):
    ledger=create_budget_ledger_from_environment({"GEOLINK_BUDGET_DB_PATH":str(tmp_path/"budget.sqlite3")})
    assert isinstance(ledger,BudgetLedger)

def test_budget_factory_selects_postgres_for_cloud_database(monkeypatch):
    import postgres_budget_ledger
    class FakePostgres:
        def __init__(self,url): self.url=url
    monkeypatch.setattr(postgres_budget_ledger,"PostgreSQLBudgetLedger",FakePostgres)
    ledger=create_budget_ledger_from_environment({
        "GEOLINK_DATABASE_URL":"postgresql+psycopg://user:pass@db.example/geolink",
        "GEOLINK_BUDGET_LEDGER_BACKEND":"auto",
    })
    assert isinstance(ledger,FakePostgres)
    assert ledger.url.startswith("postgresql+psycopg://")

def test_budget_factory_explicit_sqlite_overrides_database_url(tmp_path):
    ledger=create_budget_ledger_from_environment({
        "GEOLINK_BUDGET_LEDGER_BACKEND":"sqlite",
        "GEOLINK_DATABASE_URL":"postgresql://db.example/geolink",
        "GEOLINK_BUDGET_DB_PATH":str(tmp_path/"budget.sqlite3"),
    })
    assert isinstance(ledger,BudgetLedger)

def test_budget_factory_fails_closed_for_missing_postgres_url():
    with pytest.raises(RuntimeError,match="requires GEOLINK_DATABASE_URL"):
        create_budget_ledger_from_environment({"GEOLINK_BUDGET_LEDGER_BACKEND":"postgresql"})

def test_budget_factory_rejects_memory_database_and_unknown_backend():
    with pytest.raises(ValueError,match="durable file"):
        create_budget_ledger_from_environment({"GEOLINK_BUDGET_DB_PATH":":memory:"})
    with pytest.raises(ValueError,match="must be auto"):
        create_budget_ledger_from_environment({"GEOLINK_BUDGET_LEDGER_BACKEND":"remote"})
