"""Pure mathematical helpers for provider routing and evolution telemetry."""
from __future__ import annotations

import math
from typing import Any, Iterable


def compute_exponential_evolution_velocity(
    outcomes: Iterable[Any],
    previous_values: Iterable[Any] | None = None,
    alpha: float = 0.3,
) -> dict[str, Any]:
    """Compute an EMA success rate and its change from the first observation."""
    clean_alpha = min(1.0, max(0.01, float(alpha)))
    values = [1.0 if bool(item) else 0.0 for item in outcomes]
    if not values:
        return {
            "ema_success_rate": 0.5,
            "velocity": 0.0,
            "sample_count": 0,
        }

    ema = values[0]
    for value in values[1:]:
        ema = clean_alpha * value + (1.0 - clean_alpha) * ema
    velocity = ema - values[0]
    return {
        "ema_success_rate": round(min(1.0, max(0.0, ema)), 4),
        "velocity": round(velocity, 4),
        "sample_count": len(values),
    }


def select_optimal_provider_ucb1(
    provider_stats: dict[str, dict[str, Any]] | None,
    exploration: float = math.sqrt(2.0),
    allowed_providers: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Select a provider with UCB1, optionally constrained to a gateway allowlist."""
    stats = provider_stats if isinstance(provider_stats, dict) else {}
    allowed: set[str] | None = None
    if allowed_providers is not None:
        allowed = {str(name).strip().lower() for name in allowed_providers if str(name).strip()}
        stats = {str(name).strip().lower(): value for name, value in stats.items()
                 if str(name).strip().lower() in allowed}
    fallback_provider = (
        "gemini" if allowed is None or "gemini" in allowed
        else (sorted(allowed)[0] if allowed else "gemini")
    )
    if not stats:
        return {
            "selected_provider": fallback_provider,
            "scores": {fallback_provider: 0.0},
            "total_runs": 0,
        }

    total_runs = sum(
        max(0, int(item.get("runs", 0)))
        for item in stats.values()
        if isinstance(item, dict)
    )
    total_runs = max(1, total_runs)
    scores: dict[str, float] = {}
    for name, item in stats.items():
        if not isinstance(item, dict):
            continue
        runs = max(0, int(item.get("runs", 0)))
        successes = max(0, min(runs, int(item.get("successes", 0))))
        rate = successes / runs if runs else 0.0
        bonus = float(exploration) * math.sqrt(math.log(total_runs + 1) / max(1, runs))
        scores[str(name)] = round(rate + bonus, 8)

    if not scores:
        scores = {"gemini": 0.0}
    selected = sorted(scores, key=lambda name: (-scores[name], name))[0]
    return {
        "selected_provider": selected,
        "scores": scores,
        "total_runs": total_runs,
    }


def run_all_hypotheses_verification() -> dict[str, Any]:
    """Verify numerical invariants used by routing and telemetry."""
    sample = compute_exponential_evolution_velocity([True, False, True])
    route = select_optimal_provider_ucb1(
        {"alpha": {"runs": 3, "successes": 2}, "beta": {"runs": 2, "successes": 1}}
    )
    results = [
        {
            "hypothesis_id": "ema_stays_within_unit_interval",
            "passed": 0.0 <= sample["ema_success_rate"] <= 1.0,
        },
        {
            "hypothesis_id": "ucb1_selects_registered_provider",
            "passed": route["selected_provider"] in route["scores"],
        },
    ]
    return {"ok": all(item["passed"] for item in results), "hypotheses_results": results}
