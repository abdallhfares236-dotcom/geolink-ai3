from __future__ import annotations

import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from approval_service import AuthenticatedApprovalService
from postgres_approval_store import PostgreSQLApprovalStore
from governance import GovernanceManager
from postgres_portable_skill_catalog import (
    PostgreSQLPortableSkillCatalog,
    PostgreSQLPortableSkillLifecycle,
)
from skill_registry import SkillRegistry
from portable_skill_context import ApprovedPortableSkillContext


DATABASE_URL = os.getenv("GEOLINK_TEST_POSTGRES_URL", "").strip()
pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="GEOLINK_TEST_POSTGRES_URL is not configured",
)


class FakeSandbox:
    def run_python(self, source):
        return {"status": "completed", "stdout": '__GEOLINK_SKILL_RESULT__{"ok":true}\n'}


def make_postgres(tmp_path):
    parsed = make_url(DATABASE_URL)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    schema = "geolink_portable_" + uuid.uuid4().hex[:12]
    admin = create_engine(parsed, future=True)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query).render_as_string(hide_password=False)
    engine = create_engine(scoped_url, pool_pre_ping=True, future=True)
    PostgreSQLPortableSkillCatalog.initialize_schema(engine)
    PostgreSQLApprovalStore.initialize_schema(engine)
    catalog = PostgreSQLPortableSkillCatalog(scoped_url, engine=engine)

    approvals = PostgreSQLApprovalStore(scoped_url, engine=engine)
    approval_service = AuthenticatedApprovalService(
        approvals,
        principal_provider=lambda: {
            "authenticated": True, "subject": "human-admin", "role": "admin",
        },
    )
    registry = SkillRegistry(
        skills_dir=str(tmp_path / "skills"),
        registry_file=str(tmp_path / "state" / "skills.json"),
        sandbox_dir=str(tmp_path / "sandbox"),
        sandbox_registry_file=str(tmp_path / "state" / "staged.json"),
        governance=GovernanceManager(str(tmp_path / "state" / "governance")),
        sandbox_runner=FakeSandbox(),
        approval_service=approval_service,
    )
    lifecycle = PostgreSQLPortableSkillLifecycle(registry, catalog)
    return admin, schema, engine, catalog, registry, lifecycle, approvals


def write_skill(root: Path, *, body: str = "Use approved read-only references.", allowed: str = "Read Search"):
    folder = root / "safe-research"
    folder.mkdir(exist_ok=True)
    (folder / "SKILL.md").write_text(
        "---\n"
        "name: safe-research\n"
        "description: Research public sources and record evidence.\n"
        "metadata:\n"
        "  version: '1.0.0'\n"
        f"allowed-tools: '{allowed}'\n"
        "---\n\n"
        f"{body}\n",
        encoding="utf-8",
    )
    return folder


def cleanup(admin, schema, engine, catalog):
    catalog.close()
    approvals = None  # the approval store shares the fixture engine
    engine.dispose()
    with admin.begin() as connection:
        connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
    admin.dispose()


def test_postgres_lifecycle_requires_digest_bound_approval_and_never_grants_tools(tmp_path):
    admin, schema, engine, catalog, registry, lifecycle, approvals = make_postgres(tmp_path)
    try:
        write_skill(registry.skills_dir)
        staged = lifecycle.stage("safe-research")
        assert staged["status"] == "quarantined"
        assert staged["entry"]["manifest"]["name"] == "safe-research"
        assert "skill_dir" not in staged["entry"]["manifest"]
        assert staged["entry"]["tool_permissions"] == []
        with pytest.raises(PermissionError):
            lifecycle.load_approved_for_context("safe-research")

        request = lifecycle.request_activation("safe-research")
        assert request["status"] == "pending"
        assert lifecycle.decide_activation(request["request_id"], decision="approve")["status"] == "approved"
        activated = lifecycle.activate("safe-research")
        assert activated["status"] == "approved_for_context"
        assert approvals.get_request(request["request_id"])["status"] == "consumed"

        loaded = lifecycle.load_approved_for_context("safe-research")
        assert loaded["manifest"]["instructions"] == "Use approved read-only references."
        assert loaded["trust_boundary"] == "untrusted_instructions"
        assert loaded["tool_permissions"] == []
        assert loaded["network_access"] is False
        assert loaded["code_execution"] is False
        assert loaded["catalog_version"] == 2
    finally:
        cleanup(admin, schema, engine, catalog)


