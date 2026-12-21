"""Durable PostgreSQL knowledge base for reviewed model studies and experiments."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from model_intelligence_lab import validate_model_study


class ModelKnowledgeStore:
    """Append-only, provenance-aware model research records; no network or model calls."""

    def __init__(self, engine: Engine) -> None:
        if not isinstance(engine, Engine):
            raise TypeError("engine must be a SQLAlchemy Engine")
        self.engine = engine
        with self.engine.begin() as connection:
            connection.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_model_studies (
                    study_id VARCHAR(64) PRIMARY KEY,
                    model_name VARCHAR(160) NOT NULL,
                    family_id VARCHAR(64) NOT NULL,
                    license_status VARCHAR(32) NOT NULL,
                    study_json TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL
                )
            """))
            connection.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_geolink_model_studies_family
                ON geolink_model_studies(family_id, created_at DESC)
            """))

    def record_study(self, study: dict[str, Any]) -> dict[str, Any]:
        """Validate then idempotently persist a model study proposal."""
        validated = validate_model_study(study)
        canonical = json.dumps(validated, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        study_id = sha256(canonical.encode("utf-8")).hexdigest()
        with self.engine.begin() as connection:
            result = connection.execute(text("""
                INSERT INTO geolink_model_studies
                    (study_id, model_name, family_id, license_status, study_json, created_at)
                VALUES (:study_id, :model_name, :family_id, :license_status, :study_json, :created_at)
                ON CONFLICT (study_id) DO NOTHING
            """), {
                "study_id": study_id,
                "model_name": validated["model_name"],
                "family_id": validated["family_id"],
                "license_status": validated["license_status"],
                "study_json": canonical,
                "created_at": datetime.now(timezone.utc),
            })
        return {"study_id": study_id, "stored": result.rowcount == 1,
                "model_name": validated["model_name"], "family_id": validated["family_id"],
                "claims_verified": False, "requires_human_review": True}

    def list_studies(self, *, family_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        if family_id is not None and (not isinstance(family_id, str) or not family_id.strip()):
            raise ValueError("family_id must be a non-empty string")
        statement = """
            SELECT study_id, model_name, family_id, license_status, study_json, created_at
            FROM geolink_model_studies
        """
        params: dict[str, Any] = {"limit": limit}
        if family_id:
            statement += " WHERE family_id = :family_id"
            params["family_id"] = family_id
        statement += " ORDER BY created_at DESC LIMIT :limit"
        with self.engine.connect() as connection:
            rows = connection.execute(text(statement), params).mappings().all()
        return [{
            "study_id": row["study_id"], "model_name": row["model_name"],
            "family_id": row["family_id"], "license_status": row["license_status"],
            "study": json.loads(row["study_json"]),
            "created_at": row["created_at"].isoformat() if hasattr(row["created_at"], "isoformat") else str(row["created_at"]),
        } for row in rows]
