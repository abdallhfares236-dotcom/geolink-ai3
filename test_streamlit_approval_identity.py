from types import SimpleNamespace

from streamlit_approval_identity import resolve_streamlit_approver


def test_requires_logged_in_oidc_identity_and_explicit_allowlist():
    user = SimpleNamespace(
        is_logged_in=True, sub="oidc:user-123", email="admin@example.org", email_verified=True,
        role="admin",
    )
    assert resolve_streamlit_approver(user, []) == {"authenticated": False}
    assert resolve_streamlit_approver(user, ["other@example.org"]) == {"authenticated": False}
    assert resolve_streamlit_approver(user, ["ADMIN@example.org"]) == {
        "authenticated": True, "subject": "oidc:user-123", "role": "admin",
    }


def test_rejects_untrusted_or_missing_identity_claims():
    assert resolve_streamlit_approver(
        SimpleNamespace(is_logged_in=False, sub="oidc:user-123"),
        ["oidc:user-123"],
    ) == {"authenticated": False}
    assert resolve_streamlit_approver(
        SimpleNamespace(is_logged_in=True, sub="oidc:user-456", email="admin@example.org", email_verified=False),
        ["admin@example.org"],
    ) == {"authenticated": False}
    assert resolve_streamlit_approver(
        {"is_logged_in": True, "sub": "oidc:user-123"},
        ["oidc:user-123"],
    ) == {"authenticated": True, "subject": "oidc:user-123", "role": "admin"}