def test_postgres_catalog_resets_approval_on_content_change_and_fences_old_request(tmp_path):
    admin, schema, engine, catalog, registry, lifecycle, _ = make_postgres(tmp_path)
    try:
        folder = write_skill(registry.skills_dir)
        lifecycle.stage("safe-research")
        request = lifecycle.request_activation("safe-research")
        assert catalog.get("safe-research")["approval_request_id"] == request["request_id"]

        (folder / "SKILL.md").write_text(
            (folder / "SKILL.md").read_text(encoding="utf-8").replace(
                "Use approved read-only references.", "Changed instructions require fresh review."
            ),
            encoding="utf-8",
        )
        changed = lifecycle.stage("safe-research")
        assert changed["entry"]["version"] == 2
        assert changed["entry"]["status"] == "quarantined"
        assert changed["entry"]["approval_request_id"] is None
        assert lifecycle.activate("safe-research")["status"] == "approval_required"
        new_request = lifecycle.request_activation("safe-research")
        assert new_request["request_id"] != request["request_id"]
    finally:
        cleanup(admin, schema, engine, catalog)


def test_postgres_approval_reuse_is_bound_to_actor_role(tmp_path):
    admin, schema, engine, catalog, registry, lifecycle, _ = make_postgres(tmp_path)
    try:
        write_skill(registry.skills_dir)
        lifecycle.stage("safe-research")
        admin_request = lifecycle.request_activation("safe-research", actor_role="admin")
        researcher_request = lifecycle.request_activation("safe-research", actor_role="researcher")
        assert admin_request["request_id"] != researcher_request["request_id"]
        entry = catalog.get("safe-research")
        assert entry["approval_request_id"] == researcher_request["request_id"]
        assert entry["approval_actor_role"] == "researcher"
        assert lifecycle.activate("safe-research", actor_role="admin")["status"] == "approval_required"
    finally:
        cleanup(admin, schema, engine, catalog)


def test_postgres_catalog_uses_row_locked_idempotent_staging_across_connections(tmp_path):
    admin, schema, engine, catalog, registry, lifecycle, _ = make_postgres(tmp_path)
    try:
        write_skill(registry.skills_dir)
        manifest = lifecycle._read_current("safe-research")[0]
        manifest.pop("skill_dir", None)
        digest = lifecycle._read_current("safe-research")[1]

        def stage_once(_):
            return catalog.stage(
                skill_name="safe-research", content_sha256=digest,
                manifest=manifest,
                skill_content=(registry.skills_dir / "safe-research" / "SKILL.md").read_bytes().decode("utf-8"),
                actor_role="researcher",
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            entries = list(pool.map(stage_once, range(8)))
        assert {entry["version"] for entry in entries} == {1}
        assert catalog.list(status="quarantined")[0]["skill_name"] == "safe-research"
    finally:
        cleanup(admin, schema, engine, catalog)


def test_postgres_catalog_approval_attachment_is_compare_and_swap(tmp_path):
    admin, schema, engine, catalog, registry, lifecycle, _ = make_postgres(tmp_path)
    try:
        write_skill(registry.skills_dir)
        entry = lifecycle.stage("safe-research")["entry"]
        digest = entry["content_sha256"]
        assert catalog.attach_approval(
            skill_name="safe-research", content_sha256=digest,
            request_id="request-one", actor_role="admin",
        )
        assert not catalog.attach_approval(
            skill_name="safe-research", content_sha256=digest,
            request_id="request-two", actor_role="researcher",
        )
        assert catalog.attach_approval(
            skill_name="safe-research", content_sha256=digest,
            request_id="request-two", actor_role="researcher",
            expected_request_id="request-one",
        )
        stored = catalog.get("safe-research")
        assert stored["approval_request_id"] == "request-two"
        assert stored["approval_actor_role"] == "researcher"
    finally:
        cleanup(admin, schema, engine, catalog)


def test_postgres_activation_does_not_consume_approval_when_catalog_binding_changes(tmp_path):
    admin, schema, engine, catalog, registry, lifecycle, approvals = make_postgres(tmp_path)
    try:
        write_skill(registry.skills_dir)
        lifecycle.stage("safe-research")
        request = lifecycle.request_activation("safe-research")
        assert lifecycle.decide_activation(request["request_id"], decision="approve")["status"] == "approved"

        # Simulate a concurrent catalog revision after the approval was granted.
        entry = catalog.get("safe-research")
        arguments, definition = lifecycle._binding(entry)
        with engine.begin() as connection:
            connection.execute(text("""
                UPDATE geolink_portable_skills
                SET approval_request_id=NULL, approval_actor_role=NULL
                WHERE skill_name='safe-research'
            """))
        result = approvals.consume_and_activate_portable_skill(
            request["request_id"], tool_name=lifecycle.TOOL_NAME,
            actor_role="admin", actor_id=lifecycle.REQUESTED_BY,
            arguments=arguments, definition=definition,
            skill_name="safe-research", content_sha256=entry["content_sha256"],
        )
        assert result["status"] == "catalog_changed"
        assert approvals.get_request(request["request_id"])["status"] == "approved"
        assert catalog.get("safe-research")["status"] == "quarantined"
    finally:
        cleanup(admin, schema, engine, catalog)


def test_postgres_skill_activation_is_single_winner_across_workers(tmp_path):
    admin, schema, engine, catalog, registry, lifecycle, approvals = make_postgres(tmp_path)
    try:
        write_skill(registry.skills_dir)
        lifecycle.stage("safe-research")
        request = lifecycle.request_activation("safe-research")
        lifecycle.decide_activation(request["request_id"], decision="approve")
        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(
                lambda _: lifecycle.activate("safe-research"), range(6)
            ))
        assert sum(result["ok"] for result in outcomes) == 1
        assert approvals.get_request(request["request_id"])["status"] == "consumed"
        assert catalog.get("safe-research")["status"] == "approved_for_context"
    finally:
        cleanup(admin, schema, engine, catalog)


