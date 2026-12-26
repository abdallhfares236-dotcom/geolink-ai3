from __future__ import annotations

import pytest

import approval_store_factory
from approval_service import AuthenticatedApprovalService
from approval_store import ApprovalStore


def test_sqlite_remains_the_default_and_uses_registry_path(tmp_path):
    path = tmp_path / "state" / "approvals.sqlite3"
    service = approval_store_factory.create_approval_service_from_environment(
        environ={}, sqlite_path=str(path)
    )
    assert isinstance(service, AuthenticatedApprovalService)
    assert isinstance(service.store, ApprovalStore)
    assert path.exists()


def test_postgresql_backend_requires_database_url():
    with pytest.raises(ValueError, match="GEOLINK_DATABASE_URL is required"):
        approval_store_factory.create_approval_service_from_environment(
            environ={"GEOLINK_APPROVAL_BACKEND": "postgresql"}
        )


def test_postgresql_backend_rejects_non_postgresql_url():
    with pytest.raises(ValueError, match="must be a PostgreSQL"):
        approval_store_factory.create_approval_service_from_environment(
            environ={
                "GEOLINK_APPROVAL_BACKEND": "postgresql",
                "GEOLINK_DATABASE_URL": "sqlite:///not-postgres.db",
            }
        )


def test_unknown_backend_fails_closed():
    with pytest.raises(ValueError, match="must be sqlite or postgresql"):
        approval_store_factory.create_approval_service_from_environment(
            environ={"GEOLINK_APPROVAL_BACKEND": "automatic-fallback"}
        )


def test_postgresql_backend_selects_shared_store_without_creating_schema(monkeypatch):
    captured = {}

    class FakePostgresStore:
        def __init__(self, url):
            captured["url"] = url

        def create_request(self, **kwargs):
            return {}

        def get_or_create_pending_request(self, **kwargs):
            return {"request_id": "test-request", "created": True}

        def find_pending_request(self, **kwargs):
            return None

        def find_approved_request(self, **kwargs):
            return None

        def decide(self, *args, **kwargs):
            return {}

        def consume(self, *args, **kwargs):
            return {}

        def get_request(self, *args, **kwargs):
            return None

        def list_requests(self, *args, **kwargs):
            return []

    monkeypatch.setattr(approval_store_factory, "PostgreSQLApprovalStore", FakePostgresStore)
    service = approval_store_factory.create_approval_service_from_environment(
        environ={
            "GEOLINK_APPROVAL_BACKEND": "postgresql",
            "GEOLINK_DATABASE_URL": "postgresql://user:pass@example.invalid/geolink",
        }
    )
    assert isinstance(service, AuthenticatedApprovalService)
    assert isinstance(service.store, FakePostgresStore)
    assert captured["url"].startswith("postgresql://")


def test_skill_registry_uses_configured_approval_service_factory(tmp_path, monkeypatch):
    import skill_registry

    captured = {}

    class FakeService:
        def request(self, **kwargs):
            return {}

        def decide(self, *args, **kwargs):
            return {}

        def consume(self, *args, **kwargs):
            return {}

    service = FakeService()

    def factory(*, sqlite_path):
        captured["sqlite_path"] = sqlite_path
        return service

    monkeypatch.setattr(skill_registry, "create_approval_service_from_environment", factory)
    registry = skill_registry.SkillRegistry(
        skills_dir=str(tmp_path / "skills"),
        registry_file=str(tmp_path / "state" / "skills.json"),
        sandbox_dir=str(tmp_path / "sandbox"),
        sandbox_registry_file=str(tmp_path / "state" / "staged.json"),
        sandbox_runner=object(),
    )
    assert registry.approval_service is service
    assert captured["sqlite_path"].endswith("state/approvals.sqlite3")
