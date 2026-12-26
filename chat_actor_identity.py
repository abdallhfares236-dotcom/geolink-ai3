"""Opaque, chat-scoped identities for governed tool approval requests."""
from __future__ import annotations

import hashlib
import re

_SUBJECT = re.compile(r"^[^\\x00-\\x1f\\x7f]{1,512}$")
_CHAT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$")


def chat_actor_id(authenticated_subject: object, chat_id: object) -> str | None:
    """Return a stable non-reversible actor ID scoped to one authenticated chat."""
    if not isinstance(authenticated_subject, str):
        return None
    subject = authenticated_subject.strip()
    if not subject or not _SUBJECT.fullmatch(subject):
        return None
    if not isinstance(chat_id, str) or not _CHAT_ID.fullmatch(chat_id):
        return None
    digest = hashlib.sha256(f"{subject}\\0{chat_id}".encode("utf-8")).hexdigest()
    return f"geolink-chat-{digest[:40]}"