def test_postgres_approved_skill_context_loads_on_a_remote_worker_without_local_files(tmp_path):
    admin, schema, engine, catalog, registry, lifecycle, _ = make_postgres(tmp_path)
    try:
        write_skill(registry.skills_dir, body="Prefer primary sources and cite evidence.")
        lifecycle.stage("safe-research")
        assert "skill_content" not in catalog.get("safe-research")
        assert catalog.get("safe-research", include_skill_content=True)["skill_content"].startswith("---")

        # A second host with no local SKILL.md can request, receive human approval,
        # activate, and load the digest-bound skill using PostgreSQL alone.
        remote_registry = SkillRegistry(
            skills_dir=str(tmp_path / "remote-worker-skills"),
            registry_file=str(tmp_path / "remote-state" / "skills.json"),
            sandbox_dir=str(tmp_path / "remote-sandbox"),
            sandbox_registry_file=str(tmp_path / "remote-state" / "staged.json"),
            governance=GovernanceManager(str(tmp_path / "remote-state" / "governance")),
            sandbox_runner=FakeSandbox(),
            approval_service=registry.approval_service,
        )
        remote_lifecycle = PostgreSQLPortableSkillLifecycle(remote_registry, catalog)
        request = remote_lifecycle.request_activation("safe-research")
        assert request["status"] == "pending"
        remote_lifecycle.decide_activation(request["request_id"], decision="approve")
        assert remote_lifecycle.activate("safe-research")["status"] == "approved_for_context"
        resolver = ApprovedPortableSkillContext(remote_lifecycle)
        worker = type("Worker", (), {"definition": type("Definition", (), {"role": "researcher"})()})()
        context = resolver(None, worker)
        assert "Prefer primary sources and cite evidence." in context
        assert catalog.get("safe-research")["tool_permissions"] == []
        assert catalog.get("safe-research")["network_access"] is False
        assert catalog.get("safe-research")["code_execution"] is False

        lifecycle.deactivate("safe-research")
        assert resolver(None, worker) is None
    finally:
        cleanup(admin, schema, engine, catalog)


def test_postgres_worker_rejects_corrupted_persisted_skill_body(tmp_path):
    admin, schema, engine, catalog, registry, lifecycle, _ = make_postgres(tmp_path)
    try:
        write_skill(registry.skills_dir)
        lifecycle.stage("safe-research")
        request = lifecycle.request_activation("safe-research")
        lifecycle.decide_activation(request["request_id"], decision="approve")
        lifecycle.activate("safe-research")
        with engine.begin() as connection:
            connection.execute(text("""
                UPDATE geolink_portable_skills
                SET skill_content=:content
                WHERE skill_name='safe-research'
            """), {"content": "tampered content"})
        with pytest.raises(ValueError, match="content digest mismatch"):
            lifecycle.load_approved_for_context("safe-research")
    finally:
        cleanup(admin, schema, engine, catalog)


def test_postgres_restaging_same_approved_digest_backfills_legacy_body_without_reapproval(tmp_path):
    admin, schema, engine, catalog, registry, lifecycle, _ = make_postgres(tmp_path)
    try:
        folder = write_skill(registry.skills_dir)
        lifecycle.stage("safe-research")
        request = lifecycle.request_activation("safe-research")
        lifecycle.decide_activation(request["request_id"], decision="approve")
        lifecycle.activate("safe-research")
        before = catalog.get("safe-research")
        with engine.begin() as connection:
            connection.execute(text("""
                UPDATE geolink_portable_skills
                SET skill_content=NULL
                WHERE skill_name='safe-research'
            """))

        manifest, digest = lifecycle._read_current("safe-research")
        manifest.pop("skill_dir", None)
        content = (folder / "SKILL.md").read_bytes().decode("utf-8")
        backfilled = catalog.stage(
            skill_name="safe-research", content_sha256=digest,
            manifest=manifest, skill_content=content, actor_role="admin",
        )
        assert backfilled["status"] == "approved_for_context"
        assert backfilled["version"] == before["version"]
        loaded = lifecycle.load_approved_for_context("safe-research")
        assert loaded["manifest"]["instructions"] == "Use approved read-only references."
    finally:
        cleanup(admin, schema, engine, catalog)
