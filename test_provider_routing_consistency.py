from types import SimpleNamespace

import geolink_orchestrator as orchestrator_module


def _report(team, *, ok=True, details=None):
    return SimpleNamespace(
        team=team,
        ok=ok,
        summary=f"{team} complete",
        duration_ms=1,
        details=details or {},
    )


def _run_cycle(monkeypatch, api_key=None):
    providers = []

    class FakeMemory:
        def get_context_snapshot(self, max_items=4):
            return ""

        def retrieve_similar_experiences_and_skills(self, **kwargs):
            return {"ok": True, "context_text": ""}

        def store_memory(self, **kwargs):
            return {"ok": True}

        def record_orchestration_run(self, **kwargs):
            return {"ok": True}

    class FakeLearning:
        def build_adaptive_context(self, goal):
            return ""

        def record_experience(self, record):
            return None

    class FakeStage:
        def __init__(self, team):
            self.team = team

        def run(self, **kwargs):
            providers.append((self.team, kwargs["provider"]))
            details = {}
            if self.team == "researcher":
                details = {"research_notes": "offline notes", "sources": []}
            elif self.team == "coder":
                details = {
                    "raw_code": (
                        "def safe_value(value):\n"
                        "    if value is None:\n"
                        "        return 0\n"
                        "    return value\n"
                    ),
                    "provider_used": kwargs["provider"],
                }
            return _report(self.team, details=details)

    class FakeSecurityReviewer:
        def review(self, **kwargs):
            providers.append(("security_reviewer", kwargs["provider"]))
            return _report("security_reviewer")

    monkeypatch.setattr(
        orchestrator_module,
        "select_best_provider",
        lambda **kwargs: ("deepseek", {"ranked_providers": ["deepseek"]}),
    )

    instance = orchestrator_module.GeoLinkOrchestrator.__new__(
        orchestrator_module.GeoLinkOrchestrator
    )
    instance.memory = FakeMemory()
    instance.learning_engine = FakeLearning()
    instance.gateway = object()
    instance.planner = FakeStage("planner")
    instance.researcher = FakeStage("researcher")
    instance.coder = FakeStage("coder")
    instance.security_reviewer = FakeSecurityReviewer()
    instance._build_tool_dialogue_brief = (
        lambda **kwargs: providers.append(("tool_dialogue", kwargs["provider"])) or "brief"
    )

    result = instance.execute_full_cycle(
        goal="write a safe helper",
        provider="gemini",
        api_key=api_key,
        auto_commit=False,
        fast_mode=False,
        request_timeout=20.0,
    )
    return result, providers


def test_every_orchestration_stage_uses_the_selected_provider(monkeypatch):
    result, providers = _run_cycle(monkeypatch)

    assert result["ok"] is True
    assert {provider for _, provider in providers} == {"deepseek"}
    assert {team for team, _ in providers} == {
        "planner",
        "researcher",
        "tool_dialogue",
        "coder",
        "security_reviewer",
    }


def test_explicit_provider_credentials_pin_the_requested_provider(monkeypatch):
    result, providers = _run_cycle(monkeypatch, api_key="TEST_GEMINI_KEY")

    assert result["ok"] is True
    assert {provider for _, provider in providers} == {"gemini"}
    assert result["routing"]["routing_override"] == "explicit_provider_configuration"
