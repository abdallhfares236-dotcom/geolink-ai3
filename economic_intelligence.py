"""Verified model pricing and conservative task-budget preflight."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
from typing import Any, Iterable

class EconomicIntelligenceError(ValueError):
    """Invalid pricing or budget configuration."""
class PriceUnavailableError(EconomicIntelligenceError):
    """No trustworthy price is available."""
class BudgetExceededError(EconomicIntelligenceError):
    """The task estimate exceeds its configured ceiling."""

@dataclass(frozen=True)
class ModelPrice:
    provider: str
    model: str
    currency: str
    input_usd_per_million_tokens: Decimal
    output_usd_per_million_tokens: Decimal
    effective_from: date
    source_url: str
    verified: bool = False

    def __post_init__(self) -> None:
        for name in ("provider", "model", "currency", "source_url"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise EconomicIntelligenceError(f"{name} must be a non-empty string")
        if self.currency != "USD":
            raise EconomicIntelligenceError("only USD pricing is currently supported")
        for name in ("input_usd_per_million_tokens", "output_usd_per_million_tokens"):
            try:
                value = Decimal(str(getattr(self, name)))
            except (InvalidOperation, ValueError):
                raise EconomicIntelligenceError(f"{name} must be a finite non-negative decimal") from None
            if not value.is_finite() or value < 0:
                raise EconomicIntelligenceError(f"{name} must be a finite non-negative decimal")
            object.__setattr__(self, name, value)
        if not isinstance(self.effective_from, date):
            raise EconomicIntelligenceError("effective_from must be a date")
        if not isinstance(self.verified, bool):
            raise EconomicIntelligenceError("verified must be a boolean")
        if not self.source_url.startswith("https://"):
            raise EconomicIntelligenceError("source_url must use HTTPS")

class PriceCatalog:
    """Collection of dated, source-backed model rates."""
    def __init__(self, prices: Iterable[ModelPrice] = ()) -> None:
        self._prices: list[ModelPrice] = []
        for price in prices:
            if not isinstance(price, ModelPrice):
                raise EconomicIntelligenceError("catalog entries must be ModelPrice instances")
            key = (price.provider.lower(), price.model, price.effective_from)
            if any((p.provider.lower(), p.model, p.effective_from) == key for p in self._prices):
                raise EconomicIntelligenceError(
                    f"duplicate pricing entry for {key[0]}/{key[1]} effective {key[2]}"
                )
            self._prices.append(price)

    @classmethod
    def from_json(cls, path: str | Path) -> "PriceCatalog":
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise EconomicIntelligenceError("pricing catalog could not be read") from exc
        if not isinstance(payload, dict) or payload.get("schema_version") != 1:
            raise EconomicIntelligenceError("unsupported pricing catalog schema")
        entries = payload.get("prices")
        if not isinstance(entries, list):
            raise EconomicIntelligenceError("pricing catalog prices must be a list")
        prices = []
        for item in entries:
            if not isinstance(item, dict):
                raise EconomicIntelligenceError("pricing entries must be objects")
            try:
                prices.append(ModelPrice(
                    provider=item["provider"], model=item["model"], currency=item["currency"],
                    input_usd_per_million_tokens=Decimal(str(item["input_usd_per_million_tokens"])),
                    output_usd_per_million_tokens=Decimal(str(item["output_usd_per_million_tokens"])),
                    effective_from=date.fromisoformat(item["effective_from"]),
                    source_url=item["source_url"], verified=item["verified"],
                ))
            except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
                raise EconomicIntelligenceError("invalid pricing catalog entry") from exc
        return cls(prices)

    def get(self, provider: str, model: str, *, on_date: date | None = None) -> ModelPrice:
        if not isinstance(provider, str) or not isinstance(model, str):
            raise PriceUnavailableError("provider and model are required")
        candidates = [p for p in self._prices
                      if p.provider.lower() == provider.lower() and p.model == model
                      and p.verified and (on_date is None or p.effective_from <= on_date)]
        if not candidates:
            raise PriceUnavailableError(f"no verified price for {provider}/{model}")
        return max(candidates, key=lambda p: p.effective_from)

@dataclass(frozen=True)
class CostEstimate:
    provider: str
    model: str
    currency: str
    input_tokens: int
    output_tokens: int
    input_cost: Decimal
    output_cost: Decimal
    total_cost: Decimal
    effective_from: date
    source_url: str

class CostCalculator:
    def __init__(self, catalog: PriceCatalog) -> None:
        self.catalog = catalog

    @staticmethod
    def _count(value: Any, name: str) -> int:
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise EconomicIntelligenceError(f"{name} must be a non-negative integer")
        return value

    def estimate(self, provider: str, model: str, *, input_tokens: int,
                 output_tokens: int, on_date: date | None = None) -> CostEstimate:
        input_tokens = self._count(input_tokens, "input_tokens")
        output_tokens = self._count(output_tokens, "output_tokens")
        price = self.catalog.get(provider, model, on_date=on_date)
        scale = Decimal(1_000_000)
        input_cost = Decimal(input_tokens) * price.input_usd_per_million_tokens / scale
        output_cost = Decimal(output_tokens) * price.output_usd_per_million_tokens / scale
        return CostEstimate(price.provider, price.model, price.currency, input_tokens,
                            output_tokens, input_cost, output_cost, input_cost + output_cost,
                            price.effective_from, price.source_url)

@dataclass(frozen=True)
class BudgetPolicy:
    """Per-task ceiling; this does not imply daily or shared budget enforcement."""
    max_task_cost_usd: Decimal
    def __post_init__(self) -> None:
        try:
            value = Decimal(str(self.max_task_cost_usd))
        except (InvalidOperation, ValueError):
            raise EconomicIntelligenceError("budget must be a finite non-negative decimal") from None
        if not value.is_finite() or value < 0:
            raise EconomicIntelligenceError("budget must be a finite non-negative decimal")
        object.__setattr__(self, "max_task_cost_usd", value)

class BudgetGuard:
    """Fail-closed preflight guard using caller-supplied conservative token ceilings."""
    def __init__(self, calculator: CostCalculator, policy: BudgetPolicy) -> None:
        self.calculator, self.policy = calculator, policy

    def authorize(self, provider: str, model: str, *, max_input_tokens: int,
                  max_output_tokens: int, on_date: date | None = None) -> CostEstimate:
        estimate = self.calculator.estimate(provider, model, input_tokens=max_input_tokens,
                                            output_tokens=max_output_tokens, on_date=on_date)
        if estimate.total_cost > self.policy.max_task_cost_usd:
            raise BudgetExceededError("task cost ceiling would be exceeded")
        return estimate
