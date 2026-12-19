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
    "/status": "status",
    "/providers": "providers",
    "/jobs": "jobs",
    "/skills": "skills",
    "/approvals": "approvals",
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
    background_markers = (
        "في الخلفية", "بعد إغلاق المحادثة", "بعد اغلاق المحادثة",
        "مهمة طويلة الأمد", "مهمة طويلة الامد", "تابع العمل بعد",
        "background task", "run in background", "long-running task",
    )
    if any(marker in text for marker in background_markers):
        return RouteDecision("background", "explicit background or durable-work request")

    team_markers = (
        "فريق الوكلاء", "شغّل الفريق", "شغل الفريق", "تعاون الوكلاء",
        "multi-agent team", "team workflow", "agent team",
    )
    if any(marker in text for marker in team_markers):
        return RouteDecision("team", "explicit multi-agent request")

    return RouteDecision("agent", "default conversational agent route")
