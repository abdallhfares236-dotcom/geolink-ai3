"""Append-only evidence for model executions that used portable skill instructions.

This ledger is deliberately separate from signed sandbox benchmark attestations.
It stores identifiers and cryptographic digests only; prompts, skill bodies, model
outputs, credentials, and provider response payloads are never persisted.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine


_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_OUTCOMES = frozenset({"completed", "failed"})


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _required_text(value: Any, field: str, *, limit: int = 200) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{field} must be a non-empty bounded string")
    return value.strip()


def _digest(value: Any, field: str, *, optional: bool = False) -> str | None:
    if optional and value is None:
        return None
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(f"{field} must be a lowercase SHA-256 digest")
    return value


class ModelSkillExecutionEvidenceStore:
    """Persist privacy-preserving, idempotent evidence for model/skill task execution."""

    def __init__(self, database_url: str, *, engine: Engine | None = None) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a database URL is required")
        if engine is None and not database_url.startswith(
            ("postgresql://", "postgresql+psycopg://", "postgres://")
        ):
            raise ValueError("model skill execution evidence requires PostgreSQL")
        normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1).replace(
            "postgresql://", "postgresql+psycopg://", 1
        )
        self.engine = engine or create_engine(normalized, pool_pre_ping=True, future=True)
        self._initialize()

    def _initialize(self) -> None:
        with self.engine.begin() as connection:
            if self.engine.dialect.name == "postgresql":
                digest_checks = {
                    "objective_sha256": "objective_sha256 ~ '^[a-f0-9]{64}$'",
                    "skill_context_sha256": "skill_context_sha256 ~ '^[a-f0-9]{64}$'",
                    "result_sha256": "result_sha256 ~ '^[a-f0-9]{64}$'",
                    "evidence_sha256": "evidence_sha256 ~ '^[a-f0-9]{64}$'",
                }
            else:
                digest_checks = {
                    name: f"length({name}) = 64 AND {name} NOT GLOB '*[^0-9a-f]*'"
                    for name in ("objective_sha256", "skill_context_sha256", "result_sha256", "evidence_sha256")
                }
            connection.execute(text(f"""
                CREATE TABLE IF NOT EXISTS geolink_model_skill_execution_evidence (
                    event_id VARCHAR(200) PRIMARY KEY,
                    task_id VARCHAR(200) NOT NULL,
                    worker_id VARCHAR(120) NOT NULL,
                    provider_id VARCHAR(80) NOT NULL,
                    model_id VARCHAR(200),
                    objective_sha256 CHAR(64) NOT NULL CHECK ({digest_checks['objective_sha256']}),
                    skill_context_sha256 CHAR(64) CHECK (
                        skill_context_sha256 IS NULL OR ({digest_checks['skill_context_sha256']})
                    ),
                    selected_skills_json TEXT NOT NULL,
                    result_sha256 CHAR(64) NOT NULL CHECK ({digest_checks['result_sha256']}),
                    outcome VARCHAR(32) NOT NULL CHECK (outcome IN ('completed','failed')),
                    evidence_sha256 CHAR(64) NOT NULL CHECK ({digest_checks['evidence_sha256']}),
                    recorded_at VARCHAR(40) NOT NULL
                )
            """))
            connection.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_geolink_model_skill_evidence_task
                ON geolink_model_skill_execution_evidence(task_id, recorded_at)
            """))
            if self.engine.dialect.name == "postgresql":
                connection.execute(text("""
                    CREATE OR REPLACE FUNCTION geolink_reject_model_skill_evidence_mutation()
                    RETURNS trigger LANGUAGE plpgsql AS $geolink$
                    BEGIN
                        RAISE EXCEPTION 'model skill execution evidence is append-only';
                    END;
                    $geolink$
                """))
                connection.execute(text("""
                    DROP TRIGGER IF EXISTS trg_geolink_model_skill_evidence_immutable
                    ON geolink_model_skill_execution_evidence
                """))
                connection.execute(text("""
                    CREATE TRIGGER trg_geolink_model_skill_evidence_immutable
                    BEFORE UPDATE OR DELETE ON geolink_model_skill_execution_evidence
                    FOR EACH ROW EXECUTE FUNCTION geolink_reject_model_skill_evidence_mutation()
                """))
    @staticmethod
    def _validate_skills(skills: Any) -> list[dict[str, str]]:
        if not isinstance(skills, (list, tuple)) or len(skills) > 32:
            raise ValueError("selected_skills must contain at most 32 skill references")
        normalized: list[dict[str, str]] = []
        seen: set[str] = set()
        for skill in skills:
            if not isinstance(skill, dict) or set(skill) != {
                "skill_name", "revision", "content_sha256"
            }:
                raise ValueError("each selected skill must contain only its name, revision, and digest")
            name = _required_text(skill["skill_name"], "skill_name", limit=64)
            raw_revision = skill["revision"]
            if isinstance(raw_revision, bool) or not isinstance(raw_revision, (str, int)):
                raise ValueError("revision must be a bounded string or integer")
            revision = _required_text(str(raw_revision), "revision", limit=80)
            content_sha256 = _digest(skill["content_sha256"], "content_sha256")
            if name in seen:
                raise ValueError("selected skill names must be unique")
            seen.add(name)
            normalized.append({
                "skill_name": name,
                "revision": revision,
                "content_sha256": content_sha256,
            })
        return sorted(normalized, key=lambda item: item["skill_name"])

    def record(
        self,
        *,
        event_id: str,
        task_id: str,
        worker_id: str,
        provider_id: str,
        model_id: str | None,
        objective_sha256: str,
        skill_context_sha256: str | None,
        selected_skills: list[dict[str, Any]] | tuple[dict[str, Any], ...],
        result_sha256: str,
        outcome: str = "completed",
    ) -> dict[str, Any]:
        fields = {
            "event_id": _required_text(event_id, "event_id"),
            "task_id": _required_text(task_id, "task_id"),
            "worker_id": _required_text(worker_id, "worker_id", limit=120),
            "provider_id": _required_text(provider_id, "provider_id", limit=80).lower(),
            "model_id": None if model_id is None else _required_text(model_id, "model_id"),
            "objective_sha256": _digest(objective_sha256, "objective_sha256"),
            "skill_context_sha256": _digest(
                skill_context_sha256, "skill_context_sha256", optional=True
            ),
            "selected_skills": self._validate_skills(selected_skills),
            "result_sha256": _digest(result_sha256, "result_sha256"),
            "outcome": _required_text(outcome, "outcome", limit=32),
        }
        if fields["outcome"] not in _OUTCOMES:
            raise ValueError("outcome must be completed or failed")
        payload = _canonical(fields)
        evidence_sha256 = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        params = {
            **{key: value for key, value in fields.items() if key != "selected_skills"},
            "selected_skills_json": _canonical(fields["selected_skills"]),
            "evidence_sha256": evidence_sha256,
            "recorded_at": now,
        }
        with self.engine.begin() as connection:
            inserted = connection.execute(text("""
                INSERT INTO geolink_model_skill_execution_evidence (
                    event_id,task_id,worker_id,provider_id,model_id,objective_sha256,
                    skill_context_sha256,selected_skills_json,result_sha256,outcome,
                    evidence_sha256,recorded_at
                ) VALUES (
                    :event_id,:task_id,:worker_id,:provider_id,:model_id,:objective_sha256,
                    :skill_context_sha256,:selected_skills_json,:result_sha256,:outcome,
                    :evidence_sha256,:recorded_at
                )
                ON CONFLICT(event_id) DO NOTHING
            """), params)
            saved = connection.execute(text("""
                SELECT evidence_sha256 FROM geolink_model_skill_execution_evidence
                WHERE event_id=:event_id
            """), {"event_id": fields["event_id"]}).mappings().one()
            if saved["evidence_sha256"] != evidence_sha256:
                raise ValueError("execution evidence event_id replay conflicts with prior evidence")
        return {
            "event_id": fields["event_id"],
            "evidence_sha256": evidence_sha256,
            "created": inserted.rowcount == 1,
        }

    def get(self, event_id: str) -> dict[str, Any] | None:
        event_id = _required_text(event_id, "event_id")
        with self.engine.connect() as connection:
            row = connection.execute(text("""
                SELECT * FROM geolink_model_skill_execution_evidence WHERE event_id=:event_id
            """), {"event_id": event_id}).mappings().first()
        if row is None:
            return None
        item = dict(row)
        item["selected_skills"] = json.loads(item.pop("selected_skills_json"))
        return item
