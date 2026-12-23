import pytest

from scripts.record_workforce_decision import validate_dispatch_input


@pytest.mark.parametrize("action", ["request_changes", "reject", "start_retraining", "retire"])
def test_dispatch_allows_only_non_activation_review_decisions(action):
    validate_dispatch_input(action, "Reviewed by the operator.")


@pytest.mark.parametrize("action", ["approve_staging", "activate", "deploy", "unknown"])
def test_dispatch_rejects_activation_or_unknown_actions(action):
    with pytest.raises(ValueError, match="not enabled"):
        validate_dispatch_input(action, "")


@pytest.mark.parametrize("reason", [
    "api_key=secret-value",
    "Bearer abcdefghijklmnopqrstuvwxyz123456",
    "password: hunter2",
    "token=secret-value",
    "secret=hidden-value",
])
def test_dispatch_rejects_credentials_in_audit_reason(reason):
    with pytest.raises(ValueError, match="credentials"):
        validate_dispatch_input("reject", reason)


def test_dispatch_bounds_reason_length_and_type():
    with pytest.raises(ValueError, match="500 characters"):
        validate_dispatch_input("reject", "x" * 501)
    with pytest.raises(ValueError, match="500 characters"):
        validate_dispatch_input("reject", None)
