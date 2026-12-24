from __future__ import annotations

import pytest

from skill_effectiveness_review_admin import main


def test_review_admin_rejects_untrusted_context_before_database(monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/feature")
    monkeypatch.setenv("GITHUB_REPOSITORY", "abdallhfares236-dotcom/geolink-ai3")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("GITHUB_ACTOR", "attacker")
    monkeypatch.setenv("GEOLINK_GITHUB_TRIGGERING_ACTOR", "attacker")
    monkeypatch.setenv("GEOLINK_PORTABLE_SKILL_APPROVER_ALLOWLIST", "approved-admin")
    with pytest.raises(PermissionError, match="trusted portable-skill"):
        main(["list"])


def test_review_admin_requires_postgresql_after_identity_validation(monkeypatch):
    values = {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_REPOSITORY": "abdallhfares236-dotcom/geolink-ai3",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_ACTOR": "approved-admin",
        "GEOLINK_GITHUB_TRIGGERING_ACTOR": "approved-admin",
        "GEOLINK_PORTABLE_SKILL_APPROVER_ALLOWLIST": "approved-admin",
        "GEOLINK_APPROVAL_BACKEND": "sqlite",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit, match="GEOLINK_APPROVAL_BACKEND=postgresql"):
        main(["list"])
