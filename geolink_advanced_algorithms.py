"""Bounded, deterministic algorithms used by the cloud evolution runner."""
from __future__ import annotations

import math
from typing import Any


def _rate(value: Any, default: float = 0.5) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return min(1.0, max(0.0, number))


def compute_adaptive_cycle_budget(
    first_pass_success_rate: float,
    ema_success_rate: float,
    base_cycles: int = 3,
    min_cycles: int = 1,
    max_cycles: int = 6,
) -> dict[str, Any]:
    """Scale a bounded cycle budget using observed first-pass and EMA success."""
    lower = max(1, int(min_cycles))
    upper = max(lower, min(12, int(max_cycles)))
    base = min(upper, max(lower, int(base_cycles)))
    first = _rate(first_pass_success_rate)
    ema = _rate(ema_success_rate)
    confidence = (first + ema) / 2.0
    multiplier = 0.75 + (0.5 * confidence)
    recommended = min(upper, max(lower, int(round(base * multiplier))))
    return {
        "recommended_cycles": recommended,
        "base_cycles": base,
        "min_cycles": lower,
        "max_cycles": upper,
        "first_pass_success_rate": round(first, 4),
        "ema_success_rate": round(ema, 4),
        "confidence": round(confidence, 4),
        "multiplier": round(multiplier, 4),
    }


def verify_extended_hypotheses() -> dict[str, Any]:
    """Run deterministic invariants for bounded adaptive evolution controls."""
    budget = compute_adaptive_cycle_budget(0.8, 0.7, base_cycles=4)
    results = [
        {
            "hypothesis_id": "adaptive_budget_is_bounded",
            "passed": 1 <= budget["recommended_cycles"] <= 6,
            "observed": budget["recommended_cycles"],
        },
        {
            "hypothesis_id": "adaptive_rates_are_normalized",
            "passed": 0.0 <= budget["confidence"] <= 1.0,
            "observed": budget["confidence"],
        },
    ]
    return {"ok": all(item["passed"] for item in results), "results": results}
