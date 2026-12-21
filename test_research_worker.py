from types import SimpleNamespace

import pytest

from ai_task_protocol import TaskRequest
from research_worker import (
    ResearchUnavailableError, _DuckDuckGoParser,
    create_research_task_handler,
)


def test_duckduckgo_parser_extracts_https_sources_and_rejects_non_https():
    parser = _DuckDuckGoParser()
    parser.feed("""
      <a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fspec">
        Official Spec
      </a>
      <div class="result__snippet">Primary source excerpt</div>
      <a class="result__a" href="http://unsafe.example.org">Unsafe</a>
    """)
    assert len(parser.items) == 1
    assert parser.items[0]["url"] == "https://example.org/spec"
    assert "Official Spec" in parser.items[0]["title"]
    assert "Primary source excerpt" in parser.items[0]["snippet"]


def test_research_handler_attaches_source_provenance_before_model_synthesis():
    request = TaskRequest(
        task_id="research-task-1", task_type="ai.task.research",
        objective="Research the current MCP tool specification",
        idempotency_key="research-task-1",
    )
    captured = []
    class Provider:
        def search(self, query):
            assert query == request.objective
            return [{
                "url": "https://example.org/mcp", "title": "MCP spec",
                "snippet": "Tools are invoked through a negotiated protocol.",
                "retrieved_at": "2026-12-21T00:00:00+00:00",
                "content_sha256": "a" * 64,
            }]
    def model_handler(payload, context):
        captured.append(payload)
        return {"task_id": request.task_id, "status": "completed",
                "summary": "Evidence-backed summary", "provider": "mock", "is_mock": True}

    result = create_research_task_handler(model_handler, provider=Provider())(
        {"task_request": request.to_dict()}, SimpleNamespace()
    )
    assert result["evidence_count"] == 1
    assert result["evidence"][0]["url"] == "https://example.org/mcp"
    metadata = captured[0]["task_request"]["metadata"]
    assert metadata["research_provenance"][0]["content_sha256"] == "a" * 64
    assert "Use only these retrieved source excerpts" in captured[0]["task_request"]["objective"]


def test_research_handler_retries_when_no_sources_are_available():
    request = TaskRequest(
        task_id="research-task-2", task_type="ai.task.research",
        objective="Research a technical standard",
        idempotency_key="research-task-2",
    )
    class EmptyProvider:
        def search(self, query):
            return []
    called = []
    handler = create_research_task_handler(
        lambda payload, context: called.append(payload),
        provider=EmptyProvider(),
    )
    with pytest.raises(ResearchUnavailableError):
        handler({"task_request": request.to_dict()}, SimpleNamespace())
    assert called == []