"
            else:
                digest_check = " NOT GLOB '*[^0-9a-f]*' AND length({column}) = 64"
            objective_check = (
                "objective_sha256" + digest_check.format(column="objective_sha256")
                if "{column}" in digest_check else "objective_sha256" + digest_check
            )
            skill_check = (
                "skill_context_sha256" + digest_check.format(column="skill_context_sha256")
                if "{column}" in digest_check else "skill_context_sha256" + digest_check
            )
            result_check = (
                "result_sha256" + digest_check.format(column="result_sha256")
                if "{column}" in digest_check else "result_sha256" + digest_check
            )
            evidence_check = (
                "evidence_sha256" + digest_check.format(column="evidence_sha256")
                if "{column}" in digest_check else "evidence_sha256" + digest_check
            )
            connection.execute(text(f"""
                CREATE TABLE IF NOT EXISTS geolink_model_skill_execution_evidence (
                    event_id VARCHAR(200) PRIMARY KEY,
                    task_id VARCHAR(200) NOT NULL,
                    worker_id VARCHAR(120) NOT NULL,
                    provider_id VARCHAR(80) NOT NULL,
                    model_id VARCHAR(200),
                    objective_sha256 CHAR(64) NOT NULL CHECK ({objective_check}),
                    skill_context_sha256 CHAR(64) CHECK (
                        skill_context_sha256 IS NULL OR ({skill_check})
                    ),
                    selected_skills_json TEXT NOT NULL,
                    result_sha256 CHAR(64) NOT NULL CHECK ({result_check}),
                    outcome VARCHAR(32) NOT NULL CHECK (outcome IN ('completed','failed')),
                    evidence_sha256 CHAR(64) NOT NULL CHECK ({evidence_check}),
                    recorded_at VARCHAR(40) NOT NULL
                )
            """))
            connection.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_geolink_model_skill_evidence_task
                ON geolink_model_skill_execution_evidence(task_id, recorded_at)
            """))
            if self.engine.dialect.name == "postgresql":
                connection.execute(text("""
                    CREATE OR REPLACE FUNCTION geolink_reject_model_skill_evidence_mutation()
                    RETURNS trigger LANGUAGE plpgsql AS $geolink$
                    BEGIN
                        RAISE EXCEPTION 'model skill execution evidence is append-only';
                    END;
                    $geolink$
                """))
                connection.execute(text("""
                    DROP TRIGGER IF EXISTS trg_geolink_model_skill_evidence_immutable
                    ON geolink_model_skill_execution_evidence
                """))
                connection.execute(text("""
                    CREATE TRIGGER trg_geolink_model_skill_evidence_immutable
                    BEFORE UPDATE OR DELETE ON geolink_model_skill_execution_evidence
                    FOR EACH ROW EXECUTE FUNCTION geolink_reject_model_skill_evidence_mutation()
                """))

    @staticmethod
    def _validate_skills(skills: Any) -> list[dict[str, str]]:
        if not isinstance(skills, (list, tuple)) or len(skills) > 32:
            raise ValueError("selected_skills must contain at most 32 skill references")
        normalized: list[dict[str, str]] = []
        seen: set[str] = set()
        for skill in skills:
            if not isinstance(skill, dict) or set(skill) != {
                "skill_name", "revision", "content_sha256"
            }:
                raise ValueError("each selected skill must contain only its name, revision, and digest")
            name = _required_text(skill["skill_name"], "skill_name", limit=64)
            raw_revision = skill["revision"]
            if isinstance(raw_revision, bool) or not isinstance(raw_revision, (str, int)):
                raise ValueError("revision must be a bounded string or integer")
            revision = _required_text(str(raw_revision), "revision", limit=80)
            content_sha256 = _digest(skill["content_sha256"], "content_sha256")
            if name in seen:
                raise ValueError("selected skill names must be unique")
            seen.add(name)
            normalized.append({
                "skill_name": name,
                "revision": revision,
                "content_sha256": content_sha256,
            })
        return sorted(normalized, key=lambda item: item["skill_name"])

    def record(
        self,
        *,
        event_id: str,
        task_id: str,
        worker_id: str,
        provider_id: str,
        model_id: str | None,
        objective_sha256: str,
        skill_context_sha256: str | None,
        selected_skills: list[dict[str, Any]] | tuple[dict[str, Any], ...],
        result_sha256: str,
        outcome: str = "completed",
    ) -> dict[str, Any]:
        fields = {
            "event_id": _required_text(event_id, "event_id"),
            "task_id": _required_text(task_id, "task_id"),
            "worker_id": _required_text(worker_id, "worker_id", limit=120),
            "provider_id": _required_text(provider_id, "provider_id", limit=80).lower(),
            "model_id": None if model_id is None else _required_text(model_id, "model_id"),
            "objective_sha256": _digest(objective_sha256, "objective_sha256"),
            "skill_context_sha256": _digest(
                skill_context_sha256, "skill_context_sha256", optional=True
            ),
            "selected_skills": self._validate_skills(selected_skills),
            "result_sha256": _digest(result_sha256, "result_sha256"),
            "outcome": _required_text(outcome, "outcome", limit=32),
        }
        if fields["outcome"] not in _OUTCOMES:
            raise ValueError("outcome must be completed or failed")
        payload = _canonical(fields)
        evidence_sha256 = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        params = {
            **{key: value for key, value in fields.items() if key != "selected_skills"},
            "selected_skills_json": _canonical(fields["selected_skills"]),
            "evidence_sha256": evidence_sha256,
            "recorded_at": now,
        }
        with self.engine.begin() as connection:
            inserted = connection.execute(text("""
                INSERT INTO geolink_model_skill_execution_evidence (
                    event_id,task_id,worker_id,provider_id,model_id,objective_sha256,
                    skill_context_sha256,selected_skills_json,result_sha256,outcome,
                    evidence_sha256,recorded_at
                ) VALUES (
                    :event_id,:task_id,:worker_id,:provider_id,:model_id,:objective_sha256,
                    :skill_context_sha256,:selected_skills_json,:result_sha256,:outcome,
                    :evidence_sha256,:recorded_at
                )
                ON CONFLICT(event_id) DO NOTHING
            """), params)
            saved = connection.execute(text("""
                SELECT evidence_sha256 FROM geolink_model_skill_execution_evidence
                WHERE event_id=:event_id
            """), {"event_id": fields["event_id"]}).mappings().one()
            if saved["evidence_sha256"] != evidence_sha256:
                raise ValueError("execution evidence event_id replay conflicts with prior evidence")
        return {
            "event_id": fields["event_id"],
            "evidence_sha256": evidence_sha256,
            "created": inserted.rowcount == 1,
        }

    def get(self, event_id: str) -> dict[str, Any] | None:
        event_id = _required_text(event_id, "event_id")
        with self.engine.connect() as connection:
            row = connection.execute(text("""
                SELECT * FROM geolink_model_skill_execution_evidence WHERE event_id=:event_id
            """), {"event_id": event_id}).mappings().first()
        if row is None:
            return None
        item = dict(row)
        item["selected_skills"] = json.loads(item.pop("selected_skills_json"))
        return item
