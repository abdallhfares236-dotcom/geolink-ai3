"""Provider health states and policy-gated capability routing."""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Callable, Iterable


@dataclass(frozen=True)
class ProviderHealth:
    provider_id: str
    state: str  # configured | reachable | degraded | unknown
    latency_ms: float | None = None
    checked_at: float | None = None
    reason: str | None = None


@dataclass(frozen=True)
class RouteCandidate:
    provider_id: str
    quality: float
    reliability: float
    capability_fit: float
    latency_efficiency: float
    economic_efficiency: float
    health: ProviderHealth


class ProviderHealthRegistry:
    def __init__(self):
        self._states: dict[str, ProviderHealth] = {}

    def set_configured(self, provider_id: str, configured: bool) -> ProviderHealth:
        state = "configured" if configured else "unknown"
        value = ProviderHealth(provider_id, state, reason="credentials_present" if configured else "not_configured")
        self._states[provider_id] = value
        return value

    def probe(self, provider_id: str, check: Callable[[], bool], *,
              timeout_seconds: float = 3.0) -> ProviderHealth:
        # Probe callback must be a bounded, provider-specific health request. No key is logged.
        started = time.perf_counter()
        try:
            ok = check()
            elapsed = (time.perf_counter() - started) * 1000
            state = "reachable" if ok else "degraded"
            reason = None if ok else "health_check_negative"
        except Exception:
            elapsed = (time.perf_counter() - started) * 1000
            state, reason = "unknown", "health_check_failed"
        if elapsed > max(0.1, timeout_seconds) * 1000 and state == "reachable":
            state, reason = "degraded", "health_check_over_budget"
        value = ProviderHealth(provider_id, state, round(elapsed, 2), time.time(), reason)
        self._states[provider_id] = value
        return value

    def get(self, provider_id: str) -> ProviderHealth:
        return self._states.get(provider_id, ProviderHealth(provider_id, "unknown", reason="not_probed"))


def route_score(candidate: RouteCandidate) -> float:
    values = (candidate.quality, candidate.reliability, candidate.capability_fit,
              candidate.latency_efficiency, candidate.economic_efficiency)
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1 for v in values):
        raise ValueError("route dimensions must be normalized to [0, 1]")
    if candidate.health.state not in {"reachable", "configured"}:
        raise ValueError("provider health does not satisfy route gate")
    return (0.35 * candidate.quality + 0.30 * candidate.reliability
            + 0.15 * candidate.capability_fit + 0.10 * candidate.latency_efficiency
            + 0.10 * candidate.economic_efficiency)


def choose_route(candidates: Iterable[RouteCandidate], *,
                 allowed_providers: set[str], required_capabilities: set[str],
                 capabilities_by_provider: dict[str, set[str]],
                 budget_available: bool) -> RouteCandidate:
    if not isinstance(budget_available, bool) or not budget_available:
        raise ValueError("route budget gate denied")
    eligible = []
    for item in candidates:
        if item.provider_id not in allowed_providers:
            continue
        if not required_capabilities.issubset(capabilities_by_provider.get(item.provider_id, set())):
            continue
        try:
            score = route_score(item)
        except ValueError:
            continue
        eligible.append((score, item.provider_id, item))
    if not eligible:
        raise LookupError("no provider satisfies route policy")
    # Stable tie-break independent of registry insertion order.
    return sorted(eligible, key=lambda row: (-row[0], row[1]))[0][2]
