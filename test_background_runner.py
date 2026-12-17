import pytest
from types import SimpleNamespace

import background_runner
from background_application import BackgroundApplication
from background_runner import load_factory


@pytest.mark.parametrize("spec", ["", "module", ":factory", "module:", "bad-name:factory", "module:bad-name", "a..b:factory"])
def test_factory_specification_must_be_a_trusted_python_import_path(spec):
    with pytest.raises(ValueError):
        load_factory(spec)


def test_factory_must_resolve_to_a_callable():
    with pytest.raises(TypeError, match="not callable"):
        load_factory("json:loads_not_a_real_function")


def test_factory_loader_resolves_standard_library_callable():
    factory = load_factory("json:loads")
    assert callable(factory)


def test_shutdown_signal_during_factory_startup_closes_resources_without_starting_runtime(monkeypatch):
    handlers = {}
    monkeypatch.setattr(background_runner.signal, "signal",
                        lambda signum, handler: handlers.__setitem__(signum, handler))
    monkeypatch.setattr(background_runner.os, "getenv",
                        lambda name, default="": "test_module:factory")

    closed = []
    runtime_calls = []
    worker = SimpleNamespace(close=lambda: closed.append(True))
    runtime = SimpleNamespace(
        run_forever=lambda: runtime_calls.append("run"),
        health_snapshot=lambda: {"status": "not_started"},
        request_stop=lambda: runtime_calls.append("stop"),
    )
    app = BackgroundApplication(
        runtime=runtime,
        planning=object(),
        planning_service=object(),
        worker_service=worker,
        team_manager=object(),
        team_id="test-team",
    )

    def factory():
        handlers[background_runner.signal.SIGTERM](None, None)
        return app

    monkeypatch.setattr(background_runner, "load_factory", lambda _spec: factory)

    assert background_runner.main() == 0
    assert closed == [True]
    assert runtime_calls == []
