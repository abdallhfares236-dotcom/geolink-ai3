"""Small, fail-closed identity helpers for the optional shared-admin approval gate."""
from __future__ import annotations

import hmac
import re
from collections.abc import Mapping

_ADMIN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$")
_CHAT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,100}$")


def verify_admin_token(candidate: object, configured_token: object) -> bool:
    """Compare a supplied bearer secret without timing-sensitive string equality."""
    if not isinstance(candidate, str) or not candidate:
        return False
    if not isinstance(configured_token, str) or len(configured_token) < 32:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), configured_token.encode("utf-8"))


def approval_principal_from_session(session: Mapping[str, object], admin_id: object) -> dict[str, object]:
    """Return an admin principal only after the server-side token callback authenticated it."""
    if session.get("geolink_admin_authenticated") is not True:
        return {"authenticated": False}
    if not isinstance(admin_id, str) or not _ADMIN_ID.fullmatch(admin_id):
        return {"authenticated": False}
    return {"authenticated": True, "subject": admin_id, "role": "admin"}


def agent_actor_id(chat_id: object) -> str | None:
    """Create a stable, bounded service identity scoped to one persisted chat."""
    if not isinstance(chat_id, str) or not _CHAT_ID.fullmatch(chat_id):
        return None
    return f"geolink-agent-{chat_id}"[:128]
