from types import SimpleNamespace

import pytest

from ai_task_protocol import TaskRequest
from research_worker import (
    ResearchUnavailableError, _DuckDuckGoParser, _RejectExternalRedirects, DuckDuckGoResearchProvider,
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
      <a class="result__a" href="https://notduckduckgo.com/l/?uddg=https%3A%2F%2Fevil.example%2Fspoof">Spoofed redirect host</a>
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


def test_model_intelligence_research_persists_structured_study_proposal():
    import json
    request = TaskRequest(
        task_id="model-intelligence-task", task_type="ai.task.model_intelligence",
        objective="Study a public decoder transformer model architecture",
        idempotency_key="model-intelligence-task",
    )
    study = {
        "model_name": "Public model",
        "family_id": "decoder_transformer",
        "source_urls": ["https://example.org/paper"],
        "license_status": "open_restrictive",
        "capabilities_claimed": ["tool calling"],
        "benchmark_protocol": {"dataset": "held-out tools", "metrics": ["exact_match"]},
        "limitations": ["limited context"],
    }
    class Provider:
        def search(self, query):
            return [{
                "url": "https://example.org/paper", "title": "Architecture paper",
                "snippet": "A public architecture description.",
                "retrieved_at": "2026-12-21T00:00:00+00:00",
                "content_sha256": "b" * 64,
            }]
    class KnowledgeStore:
        def __init__(self):
            self.studies = []
        def list_studies(self, *, limit):
            assert limit == 5
            return [{"study_id": "prior-study-123", "model_name": "Earlier model",
                     "family_id": "encoder_only", "license_status": "open_restrictive"}]
        def record_study(self, candidate):
            self.studies.append(candidate)
            return {"study_id": "c" * 64, "stored": True,
                    "claims_verified": False, "requires_human_review": True}
    store = KnowledgeStore()
    captured = []
    def model_handler(payload, context):
        captured.append(payload)
        return {
            "task_id": request.task_id, "status": "completed",
            "summary": json.dumps({"model_study": study}),
            "provider": "mock", "is_mock": True,
        }
    handler = create_research_task_handler(
        model_handler, provider=Provider(), knowledge_store=store,
    )
    result = handler({"task_request": request.to_dict()}, SimpleNamespace())
    assert store.studies == [study]
    assert result["model_knowledge_record"]["study_id"] == "c" * 64
    assert "Earlier model" in captured[0]["task_request"]["objective"]
    assert captured[0]["task_request"]["metadata"]["prior_model_study_ids"] == ["prior-study-123"]
    assert result["model_study_rejected"] is False


def test_research_redirect_handler_rejects_external_hosts():
    from urllib.request import Request
    handler = _RejectExternalRedirects()
    original = Request("https://html.duckduckgo.com/html/?q=spec")
    assert handler.redirect_request(original, None, 302, "Found", {}, "https://evil.example/steal") is None
    allowed = handler.redirect_request(
        original, None, 302, "Found", {}, "https://duckduckgo.com/html/?q=spec"
    )
    assert allowed is not None
    assert allowed.full_url.startswith("https://duckduckgo.com/")


def test_research_provider_rejects_oversized_response(monkeypatch):
    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self, size):
            assert size == 1_000_001
            return b"x" * size

    class Opener:
        def open(self, request, timeout):
            assert request.full_url.startswith("https://html.duckduckgo.com/")
            assert timeout == 10.0
            return Response()

    monkeypatch.setattr("research_worker.build_opener", lambda *_args: Opener())
    with pytest.raises(ResearchUnavailableError, match="response_too_large"):
        DuckDuckGoResearchProvider().search("safe bounded query")

def test_model_intelligence_requires_persistent_store_before_search_or_model_calls():
    request = TaskRequest(
        task_id="model-intelligence-no-store", task_type="ai.task.model_intelligence",
        objective="Study a public model architecture",
        idempotency_key="model-intelligence-no-store",
    )
    called = []
    class Provider:
        def search(self, query):
            called.append("search")
            return []
    handler = create_research_task_handler(
        lambda payload, context: called.append("model"),
        provider=Provider(),
        knowledge_store=None,
    )
    with pytest.raises(ResearchUnavailableError, match="persistent_knowledge_store"):
        handler({"task_request": request.to_dict()}, SimpleNamespace())
    assert called == []
