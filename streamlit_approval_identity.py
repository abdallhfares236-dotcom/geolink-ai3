"""Fail-closed Streamlit OIDC identity adapter for human approval decisions."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any
import re

_SUBJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$")


def _claim(user: Any, name: str) -> Any:
    if isinstance(user, Mapping):
        return user.get(name)
    try:
        return getattr(user, name)
    except Exception:
        return None


def resolve_streamlit_approver(
    user: Any, allowlisted_subjects: Iterable[str] = (),
) -> dict[str, Any]:
    """Return an admin principal only for a logged-in, explicitly allowlisted OIDC user.

    Role claims and UI-supplied values are intentionally ignored. The deployment
    allowlist is the sole source of admin authorization.
    """
    if _claim(user, "is_logged_in") is not True:
        return {"authenticated": False}
    subject = _claim(user, "sub")
    email = _claim(user, "email")
    if not isinstance(subject, str) or not _SUBJECT.fullmatch(subject):
        return {"authenticated": False}
    allowed = {
        item.strip() for item in allowlisted_subjects
        if isinstance(item, str) and item.strip()
    }
    email_key = email.strip().lower() if isinstance(email, str) else ""
    subject_allowed = subject in allowed
    email_allowed = (
        _claim(user, "email_verified") is True
        and bool(email_key)
        and email_key in {item.lower() for item in allowed}
    )
    if not (subject_allowed or email_allowed):
        return {"authenticated": False}
    return {"authenticated": True, "subject": subject, "role": "admin"}
