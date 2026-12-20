from dataclasses import FrozenInstanceError
import pytest
from provider_approval import TrustedProviderApproval


def test_trusted_provider_approval_is_immutable_and_normalized():
    approval = TrustedProviderApproval(
        "approval-100", "task-100", "operator-100", {"gemini", "openai"}, True
    )
    assert approval.allowed_providers == frozenset({"gemini", "openai"})
    with pytest.raises(FrozenInstanceError):
        approval.allow_paid_calls = False


@pytest.mark.parametrize("values", [
    ("", "task-1", "operator-1", {"gemini"}, True),
    ("approval-1", "", "operator-1", {"gemini"}, True),
    ("approval-1", "task-1", "operator-1", {"bad provider"}, True),
    ("approval-1", "task-1", "operator-1", set(), True),
    ("approval-1", "task-1", "operator-1", {"gemini"}, "yes"),
])
def test_trusted_provider_approval_rejects_invalid_policy(values):
    with pytest.raises(ValueError):
        TrustedProviderApproval(*values)

from ai_task_protocol import TaskRequest


def test_task_contract_accepts_registered_offline_provider():
    request = TaskRequest(
        task_id="offline-task-1",
        task_type="ai.task",
        objective="Run without network access",
        preferred_provider="offline",
    )
    assert request.preferred_provider == "offline"



def test_trusted_approval_can_authorize_free_calls_and_exact_models():
    approval = TrustedProviderApproval(
        "approval-free-1", "task-free-1", "operator-free-1",
        {"openrouter"}, False,
        allowed_models={"openai/gpt-oss-20b:free"},
        allow_free_calls=True,
    )
    assert approval.allow_free_calls is True
    assert approval.allowed_models == frozenset({"openai/gpt-oss-20b:free"})


def test_free_approval_requires_provider_allowlist():
    with pytest.raises(ValueError, match="free approval"):
        TrustedProviderApproval(
            "approval-free-2", "task-free-2", "operator-free-2",
            set(), False, allow_free_calls=True,
        )
