from datetime import date
from decimal import Decimal
import pytest
from economic_intelligence import (
    BudgetExceededError, BudgetGuard, BudgetPolicy, CostCalculator,
    EconomicIntelligenceError, ModelPrice, PriceCatalog, PriceUnavailableError,
)

def price(verified=True, effective_from=date(2026, 1, 1)):
    return ModelPrice("example", "model-v1", "USD", Decimal("2"), Decimal("8"),
                      effective_from, "https://provider.example/pricing", verified)

def test_decimal_estimate_splits_input_and_output_cost():
    result = CostCalculator(PriceCatalog([price()])).estimate(
        "example", "model-v1", input_tokens=500_000, output_tokens=250_000)
    assert (result.input_cost, result.output_cost, result.total_cost) == (
        Decimal("1"), Decimal("2"), Decimal("3"))
    assert result.source_url == "https://provider.example/pricing"

def test_missing_or_unverified_prices_fail_closed():
    with pytest.raises(PriceUnavailableError):
        PriceCatalog([price(False)]).get("example", "model-v1")
    with pytest.raises(PriceUnavailableError):
        PriceCatalog().get("unknown", "model")

def test_budget_guard_allows_estimate_at_cap():
    guard = BudgetGuard(CostCalculator(PriceCatalog([price()])), BudgetPolicy("3"))
    assert guard.authorize("example", "model-v1", max_input_tokens=500_000,
                           max_output_tokens=250_000).total_cost == Decimal("3")

def test_budget_guard_rejects_estimate_over_cap():
    guard = BudgetGuard(CostCalculator(PriceCatalog([price()])), BudgetPolicy("2.99"))
    with pytest.raises(BudgetExceededError):
        guard.authorize("example", "model-v1", max_input_tokens=500_000,
                        max_output_tokens=250_000)

@pytest.mark.parametrize("value", [-1, True, 1.5, "bad"])
def test_invalid_token_counts_are_rejected(value):
    with pytest.raises(EconomicIntelligenceError):
        CostCalculator(PriceCatalog([price()])).estimate(
            "example", "model-v1", input_tokens=value, output_tokens=0)

def test_duplicate_price_entries_are_rejected():
    with pytest.raises(EconomicIntelligenceError, match="duplicate"):
        PriceCatalog([price(), price()])

def test_source_must_be_https():
    with pytest.raises(EconomicIntelligenceError, match="HTTPS"):
        ModelPrice("example", "m", "USD", 1, 1, date(2026, 1, 1),
                   "http://invalid.example", True)

def test_latest_effective_price_is_selected():
    newer = ModelPrice("example", "model-v1", "USD", 4, 9, date(2026, 6, 1),
                       "https://provider.example/new", True)
    catalog = PriceCatalog([price(), newer])
    assert catalog.get("example", "model-v1", on_date=date(2026, 7, 1)) == newer
    assert catalog.get("example", "model-v1", on_date=date(2026, 3, 1)) == price()

def test_zero_budget_is_valid():
    assert BudgetPolicy(0).max_task_cost_usd == Decimal("0")
