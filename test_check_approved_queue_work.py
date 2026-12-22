import pytest

import scripts.check_approved_queue_work as probe


class Result:
    def __init__(self, value):
        self.value = value

    def scalar_one(self):
        return self.value


class Connection:
    def __init__(self, value):
        self.value = value
        self.statement = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, statement):
        self.statement = str(statement)
        return Result(self.value)


class Engine:
    def __init__(self, value):
        self.connection = Connection(value)
        self.disposed = False

    def connect(self):
        return self.connection

    def dispose(self):
        self.disposed = True


@pytest.mark.parametrize("value", [True, False])
def test_probe_checks_only_ready_approved_openrouter_queue_rows(monkeypatch, value):
    engine = Engine(value)
    captured = {}

    def create_engine(url, **kwargs):
        captured["url"] = url
        return engine

    monkeypatch.setattr(probe, "create_engine", create_engine)
    assert probe.has_ready_approved_work("postgresql://user:pass@db.example/geolink") is value
    assert captured["url"].startswith("postgresql+psycopg://")
    assert "approved.openrouter%" in engine.connection.statement
    assert "available_at <= EXTRACT(EPOCH FROM clock_timestamp())" in engine.connection.statement
    assert engine.disposed is True


def test_probe_rejects_missing_and_non_postgresql_urls(monkeypatch):
    monkeypatch.setattr(
        probe, "create_engine",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must not connect")),
    )
    with pytest.raises(ValueError):
        probe.has_ready_approved_work("")
    with pytest.raises(ValueError):
        probe.has_ready_approved_work("sqlite:///local.db")


def test_main_writes_boolean_output_for_github_actions(monkeypatch, tmp_path):
    output = tmp_path / "github-output.txt"
    monkeypatch.setenv("GEOLINK_DATABASE_URL", "postgresql+psycopg://test")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(probe, "has_ready_approved_work", lambda _url: True)
    assert probe.main() == 0
    assert output.read_text(encoding="utf-8") == "has_work=true\n"
