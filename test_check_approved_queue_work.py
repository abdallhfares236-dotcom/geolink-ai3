import json

import pytest

import scripts.check_approved_queue_work as probe


class Result:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return self

    def all(self):
        return self.rows


class Connection:
    def __init__(self, rows):
        self.rows = rows
        self.statement = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, statement):
        self.statement = str(statement)
        return Result(self.rows)


class Engine:
    def __init__(self, rows):
        self.connection = Connection(rows)
        self.disposed = False

    def connect(self):
        return self.connection

    def dispose(self):
        self.disposed = True


def _row(*, status="queued", task_type="ai.task.general", available_at=1000,
         approval_status=None, approval_expires_at=None, allow_free_calls=None,
         allow_paid_calls=None, allowed_providers_json=None,
         allowed_models_json=None, task_model=None, now_epoch=2000):
    return {
        "status": status,
        "task_type": task_type,
        "available_at": available_at,
        "approval_status": approval_status,
        "approval_expires_at": approval_expires_at,
        "allow_free_calls": allow_free_calls,
        "allow_paid_calls": allow_paid_calls,
        "allowed_providers_json": allowed_providers_json,
        "allowed_models_json": allowed_models_json,
        "task_model": task_model,
        "now_epoch": now_epoch,
    }


def test_snapshot_reports_queued_route_classes_without_task_payloads(monkeypatch):
    rows = [
        *[_row() for _ in range(7)],
        _row(
            task_type="ai.task.approved.openrouter",
            approval_status="approved",
            approval_expires_at=3000,
            allow_free_calls=True,
            allow_paid_calls=False,
            allowed_providers_json='["openrouter"]',
            allowed_models_json='["model-a:free"]',
            task_model="model-a:free",
        ),
        _row(
            task_type="ai.task.approved.openrouter",
            approval_status="approved",
            approval_expires_at=3000,
            allow_free_calls=True,
            allow_paid_calls=False,
            allowed_providers_json='["openrouter"]',
            allowed_models_json='["model-b:free"]',
            task_model="model-b:free",
            available_at=2500,
        ),
        _row(task_type="ai.task.approved.gemini"),
        _row(status="running"),
        _row(status="running"),
        _row(status="running"),
    ]
    engine = Engine(rows)
    captured = {}

    def create_engine(url, **kwargs):
        captured["url"] = url
        return engine

    monkeypatch.setattr(probe, "create_engine", create_engine)
    snapshot = probe.queue_readiness_snapshot("postgresql://user:pass@db.example/geolink")

    assert captured["url"].startswith("postgresql+psycopg://")
    assert snapshot["queued_total"] == 10
    assert snapshot["queued_unapproved"] == 7
    assert snapshot["queued_approved_other"] == 1
    assert snapshot["queued_approved_openrouter"] == 2
    assert snapshot["ready_approved_openrouter"] == 1
    assert snapshot["has_ready_approved_openrouter_work"] is True
    assert "payload" not in json.dumps(snapshot)
    assert "task_type" not in json.dumps(snapshot)
    assert "JOIN geolink_provider_approvals" in engine.connection.statement
    assert "EXTRACT(EPOCH FROM clock_timestamp()) AS now_epoch" in engine.connection.statement
    assert engine.disposed is True


def test_snapshot_reports_idle_worker_when_only_unapproved_tasks_exist(monkeypatch):
    engine = Engine([_row() for _ in range(4)])
    monkeypatch.setattr(probe, "create_engine", lambda *_args, **_kwargs: engine)

    snapshot = probe.queue_readiness_snapshot("postgresql+psycopg://test")

    assert snapshot["queued_unapproved"] == 4
    assert snapshot["ready_approved_openrouter"] == 0
    assert snapshot["has_ready_approved_openrouter_work"] is False
    assert probe.has_ready_approved_work("postgresql+psycopg://test") is False


def test_probe_rejects_missing_and_non_postgresql_urls(monkeypatch):
    monkeypatch.setattr(
        probe, "create_engine",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not connect")),
    )
    with pytest.raises(ValueError):
        probe.queue_readiness_snapshot("")
    with pytest.raises(ValueError):
        probe.queue_readiness_snapshot("sqlite:///local.db")


def test_main_writes_boolean_and_aggregate_outputs_for_github_actions(monkeypatch, tmp_path, capsys):
    output = tmp_path / "github-output.txt"
    snapshot = {
        "groups": [],
        "queued_total": 5,
        "queued_unapproved": 4,
        "queued_approved_other": 0,
        "queued_approved_openrouter": 1,
        "ready_approved_openrouter": 1,
        "has_ready_approved_openrouter_work": True,
    }
    monkeypatch.setenv("GEOLINK_DATABASE_URL", "postgresql+psycopg://test")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(probe, "queue_readiness_snapshot", lambda _url: snapshot)

    assert probe.main() == 0
    assert output.read_text(encoding="utf-8") == (
        "has_work=true\n"
        "queued_total=5\n"
        "queued_unapproved=4\n"
        "queued_approved_openrouter=1\n"
        "ready_approved_openrouter=1\n"
    )
    assert '"event": "queue_readiness"' in capsys.readouterr().out
