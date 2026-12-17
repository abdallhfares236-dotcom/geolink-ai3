from cloud_evolution_runner import run_cloud_evolution_pipeline
from geolink_advanced_algorithms import compute_adaptive_cycle_budget, verify_extended_hypotheses
from geolink_evolved_skills import (
    AgentReadinessEvaluator,
    SKILL_REGISTRY,
    chat_geolink_nightly_evolution,
)
from geolink_math_and_hypotheses import (
    compute_exponential_evolution_velocity,
    run_all_hypotheses_verification,
    select_optimal_provider_ucb1,
)


def test_cloud_evolution_runner_imports_with_repository_dependencies():
    assert callable(run_cloud_evolution_pipeline)


def test_adaptive_cycle_budget_is_clamped():
    report = compute_adaptive_cycle_budget(1.5, -1.0, base_cycles=99)
    assert 1 <= report["recommended_cycles"] <= 6
    assert report["first_pass_success_rate"] == 1.0
    assert report["ema_success_rate"] == 0.0


def test_hypothesis_checks_report_deterministic_results():
    assert verify_extended_hypotheses()["ok"] is True
    assert run_all_hypotheses_verification()["ok"] is True


def test_provider_router_uses_observed_provider_statistics():
    result = select_optimal_provider_ucb1(
        {
            "alpha": {"runs": 4, "successes": 3},
            "beta": {"runs": 2, "successes": 1},
        }
    )
    assert result["selected_provider"] in {"alpha", "beta"}
    assert set(result["scores"]) == {"alpha", "beta"}


def test_exponential_velocity_stays_bounded():
    result = compute_exponential_evolution_velocity([True, False, True, True])
    assert 0.0 <= result["ema_success_rate"] <= 1.0
    assert result["sample_count"] == 4


def test_skill_registry_and_readiness_evaluator_are_available():
    assert len(SKILL_REGISTRY) >= 1
    result = AgentReadinessEvaluator("test-agent", list(SKILL_REGISTRY)).evaluate_readiness()
    assert result["ready"] is True
    assert result["registered_skills_count"] == len(SKILL_REGISTRY)


def test_nightly_adapter_fails_closed_without_orchestrator():
    result = chat_geolink_nightly_evolution("test goal", orchestrator=None)
    assert result["ok"] is False


def test_nightly_adapter_forwards_provider_and_disables_commit_by_default():
    class FakeOrchestrator:
        def __init__(self):
            self.kwargs = None

        def run_iterative_self_training(self, **kwargs):
            self.kwargs = kwargs
            return {"ok": True, "completed_cycles": 1}

    fake = FakeOrchestrator()
    result = chat_geolink_nightly_evolution(
        "test goal", orchestrator=fake, provider="deepseek", cycles=3
    )
    assert result["ok"] is True
    assert fake.kwargs["provider"] == "deepseek"
    assert fake.kwargs["auto_commit"] is False
    assert fake.kwargs["goals"] == ["test goal", "test goal", "test goal"]
    assert result["requested_cycles"] == 3


def test_provider_router_respects_gateway_allowlist():
    result = select_optimal_provider_ucb1(
        {
            "unknown": {"runs": 100, "successes": 100},
            "gemini": {"runs": 2, "successes": 1},
            "deepseek": {"runs": 3, "successes": 2},
        },
        allowed_providers={"gemini", "deepseek"},
    )
    assert "unknown" not in result["scores"]
    assert set(result["scores"]) == {"gemini", "deepseek"}


def test_provider_router_falls_back_when_no_allowed_history_exists():
    result = select_optimal_provider_ucb1(
        {"unknown": {"runs": 100, "successes": 100}},
        allowed_providers={"gemini", "openai", "groq", "deepseek"},
    )
    assert result["selected_provider"] == "gemini"
    assert set(result["scores"]) == {"gemini"}

    restricted = select_optimal_provider_ucb1(
        {}, allowed_providers={"deepseek"}
    )
    assert restricted["selected_provider"] == "deepseek"
    assert set(restricted["scores"]) == {"deepseek"}
