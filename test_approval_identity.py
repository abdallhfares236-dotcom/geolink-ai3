from approval_identity import agent_actor_id, approval_principal_from_session, verify_admin_token


def test_admin_token_is_constant_time_gated_and_requires_strong_configured_secret():
    secret = "x" * 40
    assert verify_admin_token(secret, secret) is True
    assert verify_admin_token("wrong", secret) is False
    assert verify_admin_token(secret, "") is False
    assert verify_admin_token(secret, "short") is False
    assert verify_admin_token(None, secret) is False


def test_approval_principal_requires_server_authenticated_session_and_admin_id():
    assert approval_principal_from_session({}, "owner") == {"authenticated": False}
    assert approval_principal_from_session(
        {"geolink_admin_authenticated": True}, ""
    ) == {"authenticated": False}
    assert approval_principal_from_session(
        {"geolink_admin_authenticated": True, "geolink_admin_authenticated_at": 1000},
        "geolink-owner", now=1001
    ) == {
        "authenticated": True, "subject": "geolink-owner", "role": "admin",
    }


def test_agent_actor_id_is_stable_bounded_and_rejects_untrusted_chat_ids():
    assert agent_actor_id("chat-123") == "geolink-agent-chat-123"
    assert agent_actor_id("bad id") is None
    assert agent_actor_id(None) is None


def test_admin_principal_cannot_be_forged_by_untrusted_role_or_string_flag():
    assert approval_principal_from_session(
        {"geolink_admin_authenticated": "true"}, "geolink-owner"
    ) == {"authenticated": False}
    assert approval_principal_from_session(
        {"geolink_admin_authenticated": True, "geolink_admin_authenticated_at": 1000},
        "owner with spaces", now=1001
    ) == {"authenticated": False}



def test_admin_approval_session_expires_after_fifteen_minutes_and_rejects_future_time():
    session = {
        "geolink_admin_authenticated": True,
        "geolink_admin_authenticated_at": 1000,
    }
    assert approval_principal_from_session(session, "geolink-owner", now=1000 + 899)["authenticated"] is True
    assert approval_principal_from_session(session, "geolink-owner", now=1000 + 901)["authenticated"] is False
    assert approval_principal_from_session(session, "geolink-owner", now=999)["authenticated"] is False
