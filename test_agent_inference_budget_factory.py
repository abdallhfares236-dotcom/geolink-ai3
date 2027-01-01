import json
from datetime import datetime, timezone, timedelta

import pytest

from agent_protocol import AgentMessage
from agent_inference_budget_factory import create_agent_inference_budget_guard
from provider_approval import TrustedProviderApproval
from provider_registry import ProviderRegistry
from verified_model_pricing import PricingCatalogError, VerifiedModelPricingCatalog


class Ledger:
    def __init__(self):
        self.reservations = []
        self.settlements = []

    def configure_budget(self, **kwargs):
        return {}

    def reserve(self, **kwargs):
        self.reservations.append(kwargs)
        return {"state": "reserved"}

    def settle(self, reservation_id, **kwargs):
        self.settlements.append((reservation_id, kwargs))
        return {"state": "settled"}

    def release(self, reservation_id, **kwargs):
        return {"state": "released"}

    def summary(self):
        return {}


def approval():
    return TrustedProviderApproval(
        approval_id="approval-1",
        task_id="run-1",
        approved_by="operator-1",
        allowed_providers=frozenset({"openai"}),
        allow_paid_calls=True,
        allowed_models=frozenset({"gpt-test"}),
    )


def write_pricing(path, now):
    entry = {
        "price_id": "openai-gpt-test-v1",
        "provider": "openai",
        "model": "gpt-test",
        "currency": "USD",
        "input_minor_per_million": 1000,
        "output_minor_per_million": 2000,
        "source_url": "https://openai.com/api/pricing/",
        "verified_at": (now - timedelta(days=1)).isoformat(),
        "expires_at": (now + timedelta(days=30)).isoformat(),
        "verified_by": "operator-1",
    }
    path.write_text(
        json.dumps({"schema_version": 1, "currency": "USD", "prices": [entry]}),
        encoding="utf-8",
    )


def test_default_empty_pricing_catalog_blocks_paid_reservation(tmp_path):
    path = tmp_path / "empty-prices.json"
    path.write_text(
        json.dumps({"schema_version": 1, "currency": "USD", "prices": []}),
        encoding="utf-8",
    )
    ledger = Ledger()
    guard = create_agent_inference_budget_guard(
        ledger=ledger,
        approval=approval(),
        project_id="project-1",
        run_id="run-1",
        environ={
            "OPENAI_API_KEY": "test-key",
            "GEOLINK_MODEL_PRICING_PATH": str(path),
        },
    )
    with pytest.raises(PricingCatalogError, match="no unique verified price"):
        guard.reserve(
            provider="openai", model="gpt-test",
            messages=[AgentMessage(role="user", content="hello")],
            max_output_tokens=100,
        )
    assert ledger.reservations == []


def test_factory_wires_verified_quote_and_settlement_to_budget_ledger(tmp_path):
    now = datetime(2027, 1, 2, tzinfo=timezone.utc)
    path = tmp_path / "verified-prices.json"
    write_pricing(path, now)
    catalog = VerifiedModelPricingCatalog(str(path), now=now)
    ledger = Ledger()
    guard = create_agent_inference_budget_guard(
        ledger=ledger,
        approval=approval(),
        project_id="project-1",
        run_id="run-1",
        environ={"OPENAI_API_KEY": "test-key"},
        pricing_catalog=catalog,
    )
    messages = [AgentMessage(role="user", content="hello")]
    reservation = guard.reserve(
        provider="openai", model="gpt-test", messages=messages,
        max_output_tokens=100,
    )
    assert reservation["amount_minor"] > 0
    assert len(ledger.reservations) == 1
    result = guard.settle(
        reservation,
        usage={"input_tokens": 10, "output_tokens": 20},
        provider="openai",
        model="gpt-test",
    )
    assert result["state"] == "settled"
    assert len(ledger.settlements) == 1


def test_factory_rejects_approval_for_another_run(tmp_path):
    path = tmp_path / "empty-prices.json"
    path.write_text(json.dumps({"schema_version": 1, "prices": []}), encoding="utf-8")
    wrong = TrustedProviderApproval(
        approval_id="approval-2",
        task_id="different-run",
        approved_by="operator-1",
        allowed_providers=frozenset({"openai"}),
        allow_paid_calls=True,
        allowed_models=frozenset({"gpt-test"}),
    )
    with pytest.raises(ValueError, match="approval task_id"):
        create_agent_inference_budget_guard(
            ledger=Ledger(), approval=wrong, project_id="project-1",
            run_id="run-1", environ={"OPENAI_API_KEY": "test-key"},
        )
