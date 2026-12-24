from __future__ import annotations

import hashlib
import json

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from model_skill_execution_evidence import ModelSkillExecutionEvidenceStore


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def make_store():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    return engine, ModelSkillExecutionEvidenceStore("sqlite+pysqlite:///:memory:", engine=engine)


def evidence(**overrides):
    value = {
        "event_id": "invoke-001",
        "task_id": "task-001",
        "worker_id": "research-worker",
        "provider_id": "openrouter",
        "model_id": "provider/model:free",
        "objective_sha256": digest("find primary sources"),
        "skill_context_sha256": digest("skill instructions"),
        "selected_skills": [{
            "skill_name": "research-source-check",
            "revision": "7",
            "content_sha256": digest("skill body"),
        }],
        "result_sha256": digest("completed answer"),
        "outcome": "completed",
    }
    value.update(overrides)
    return value


def test_execution_evidence_is_idempotent_and_contains_only_digests_and_skill_refs():
    engine, store = make_store()
    try:
        first = store.record(**evidence())
        replay = store.record(**evidence())
        assert first["created"] is True
        assert replay["created"] is False
        assert first["evidence_sha256"] == replay["evidence_sha256"]
        saved = store.get("invoke-001")
        assert saved["task_id"] == "task-001"
        assert saved["worker_id"] == "research-worker"
        assert saved["provider_id"] == "openrouter"
        assert saved["model_id"] == "provider/model:free"
        assert saved["selected_skills"][0]["revision"] == "7"
        assert "find primary sources" not in json.dumps(saved)
        assert "skill instructions" not in json.dumps(saved)
        assert "completed answer" not in json.dumps(saved)
    finally:
        engine.dispose()


def test_execution_evidence_rejects_conflicting_replay():
    engine, store = make_store()
    try:
        store.record(**evidence())
        with pytest.raises(ValueError, match="replay conflicts"):
            store.record(**evidence(result_sha256=digest("different result")))
    finally:
        engine.dispose()


@pytest.mark.parametrize("field,value", [
    ("objective_sha256", "raw prompt text"),
    ("result_sha256", "raw output"),
    ("skill_context_sha256", "secret"),
])
def test_execution_evidence_rejects_raw_content_in_digest_fields(field, value):
    engine, store = make_store()
    try:
        with pytest.raises(ValueError, match="SHA-256"):
            store.record(**evidence(**{field: value}))
    finally:
        engine.dispose()


def test_execution_evidence_rejects_unknown_skill_metadata_fields():
    engine, store = make_store()
    try:
        skill = evidence()["selected_skills"][0]
        skill["instructions"] = "must not persist"
        with pytest.raises(ValueError, match="only its name"):
            store.record(**evidence(selected_skills=[skill]))
    finally:
        engine.dispose()


def test_execution_evidence_postgres_table_is_append_only_when_configured():
    import os
    from sqlalchemy.exc import DBAPIError

    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    store = ModelSkillExecutionEvidenceStore(url)
    try:
        saved = store.record(**evidence(event_id="pg-" + digest("event")[:16]))
        with pytest.raises(DBAPIError):
            with store.engine.begin() as connection:
                connection.execute(text("""
                    UPDATE geolink_model_skill_execution_evidence
                    SET worker_id='tampered' WHERE event_id=:event_id
                """), {"event_id": saved["event_id"]})
    finally:
        store.engine.dispose()



def test_execution_evidence_postgres_rejects_truncate_when_configured():
    import os
    from sqlalchemy.exc import DBAPIError

    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    store = ModelSkillExecutionEvidenceStore(url)
    try:
        with pytest.raises(DBAPIError):
            with store.engine.begin() as connection:
                connection.execute(text(
                    "TRUNCATE TABLE geolink_model_skill_execution_evidence"
                ))
    finally:
        store.engine.dispose()


def test_runtime_schema_rejects_invalid_digest_even_when_insert_bypasses_python_validation():
    engine, store = make_store()
    try:
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(text("""
                    INSERT INTO geolink_model_skill_execution_evidence (
                        event_id, task_id, worker_id, provider_id, model_id,
                        objective_sha256, skill_context_sha256, selected_skills_json,
                        result_sha256, outcome, evidence_sha256, recorded_at
                    ) VALUES (
                        'direct-invalid', 'task-1', 'worker-1', 'mock', NULL,
                        'not-a-sha256', NULL, '[]',
                        :result_sha256, 'completed', :evidence_sha256, '2026-12-24T00:00:00Z'
                    )
                """), {
                    "result_sha256": digest("result"),
                    "evidence_sha256": digest("evidence"),
                })
    finally:
        engine.dispose()
