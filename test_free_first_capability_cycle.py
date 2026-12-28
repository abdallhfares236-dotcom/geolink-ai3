import json
from pathlib import Path

from agent_skill_spec import parse_agent_skill_content

from free_first_capability_cycle import (
    CAPABILITY, CANDIDATE_ID, persist_learning_report, run_sqlite_fts5_trial,
)


def test_live_fts5_trial_executes_real_queries_and_is_only_review_eligible():
    report = run_sqlite_fts5_trial()
    assert report["capability"] == CAPABILITY
    assert report["measurements"]["samples"] == 30
    assert report["measurements"]["documents_indexed"] == 5000
    assert report["measurements"]["index_build_ms"] > 0
    assert report["measurements"]["candidate_hits"] == 30
    assert report["measurements"]["baseline_hits"] == 30
    assert report["candidate"]["candidate_id"] == CANDIDATE_ID
    assert report["decision"]["status"] == "needs_human_review"
    assert report["activation_permitted"] is False
    assert "not semantic/vector search" in report["scope_limit"]


def test_missing_database_never_claims_durable_learning():
    report = run_sqlite_fts5_trial()
    result = persist_learning_report(report, None)
    assert result == {"persistence": "not_configured", "stored": False}


def test_non_postgres_database_is_rejected_without_connection():
    report = run_sqlite_fts5_trial()
    result = persist_learning_report(report, "sqlite:///not-allowed.db")
    assert result == {"persistence": "rejected_non_postgresql_url", "stored": False}



def test_acquisition_skill_is_valid_portable_metadata_and_grants_no_tools():
    root = Path(__file__).parent
    content = (root / "skills/free-first-capability-acquisition/SKILL.md").read_text(encoding="utf-8")
    parsed = parse_agent_skill_content(
        content, expected_name="free-first-capability-acquisition",
        include_instructions=True,
    )
    assert parsed.name == "free-first-capability-acquisition"
    assert "human review" in (parsed.instructions or "").lower()
    metadata = json.loads(
        (root / "skills/free-first-capability-acquisition/skill.json").read_text(encoding="utf-8")
    )
    assert metadata["permissions"]["network_access"] is False
    assert metadata["permissions"]["paid_calls"] is False
    assert metadata["permissions"]["change_provider_routing"] is False
