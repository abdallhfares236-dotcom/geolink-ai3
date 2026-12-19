"""Small, fail-closed identity helpers for the optional shared-admin approval gate."""
from __future__ import annotations

import hmac
import re
import time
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


def approval_principal_from_session(
    session: Mapping[str, object], admin_id: object, *,
    now: float | None = None, max_age_seconds: int = 900,
) -> dict[str, object]:
    """Return a short-lived admin principal only after server-side token authentication."""
    if session.get("geolink_admin_authenticated") is not True:
        return {"authenticated": False}
    if not isinstance(admin_id, str) or not _ADMIN_ID.fullmatch(admin_id):
        return {"authenticated": False}
    authenticated_at = session.get("geolink_admin_authenticated_at")
    if isinstance(authenticated_at, bool) or not isinstance(authenticated_at, (int, float)):
        return {"authenticated": False}
    current = float(now if now is not None else time.time())
    if (not 1 <= max_age_seconds <= 3600 or authenticated_at > current
            or current - authenticated_at > max_age_seconds):
        return {"authenticated": False}
    return {"authenticated": True, "subject": admin_id, "role": "admin"}


def agent_actor_id(chat_id: object) -> str | None:
    """Create a stable, bounded service identity scoped to one persisted chat."""
    if not isinstance(chat_id, str) or not _CHAT_ID.fullmatch(chat_id):
        return None
    return f"geolink-agent-{chat_id}"[:128]
