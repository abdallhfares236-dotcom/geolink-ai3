from sqlalchemy import create_engine, text

from agent_capability_framework import SkillRegistry
from workforce_worker_bindings import (
    binding_for_proposal,
    resolve_active_proposal_bindings,
    skill_id_for_proposal,
)


def test_only_code_reviewed_proposal_prefixes_bind_to_builtin_skills():
    binding = binding_for_proposal(
        "staff-observed-queue-failed_tasks-42d19e06aee6",
        code_fingerprint="a" * 64,
        registry=SkillRegistry(),
    )
    assert binding is not None
    assert binding.skill_id == "coordination"
    assert binding.base_worker_id == "coordination_worker"
    assert binding.worker_id.startswith("coordination_worker--")
    assert binding.proposal_id == "staff-observed-queue-failed_tasks-42d19e06aee6"
    assert skill_id_for_proposal("staff-unreviewed-new-role-abc123") is None


def test_binding_worker_id_is_stable_and_proposal_scoped():
    first = binding_for_proposal("staff-observed-queue-failed_tasks-42d19e06aee6", code_fingerprint="a" * 64)
    second = binding_for_proposal("staff-observed-queue-failed_tasks-42d19e06aee6", code_fingerprint="a" * 64)
    other = binding_for_proposal("staff-observed-queue-failed_tasks-111111111111", code_fingerprint="a" * 64)
    other_revision = binding_for_proposal(
        "staff-observed-queue-failed_tasks-42d19e06aee6", code_fingerprint="b" * 64
    )
    assert first.worker_id == second.worker_id
    assert first.worker_id != other.worker_id
    assert first.worker_id != other_revision.worker_id


def test_resolver_prefers_human_staged_proposal_and_skips_rejected_candidates():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text("""
            CREATE TABLE geolink_workforce_proposals (
                proposal_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL
            )
        """))
        connection.execute(text("""
            CREATE TABLE geolink_workforce_lifecycle_heads (
                proposal_id TEXT PRIMARY KEY,
                status TEXT NOT NULL
            )
        """))
        connection.execute(text("""
            INSERT INTO geolink_workforce_proposals (proposal_id, created_at)
            VALUES
              ('staff-observed-queue-failed_tasks-old0000000', '2027-01-01T10:00:00+00:00'),
              ('staff-observed-queue-failed_tasks-new0000000', '2027-01-02T10:00:00+00:00'),
              ('staff-observed-queue-failed_tasks-reject0000', '2027-01-02T11:00:00+00:00')
        """))
        connection.execute(text("""
            INSERT INTO geolink_workforce_lifecycle_heads (proposal_id, status)
            VALUES
              ('staff-observed-queue-failed_tasks-old0000000', 'staging_approved'),
              ('staff-observed-queue-failed_tasks-new0000000', 'proposed'),
              ('staff-observed-queue-failed_tasks-reject0000', 'rejected')
        """))

    bindings = resolve_active_proposal_bindings(engine, code_fingerprint="a" * 64)
    binding = bindings["coordination"]
    assert binding.proposal_id == "staff-observed-queue-failed_tasks-old0000000"
    assert binding.lifecycle_status == "staging_approved"
    assert binding.worker_id.startswith("coordination_worker--")


def test_resolver_fails_closed_when_workforce_schema_is_not_installed():
    engine = create_engine("sqlite:///:memory:")
    assert resolve_active_proposal_bindings(engine, code_fingerprint="a" * 64) == {}


def test_resolver_returns_no_binding_when_no_reviewed_proposal_exists():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text("""
            CREATE TABLE geolink_workforce_proposals (
                proposal_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL
            )
        """))
        connection.execute(text("""
            CREATE TABLE geolink_workforce_lifecycle_heads (
                proposal_id TEXT PRIMARY KEY,
                status TEXT NOT NULL
            )
        """))
    assert resolve_active_proposal_bindings(engine, code_fingerprint="a" * 64) == {}


def test_worker_service_uses_proposal_scoped_identity_for_bound_skill():
    from worker_service import _skill_worker_binding_fields

    skill = SkillRegistry().get("coordination")
    binding = binding_for_proposal(
        "staff-observed-queue-failed_tasks-42d19e06aee6",
        code_fingerprint="a" * 64,
        registry=SkillRegistry(),
    )
    fields = _skill_worker_binding_fields(skill, binding)
    assert fields["worker_id"] == binding.worker_id
    assert fields["workforce_proposal_id"] == binding.proposal_id


def test_worker_service_keeps_unbound_skill_identity_unchanged():
    from worker_service import _skill_worker_binding_fields

    skill = SkillRegistry().get("research")
    fields = _skill_worker_binding_fields(skill, None)
    assert fields == {
        "worker_id": skill.worker_id,
        "workforce_proposal_id": None,
    }


def test_worker_code_fingerprint_is_stable_sha256_for_the_reviewed_runtime_surface():
    from workforce_worker_bindings import worker_code_fingerprint

    fingerprint = worker_code_fingerprint()
    assert len(fingerprint) == 64
    assert all(character in "0123456789abcdef" for character in fingerprint)
