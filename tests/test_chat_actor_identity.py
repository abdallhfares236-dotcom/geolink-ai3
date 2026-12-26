from chat_actor_identity import chat_actor_id


def test_chat_actor_id_is_stable_for_same_authenticated_user_and_chat():
    first = chat_actor_id("oidc-subject-123", "chat-abc")
    assert first == chat_actor_id("oidc-subject-123", "chat-abc")
    assert first.startswith("geolink-chat-")
    assert len(first) == len("geolink-chat-") + 40


def test_chat_actor_id_isolated_between_chats_and_users():
    baseline = chat_actor_id("oidc-subject-123", "chat-abc")
    assert baseline != chat_actor_id("oidc-subject-123", "chat-other")
    assert baseline != chat_actor_id("another-subject", "chat-abc")


def test_chat_actor_id_fails_closed_for_missing_or_invalid_identity():
    assert chat_actor_id(None, "chat-abc") is None
    assert chat_actor_id("", "chat-abc") is None
    assert chat_actor_id("subject", "bad chat id") is None
    assert chat_actor_id("subject", None) is None
    assert chat_actor_id("subject\\nforged", "chat-abc") is None
