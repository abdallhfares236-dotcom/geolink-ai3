"""Deterministic front-door routing for the unified GeoLink conversation.

The router only selects an execution lane. It never grants permissions, enables
model billing, or treats user text as an approval.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RouteDecision:
    lane: str
    reason: str


_COMMANDS = {
    "/help": "help",
    "/capabilities": "capabilities",
    "/status": "status",
    "/providers": "providers",
    "/ask-once": "ask-once",
    "/tools": "tools",
    "/usage": "usage",
    "/api-tools": "api-tools",
    "/openapi-preview": "openapi-preview",
    "/jobs": "jobs",
    "/skills": "skills",
    "/approvals": "approvals",
    "/approve-tool": "approve-tool",
    "/reject-tool": "reject-tool",
    "/audit": "audit",
    "/strategy": "strategy",
    "/sandbox": "sandbox",
    "/handoff": "handoff",
}


def parse_chat_command(message: str) -> tuple[str, str] | None:
    """Parse an explicit slash command; ordinary conversation stays untouched."""
    text = (message or "").strip()
    if not text.startswith("/"):
        return None
    head, _, tail = text.partition(" ")
    command = _COMMANDS.get(head.lower())
    if command:
        return command, tail.strip()
    if head.lower() in {"/team", "/background", "/long", "/run-job", "/resume-job", "/propose-skill", "/promote-skill"}:
        return head.lower()[1:], tail.strip()
    return "unknown", text


def classify_request(message: str) -> RouteDecision:
    """Choose a safe lane from explicit user intent, defaulting to the agent."""
    command = parse_chat_command(message)
    if command:
        return RouteDecision("command", command[0])

    text = (message or "").casefold()
    action_markers = (
        "نفذ", "نفّذ", "شغل", "شغّل", "ابدأ", "اطلق", "أطلق",
        "كلف", "كلّف", "قم بتشغيل", "تشغيل", "تابع", "واصل", "استمر",
        "أريد تنفيذ", "اريد تنفيذ", "execute", "start", "launch",
    )
    explanatory_markers = (
        "اشرح", "ما هو", "ما هي", "ما معنى", "كيف يعمل", "كيف تعمل",
        "what is", "how does", "explain",
    )
    english_action_tokens = {"run", "execute", "start", "launch"}
    has_action_intent = (
        any(marker in text for marker in action_markers)
        or any(token.strip(".,!?؛؟:") in english_action_tokens for token in text.split())
    )
    is_explanatory = any(marker in text for marker in explanatory_markers)
    background_markers = (
        "في الخلفية", "بعد إغلاق المحادثة", "بعد اغلاق المحادثة",
        "مهمة طويلة الأمد", "مهمة طويلة الامد", "تابع العمل بعد",
        "background task", "run in background", "long-running task",
    )
    if not is_explanatory and any(marker in text for marker in background_markers) and (
        has_action_intent or "تابع العمل بعد" in text or "run in background" in text
    ):
        return RouteDecision("background", "explicit background or durable-work request")

    team_markers = (
        "فريق الوكلاء", "شغّل الفريق", "شغل الفريق", "تعاون الوكلاء",
        "multi-agent team", "team workflow", "agent team",
    )
    if not is_explanatory and any(marker in text for marker in team_markers) and has_action_intent:
        return RouteDecision("team", "explicit multi-agent execution request")

    return RouteDecision("agent", "default conversational agent route")
