"""Append-only PostgreSQL persistence for paired skill effectiveness evaluations."""
from __future__ import annotations
import hashlib
import json
from datetime import datetime, timezone
from typing import Any
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url


def _canonical(value: dict[str, Any]) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


class PostgreSQLSkillEffectivenessStore:
    """Durably store advisory benchmark evaluations; never activates a skill."""

    def __init__(self, database_url: str, *, engine: Engine | None = None) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a PostgreSQL database URL is required")
        if make_url(database_url).get_backend_name() != "postgresql":
            raise ValueError("PostgreSQLSkillEffectivenessStore requires PostgreSQL")
        self.engine = engine or create_engine(database_url, pool_pre_ping=True, future=True)
        if self.engine.dialect.name != "postgresql":
            raise ValueError("PostgreSQLSkillEffectivenessStore requires a PostgreSQL engine")
        self._initialize()

    def _initialize(self) -> None:
        with self.engine.begin() as connection:
            connection.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_skill_effectiveness_evaluations (
                    evaluation_id VARCHAR(200) PRIMARY KEY,
                    benchmark_id VARCHAR(200) NOT NULL,
                    baseline_revision VARCHAR(80) NOT NULL,
                    candidate_revision VARCHAR(80) NOT NULL,
                    status VARCHAR(40) NOT NULL CHECK (
                        status IN ('candidate_improved','no_measured_improvement','insufficient_evidence')
                    ),
                    evaluation_json TEXT NOT NULL,
                    evaluation_sha256 CHAR(64) NOT NULL CHECK (evaluation_sha256 ~ '^[a-f0-9]{64}$'),
                    recorded_at TIMESTAMPTZ NOT NULL
                )
            """))
            connection.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_geolink_skill_effectiveness_benchmark
                ON geolink_skill_effectiveness_evaluations(benchmark_id, recorded_at, evaluation_id)
            """))
            connection.execute(text("""
                CREATE OR REPLACE FUNCTION geolink_reject_skill_effectiveness_mutation()
                RETURNS trigger LANGUAGE plpgsql AS $geolink$
                BEGIN
                    RAISE EXCEPTION 'GeoLink skill effectiveness evaluations are append-only';
                END;
                $geolink$
            """))
            connection.execute(text("""
                DROP TRIGGER IF EXISTS trg_geolink_skill_effectiveness_immutable
                ON geolink_skill_effectiveness_evaluations
            """))
            connection.execute(text("""
                CREATE TRIGGER trg_geolink_skill_effectiveness_immutable
                BEFORE UPDATE OR DELETE ON geolink_skill_effectiveness_evaluations
                FOR EACH ROW EXECUTE FUNCTION geolink_reject_skill_effectiveness_mutation()
            """))
            connection.execute(text("""
                DROP TRIGGER IF EXISTS trg_geolink_skill_effectiveness_no_truncate
                ON geolink_skill_effectiveness_evaluations
            """))
            connection.execute(text("""
                CREATE TRIGGER trg_geolink_skill_effectiveness_no_truncate
                BEFORE TRUNCATE ON geolink_skill_effectiveness_evaluations
                FOR EACH STATEMENT EXECUTE FUNCTION geolink_reject_skill_effectiveness_mutation()
            """))

    def record(self, *, evaluation_id: str, evaluation: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(evaluation_id, str) or not evaluation_id.strip() or len(evaluation_id) > 200:
            raise ValueError("evaluation_id must be a non-empty bounded string")
        if not isinstance(evaluation, dict):
            raise TypeError("evaluation must be an object")
        if evaluation.get("status") not in {
            "candidate_improved", "no_measured_improvement", "insufficient_evidence"
        }:
            raise ValueError("unsupported skill effectiveness status")
        if (evaluation.get("automatic_promotion") is not False
                or evaluation.get("skill_modified") is not False
                or evaluation.get("worker_permissions_changed") is not False
                or evaluation.get("human_review_required") is not True
                or evaluation.get("benchmark_execution_performed") is not False):
            raise ValueError("only non-activating, human-reviewed evaluation results may be stored")
        benchmark_id = evaluation.get("benchmark_id")
        baseline_revision = evaluation.get("baseline_revision")
        candidate_revision = evaluation.get("candidate_revision")
        for value, field, limit in (
            (benchmark_id, "benchmark_id", 200),
            (baseline_revision, "baseline_revision", 80),
            (candidate_revision, "candidate_revision", 80),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError(f"{field} must be a non-empty bounded string")
        payload = _canonical(evaluation)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        recorded_at = datetime.now(timezone.utc)
        params = {
            "evaluation_id": evaluation_id.strip(),
            "benchmark_id": benchmark_id,
            "baseline_revision": baseline_revision,
            "candidate_revision": candidate_revision,
            "status": evaluation["status"],
            "evaluation_json": payload,
            "evaluation_sha256": digest,
            "recorded_at": recorded_at,
        }
        with self.engine.begin() as connection:
            inserted = connection.execute(text("""
                INSERT INTO geolink_skill_effectiveness_evaluations (
                    evaluation_id, benchmark_id, baseline_revision, candidate_revision,
                    status, evaluation_json, evaluation_sha256, recorded_at
                ) VALUES (
                    :evaluation_id, :benchmark_id, :baseline_revision, :candidate_revision,
                    :status, :evaluation_json, :evaluation_sha256, :recorded_at
                ) ON CONFLICT (evaluation_id) DO NOTHING
            """), params)
            saved = connection.execute(text("""
                SELECT evaluation_sha256 FROM geolink_skill_effectiveness_evaluations
                WHERE evaluation_id=:evaluation_id
            """), {"evaluation_id": params["evaluation_id"]}).mappings().one()
            if saved["evaluation_sha256"] != digest:
                raise ValueError("evaluation_id replay conflicts with prior evidence")
        return {"evaluation_id": params["evaluation_id"], "evaluation_sha256": digest,
                "created": inserted.rowcount == 1}

    def get(self, evaluation_id: str) -> dict[str, Any] | None:
        if not isinstance(evaluation_id, str) or not evaluation_id.strip():
            raise ValueError("evaluation_id is required")
        with self.engine.connect() as connection:
            row = connection.execute(text("""
                SELECT evaluation_id, benchmark_id, baseline_revision, candidate_revision,
                       status, evaluation_json, evaluation_sha256, recorded_at
                FROM geolink_skill_effectiveness_evaluations
                WHERE evaluation_id=:evaluation_id
            """), {"evaluation_id": evaluation_id.strip()}).mappings().first()
        if row is None:
            return None
        result = dict(row)
        result["evaluation"] = json.loads(result.pop("evaluation_json"))
        return result

    def close(self) -> None:
        self.engine.dispose()


    def list_recent(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """Return bounded persisted evaluation summaries for the human review inbox."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        with self.engine.connect() as connection:
            rows = connection.execute(text("""
                SELECT evaluation_id, benchmark_id, baseline_revision, candidate_revision,
                       status, evaluation_json, evaluation_sha256, recorded_at
                FROM geolink_skill_effectiveness_evaluations
                ORDER BY recorded_at DESC, evaluation_id DESC
                LIMIT :limit
            """), {"limit": limit}).mappings().all()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["evaluation"] = json.loads(item.pop("evaluation_json"))
            results.append(item)
        return results
