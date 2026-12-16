import platform

import pytest

from sandbox_runtime import SandboxPolicy, SandboxRunner


def test_sandbox_policy_rejects_unsafe_limits():
    with pytest.raises(ValueError):
        SandboxRunner(SandboxPolicy(timeout_seconds=0))
    with pytest.raises(ValueError):
        SandboxRunner(SandboxPolicy(max_output_bytes=2 * 1024 * 1024))


def test_sandbox_fails_closed_when_bubblewrap_is_missing(monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr("sandbox_runtime.shutil.which", lambda name: None)
    runner = SandboxRunner()
    assert runner.inspect()["available"] is False
    result = runner.run_python("print('must not run')")
    assert result["status"] == "unavailable"
    assert result["error"] == "bwrap_not_installed"


def test_sandbox_rejects_oversized_source_before_execution():
    runner = SandboxRunner(SandboxPolicy(max_source_bytes=8))
    result = runner.run_python("print('this is too large')")
    assert result == {"status": "invalid", "error": "source_too_large"}


def test_sandbox_refuses_non_linux_platform(monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    runner = SandboxRunner()
    assert runner.inspect() == {
        "available": False, "backend": "bubblewrap", "reason": "linux_required"
    }
    assert runner.run_python("print('no fallback')")["status"] == "unavailable"


def test_sandbox_probe_uses_a_harmless_execution_check(monkeypatch):
    runner = SandboxRunner()
    monkeypatch.setattr(
        runner, "run_python",
        lambda source: {
            "status": "completed",
            "stdout": "geolink-sandbox-probe" + chr(10),
        },
    )
    assert runner.probe() == {
        "available": True, "backend": "bubblewrap", "reason": None
    }


def test_sandbox_rejects_invalid_unicode_source():
    runner = SandboxRunner()
    result = runner.run_python(chr(0xD800))
    assert result == {"status": "invalid", "error": "source_must_be_valid_utf8"}


def test_sandbox_worker_adapter_executes_only_source_payload():
    from sandbox_runtime import create_sandbox_worker_handler

    class FakeRunner:
        def run_python(self, source):
            return {"status": "completed", "stdout": source}

    handler = create_sandbox_worker_handler(FakeRunner())
    assert handler({"source": "print('safe')"}, None) == {
        "status": "completed", "stdout": "print('safe')"
    }


def test_sandbox_worker_adapter_rejects_extra_payload_fields():
    from sandbox_runtime import SandboxWorkerError, create_sandbox_worker_handler

    class FakeRunner:
        def run_python(self, source):
            raise AssertionError("must not run")

    handler = create_sandbox_worker_handler(FakeRunner())
    with pytest.raises(SandboxWorkerError, match="invalid_payload"):
        handler({"source": "print(1)", "env": {"SECRET": "value"}}, None)


def test_sandbox_worker_adapter_marks_unavailable_as_permanent_failure():
    from sandbox_runtime import SandboxWorkerError, create_sandbox_worker_handler

    class FakeRunner:
        def run_python(self, source):
            return {"status": "unavailable", "error": "bwrap_not_installed"}

    handler = create_sandbox_worker_handler(FakeRunner())
    with pytest.raises(SandboxWorkerError, match="sandbox.unavailable") as exc:
        handler({"source": "print(1)"}, None)
    assert exc.value.retryable is False
