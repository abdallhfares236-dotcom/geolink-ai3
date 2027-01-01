import json
from datetime import datetime, timezone, timedelta

import pytest

from agent_protocol import AgentMessage
from verified_model_pricing import PricingCatalogError, VerifiedModelPricingCatalog


def write_catalog(tmp_path, entry):
    path = tmp_path / "pricing.json"
    path.write_text(
        json.dumps({"schema_version": 1, "prices": [entry]}),
        encoding="utf-8",
    )
    return str(path)


def price_entry(now=None):
    now = now or datetime(2027, 1, 2, tzinfo=timezone.utc)
    return {
        "price_id": "openai-model-v1",
        "provider": "openai",
        "model": "gpt-test",
        "currency": "USD",
        "input_minor_per_million": 1000,
        "output_minor_per_million": 2000,
        "source_url": "https://openai.com/api/pricing/",
        "verified_at": (now - timedelta(days=1)).isoformat(),
        "expires_at": (now + timedelta(days=30)).isoformat(),
        "verified_by": "admin-1",
    }


def test_verified_catalog_quotes_conservatively_and_settles_actual_usage(tmp_path):
    now = datetime(2027, 1, 2, tzinfo=timezone.utc)
    catalog = VerifiedModelPricingCatalog(
        write_catalog(tmp_path, price_entry(now)), now=now
    )
    messages = [AgentMessage(role="user", content="مرحبا GeoLink")]
    quote = catalog.quote("openai", "gpt-test", messages, 1000)
    assert quote["amount_minor"] > 0
    assert quote["currency"] == "USD"
    settlement = catalog.settle(
        "openai", "gpt-test",
        {"input_tokens": 100, "output_tokens": 200},
        {**quote, "reservation_id": "agent-rsv-1", "amount_minor": quote["amount_minor"]},
    )
    assert settlement["actual_minor"] == 2
    assert settlement["settlement_ref"].startswith("settle-")


def test_empty_catalog_fails_closed(tmp_path):
    path = tmp_path / "empty.json"
    path.write_text(
        json.dumps({"schema_version": 1, "currency": "USD", "prices": []}),
        encoding="utf-8",
    )
    catalog = VerifiedModelPricingCatalog(str(path))
    with pytest.raises(PricingCatalogError, match="no unique verified price"):
        catalog.quote(
            "openai", "gpt-test", [AgentMessage(role="user", content="hello")], 100
        )


def test_expired_or_unofficial_price_sources_are_rejected(tmp_path):
    now = datetime(2027, 1, 2, tzinfo=timezone.utc)
    expired = price_entry(now)
    expired["expires_at"] = (now - timedelta(seconds=1)).isoformat()
    catalog = VerifiedModelPricingCatalog(write_catalog(tmp_path, expired), now=now)
    with pytest.raises(PricingCatalogError, match="expired"):
        catalog.quote(
            "openai", "gpt-test", [AgentMessage(role="user", content="hello")], 10
        )
    bad = price_entry(now)
    bad["source_url"] = "https://pricing-example.invalid/openai"
    with pytest.raises(PricingCatalogError, match="official HTTPS"):
        VerifiedModelPricingCatalog(write_catalog(tmp_path, bad), now=now)


def test_missing_usage_never_settles_as_zero(tmp_path):
    now = datetime(2027, 1, 2, tzinfo=timezone.utc)
    catalog = VerifiedModelPricingCatalog(
        write_catalog(tmp_path, price_entry(now)), now=now
    )
    quote = catalog.quote(
        "openai", "gpt-test", [AgentMessage(role="user", content="hello")], 100
    )
    reservation = {
        **quote, "reservation_id": "agent-rsv-2",
        "amount_minor": quote["amount_minor"],
    }
    settlement = catalog.settle("openai", "gpt-test", {}, reservation)
    assert settlement["actual_minor"] == quote["amount_minor"]


def test_invalid_or_oversized_input_is_rejected(tmp_path):
    now = datetime(2027, 1, 2, tzinfo=timezone.utc)
    catalog = VerifiedModelPricingCatalog(
        write_catalog(tmp_path, price_entry(now)), now=now
    )
    with pytest.raises(PricingCatalogError):
        catalog.quote(
            "openai", "gpt-test",
            [AgentMessage(role="user", content="x" * (600 * 1024))], 100,
        )


def test_maximum_verified_rates_stay_within_ledger_integer_limit(tmp_path):
    now = datetime(2027, 1, 2, tzinfo=timezone.utc)
    entry = price_entry(now)
    entry["input_minor_per_million"] = 9_000_000_000_000_000_000
    entry["output_minor_per_million"] = 9_000_000_000_000_000_000
    catalog = VerifiedModelPricingCatalog(write_catalog(tmp_path, entry), now=now)
    quote = catalog.quote(
        "openai", "gpt-test",
        [AgentMessage(role="user", content="x" * (500 * 1024))], 32768
    )
    assert 0 < quote["amount_minor"] <= 9_000_000_000_000_000_000
