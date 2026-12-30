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


def test_snapshot_reports_queued_route_classes_without_task_payloads(monkeypatch):
    rows = [
        {"status": "queued", "route_class": "unapproved", "task_count": 7, "ready_count": 7},
        {"status": "queued", "route_class": "approved_openrouter", "task_count": 2, "ready_count": 1},
        {"status": "queued", "route_class": "approved_other", "task_count": 1, "ready_count": 1},
        {"status": "running", "route_class": "unapproved", "task_count": 3, "ready_count": 0},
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
    assert "approved.openrouter%" in engine.connection.statement
    assert "EXISTS (" in engine.connection.statement
    assert "FROM geolink_provider_approvals AS approval" in engine.connection.statement
    assert "approval.task_id" in engine.connection.statement
    assert "{task_request,task_id}" in engine.connection.statement
    assert "approval.status = 'approved'" in engine.connection.statement
    assert "approval.expires_at > EXTRACT(EPOCH FROM clock_timestamp())" in engine.connection.statement
    assert "approval.allow_free_calls IS TRUE" in engine.connection.statement
    assert "approval.allow_paid_calls IS FALSE" in engine.connection.statement
    assert "allowed_providers_json::jsonb ? 'openrouter'" in engine.connection.statement
    assert "allowed_models_json::jsonb ?" in engine.connection.statement
    assert "available_at <= EXTRACT(EPOCH FROM clock_timestamp())" in engine.connection.statement
    assert engine.disposed is True


def test_snapshot_reports_idle_worker_when_only_unapproved_tasks_exist(monkeypatch):
    engine = Engine([
        {"status": "queued", "route_class": "unapproved", "task_count": 4, "ready_count": 4},
    ])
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
