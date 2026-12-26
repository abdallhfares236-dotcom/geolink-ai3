"""
GeoLink AI — Autonomous Cloud Evolution Runner (مشغّل الدورات السحابية التلقائي).
يعمل داخل GitHub Actions أو أي بيئة سحابية لتنفيذ دورات التعلم والتدريب المستمر،
اختيار المزود الأمثل عبر خوارزمية UCB1، التحقق من الفرضيات الرياضية، وتحديث الذاكرة.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

from geolink_advanced_algorithms import (
    compute_adaptive_cycle_budget,
    verify_extended_hypotheses,
)
from geolink_evolved_skills import (
    SKILL_REGISTRY,
    AgentReadinessEvaluator,
    chat_geolink_nightly_evolution,
)
from geolink_math_and_hypotheses import (
    compute_exponential_evolution_velocity,
    run_all_hypotheses_verification,
    select_optimal_provider_ucb1,
)
from memory_store import GeoLinkMemoryStore
from memory_store_backend_factory import create_memory_store

_DEFAULT_MEMORY_STORE = GeoLinkMemoryStore


def _build_memory_store():
    # Preserve the historical constructor seam used by isolated runner tests
    # and downstream harnesses; normal execution always uses backend routing.
    if GeoLinkMemoryStore is not _DEFAULT_MEMORY_STORE:
        return GeoLinkMemoryStore()
    return create_memory_store(os.environ)
from model_gateway import ModelGateway


def run_cloud_evolution_pipeline() -> dict[str, Any]:
    start_ts = time.perf_counter()
    goal = os.getenv(
        "EVOLUTION_GOAL",
        "تطوير وتحسين مهارات التحليل الجيوتقني والإنذار المبكر والتعلم الذاتي",
    ).strip()
    try:
        cycles = max(1, min(6, int(os.getenv("EVOLUTION_CYCLES", "3"))))
    except ValueError:
        cycles = 3

    store = _build_memory_store()
    state = store.load(prefer_remote=False)

    dry_run = os.getenv("EVOLUTION_DRY_RUN", "false").strip().lower() in {
        "1", "true", "yes", "on"
    }
    configured_providers = [
        name for name in ModelGateway.PROVIDER_DEFAULTS
        if ModelGateway._provider_key(name, None)
    ]
    allowed_providers = (
        list(ModelGateway.PROVIDER_DEFAULTS)
        if dry_run
        else configured_providers
    )
    if not dry_run and not allowed_providers:
        return {
            "ok": False,
            "status": "blocked",
            "stage": "provider_credentials",
            "error": "No configured model provider credentials; no model calls were attempted.",
            "model_calls_enabled": False,
            "auto_commit": False,
        }

    # 1. اختيار المزود الأمثل رياضياً عبر UCB1 ضمن المزودات المتاحة فعلياً
    provider_stats = store.get_provider_stats(prefer_remote=False)
    ucb_decision = select_optimal_provider_ucb1(
        provider_stats,
        allowed_providers=allowed_providers,
    )
    selected_provider = ucb_decision["selected_provider"]

    # 2. التحقق الرياضي من الفرضيات الأساسية والإضافية وتحديث ثقتها في الذاكرة
    hyp_report = run_all_hypotheses_verification()
    ext_hyp_report = verify_extended_hypotheses()
    all_hyp_results = list(hyp_report.get("hypotheses_results", [])) + list(ext_hyp_report.get("results", []))
    store.update_hypotheses_state(all_hyp_results, sync_github=False)

    # 3. ضبط ميزانية الدورات تكيفياً بناءً على الأداء السابق
    evo_report = store.get_evolution_report(prefer_remote=False)
    recent_runs_init = state.get("run_history") or []
    vel_init = compute_exponential_evolution_velocity(
        [bool(r.get("ok")) for r in recent_runs_init[-15:] if isinstance(r, dict)], []
    )
    budget_plan = compute_adaptive_cycle_budget(
        first_pass_success_rate=evo_report.get("first_pass_success_rate", 0.5),
        ema_success_rate=vel_init.get("ema_success_rate", 0.5),
        base_cycles=cycles,
    )
    cycles = int(budget_plan.get("recommended_cycles", cycles))

    if dry_run:
        evaluator = AgentReadinessEvaluator(
            "GeoLink-Cloud-Agent", list(SKILL_REGISTRY.keys())
        )
        readiness = evaluator.evaluate_readiness()
        duration_ms = int(round((time.perf_counter() - start_ts) * 1000))
        summary_payload = {
            "ok": bool(hyp_report.get("ok")) and bool(ext_hyp_report.get("ok")),
            "status": "dry_run",
            "mode": "cloud_autonomous_cron",
            "model_calls_enabled": False,
            "auto_commit": False,
            "goal": goal,
            "cycles_planned": cycles,
            "adaptive_budget": budget_plan,
            "selected_provider": selected_provider,
            "ucb1_scores": ucb_decision.get("scores", {}),
            "hypotheses_verified": bool(
                hyp_report.get("ok", False) and ext_hyp_report.get("ok", False)
            ),
            "readiness_score": readiness.get("readiness_score", 0.0),
            "registered_skills_count": len(SKILL_REGISTRY),
            "duration_ms": duration_ms,
        }
        store.sync_training_log(
            log_payload=summary_payload,
            skills_added=[
                {"name": name, "file": "geolink_evolved_skills.py"}
                for name in SKILL_REGISTRY.keys()
            ],
            sync_github=False,
        )
        print(json.dumps(summary_payload, ensure_ascii=False, indent=2))
        return summary_payload

    # 4. محاولة ربط المنسّق الكامل إن وجد في المستودع
    try:
        from geolink_orchestrator import GeoLinkOrchestrator  # type: ignore
        import continuous_learning_commands  # type: ignore  # noqa: F401

        orchestrator = GeoLinkOrchestrator()
    except Exception as exc:
        return {
            "ok": False,
            "status": "blocked",
            "stage": "orchestrator_initialization",
            "error": f"{type(exc).__name__}: {exc}",
            "selected_provider": selected_provider,
        }

    # 5. تنفيذ جولة التطوير والتدريب عبر واجهة المحادثة الموحدة
    chat_result = chat_geolink_nightly_evolution(
        user_message=f"{goal} دورات {cycles}",
        orchestrator=orchestrator,
        memory_store=store,
        auto_commit=False,
        provider=selected_provider,
        cycles=cycles,
    )

    # 6. حساب زخم التطور الأسي (EMA) وتحديث سجل التدريب الشامل
    recent_runs = state.get("run_history") or []
    outcomes = [bool(r.get("ok")) for r in recent_runs[-15:] if isinstance(r, dict)]
    outcomes.append(bool(chat_result.get("ok")))
    velocity = compute_exponential_evolution_velocity(outcomes, [])

    evaluator = AgentReadinessEvaluator("GeoLink-Cloud-Agent", list(SKILL_REGISTRY.keys()))
    readiness = evaluator.evaluate_readiness()

    duration_ms = int(round((time.perf_counter() - start_ts) * 1000))
    summary_payload = {
        "ok": bool(chat_result.get("ok")) and bool(hyp_report.get("ok")) and bool(ext_hyp_report.get("ok")),
        "status": "completed" if bool(chat_result.get("ok")) else "partial_or_failed",
        "mode": "cloud_autonomous_cron",
        "goal": goal,
        "cycles_executed": cycles,
        "adaptive_budget": budget_plan,
        "selected_provider": selected_provider,
        "ucb1_scores": ucb_decision.get("scores", {}),
        "hypotheses_verified": bool(hyp_report.get("ok", False) and ext_hyp_report.get("ok", False)),
        "evolution_velocity": velocity,
        "readiness_score": readiness.get("readiness_score", 0.0),
        "registered_skills_count": len(SKILL_REGISTRY),
        "duration_ms": duration_ms,
    }

    store.sync_training_log(
        log_payload=summary_payload,
        skills_added=[
            {"name": sk_name, "file": "geolink_evolved_skills.py"}
            for sk_name in SKILL_REGISTRY.keys()
        ],
        sync_github=False,
    )

    print(json.dumps(summary_payload, ensure_ascii=False, indent=2))
    return summary_payload


if __name__ == "__main__":
    run_cloud_evolution_pipeline()
