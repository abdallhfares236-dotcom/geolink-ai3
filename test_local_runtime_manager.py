import json
from types import SimpleNamespace

import local_runtime_manager
from local_runtime_manager import LocalRuntimeManager


class FakeGateway:
    def __init__(self, result):
        self.result = result
    def inspect(self):
        return self.result


def test_local_runtime_manager_reports_resources_and_local_models(monkeypatch, tmp_path):
    monkeypatch.setattr(local_runtime_manager.os, "cpu_count", lambda: 4)
    monkeypatch.setattr(local_runtime_manager, "_memory_info", lambda: (8_000, 2_000))
    monkeypatch.setattr(local_runtime_manager.shutil, "disk_usage",
                        lambda path: SimpleNamespace(total=100_000, free=40_000))
    manager = LocalRuntimeManager(
        data_path=str(tmp_path / "not-created" / "data"),
        ollama_gateway=FakeGateway({"available": True, "models": ["llama3.2", "qwen2.5"]}),
    )
    result = manager.inspect()
    assert result["cpu_count"] == 4
    assert result["memory"] == {"total_bytes": 8_000, "available_bytes": 2_000}
    assert result["disk"] == {"total_bytes": 100_000, "free_bytes": 40_000}
    assert result["ollama"]["available"] is True
    assert result["ollama"]["models"] == ["llama3.2", "qwen2.5"]
    assert not (tmp_path / "not-created").exists()


def test_local_runtime_manager_handles_unavailable_platform_metrics(monkeypatch):
    monkeypatch.setattr(local_runtime_manager, "_memory_info", lambda: (None, None))
    monkeypatch.setattr(local_runtime_manager.os, "cpu_count", lambda: None)
    result = LocalRuntimeManager().inspect()
    assert result["cpu_count"] is None
    assert result["memory"]["total_bytes"] is None
    assert result["ollama"]["checked"] is False


def test_local_runtime_manager_sanitizes_gateway_result_shape():
    manager = LocalRuntimeManager(ollama_gateway=FakeGateway("unexpected"))
    result = manager.inspect()
    assert result["ollama"]["available"] is False
    assert result["ollama"]["models"] == []
    assert result["ollama"]["error"] == "invalid_gateway_result"
