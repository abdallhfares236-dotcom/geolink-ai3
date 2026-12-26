"""Shared PostgreSQL snapshot backend for GeoLink project and agent memory.

Apply migrations/postgres_memory_store.sql with a migration role before runtime.
The runtime adapter performs DML only and never creates or alters schema.
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from github_self_evolver import GitHubSelfEvolver
from memory_store import (
    ConcurrentMemoryUpdateError,
    GeoLinkMemoryStore,
    MemoryStoreCorruptionError,
    _utc_now_iso,
)


class PostgreSQLGeoLinkMemoryStore(GeoLinkMemoryStore):
    """GeoLinkMemoryStore-compatible, versioned PostgreSQL snapshot adapter."""

    def __init__(
        self,
        database_url: str,
        *,
        evolver: GitHubSelfEvolver | None = None,
        repo_path: str = "state/platform_memory.json",
        engine: Engine | None = None,
    ) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("PostgreSQL memory database URL is required")
        if not database_url.startswith(
            ("postgresql://", "postgresql+psycopg://", "postgres://")
        ):
            raise ValueError("PostgreSQLGeoLinkMemoryStore requires a PostgreSQL URL")
        super().__init__(
            evolver=evolver or GitHubSelfEvolver(),
            local_path="state/platform_memory.json",
            repo_path=repo_path,
        )
        normalized = database_url
        if normalized.startswith("postgres://"):
            normalized = "postgresql+psycopg://" + normalized[len("postgres://"):]
        elif normalized.startswith("postgresql://"):
            normalized = "postgresql+psycopg://" + normalized[len("postgresql://"):]
        self.engine = engine or create_engine(
            normalized, pool_pre_ping=True, future=True
        )
        self._owns_engine = engine is None

    @staticmethod
    def initialize_schema(engine: Engine) -> None:
        """Explicit migration helper; call only from a privileged migration path."""
        with engine.begin() as connection:
            connection.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_memory_state (
                    state_id SMALLINT PRIMARY KEY CHECK (state_id = 1),
                    version BIGINT NOT NULL CHECK (version >= 0),
                    payload_json TEXT NOT NULL,
                    updated_at VARCHAR(64) NOT NULL
                )
            """))

    def close(self) -> None:
        if self._owns_engine:
            self.engine.dispose()

    def load(self, prefer_remote: bool = False) -> dict[str, Any]:
        if prefer_remote and getattr(self.evolver, "is_configured", False):
            try:
                content, _ = self.evolver.read_file(self.repo_path)
                if content.strip():
                    raw = json.loads(content)
                    if not isinstance(raw, dict):
                        raise MemoryStoreCorruptionError(
                            "Remote memory snapshot must be a JSON object."
                        )
                    state = self._normalize_state(raw)
                    state["_storage_version"] = self._write_snapshot(state, force=True)
                    return state
            except MemoryStoreCorruptionError:
                raise
            except Exception:
                # Remote availability never replaces or resets the PostgreSQL source.
                pass

        with self.engine.connect() as connection:
            row = connection.execute(text("""
                SELECT version, payload_json
                FROM geolink_memory_state WHERE state_id = 1
            """)).mappings().first()
        if row is None:
            state = self._default_state()
            state["_storage_version"] = 0
            return state
        try:
            raw = json.loads(row["payload_json"])
        except (TypeError, json.JSONDecodeError) as exc:
            raise MemoryStoreCorruptionError(
                "PostgreSQL memory snapshot is invalid; refusing to return empty state."
            ) from exc
        if not isinstance(raw, dict):
            raise MemoryStoreCorruptionError(
                "PostgreSQL memory snapshot must be a JSON object."
            )
        state = self._normalize_state(raw)
        state["_storage_version"] = int(row["version"])
        return state

    def _write_snapshot(self, state: dict[str, Any], *, force: bool = False) -> int:
        normalized = self._normalize_state(state)
        expected = normalized.get("_storage_version", 0)
        if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
            raise ValueError("memory snapshot storage version must be a non-negative integer")
        payload = dict(normalized)
        payload.pop("_storage_version", None)
        try:
            serialized = json.dumps(
                payload, ensure_ascii=False, indent=2, allow_nan=False
            ) + "\n"
        except (TypeError, ValueError) as exc:
            raise ValueError("memory snapshot must contain finite JSON data") from exc

        with self.engine.begin() as connection:
            # Create the singleton row idempotently before locking it. This also
            # serializes first-writer races when the table is newly migrated.
            initial = self._default_state()
            connection.execute(text("""
                INSERT INTO geolink_memory_state(state_id, version, payload_json, updated_at)
                VALUES (1, 0, :payload, :updated)
                ON CONFLICT (state_id) DO NOTHING
            """), {
                "payload": json.dumps(initial, ensure_ascii=False, allow_nan=False),
                "updated": initial["updated_at"],
            })
            lock = " FOR UPDATE" if self.engine.dialect.name == "postgresql" else ""
            row = connection.execute(text(
                "SELECT version FROM geolink_memory_state WHERE state_id = 1" + lock
            )).mappings().one()
            current = int(row["version"])
            if not force and current != expected:
                raise ConcurrentMemoryUpdateError(
                    f"Memory changed concurrently (expected version {expected}, "
                    f"found {current}); reload before retrying."
                )
            new_version = current + 1
            connection.execute(text("""
                UPDATE geolink_memory_state
                SET version = :version, payload_json = :payload, updated_at = :updated
                WHERE state_id = 1
            """), {
                "version": new_version,
                "payload": serialized,
                "updated": normalized.get("updated_at", _utc_now_iso()),
            })
        return new_version

    def save(self, state: dict[str, Any], sync_github: bool = False) -> dict[str, Any]:
        normalized = self._normalize_state(state)
        normalized["updated_at"] = _utc_now_iso()
        normalized["_storage_version"] = self._write_snapshot(normalized)
        if isinstance(state, dict):
            state["_storage_version"] = normalized["_storage_version"]
            state["updated_at"] = normalized["updated_at"]

        if not sync_github or not getattr(self.evolver, "is_configured", False):
            return {"ok": True, "synced": False}

        remote_payload = dict(normalized)
        remote_payload.pop("_storage_version", None)
        serialized = json.dumps(
            remote_payload, ensure_ascii=False, indent=2, allow_nan=False
        ) + "\n"
        result = self.evolver.update_or_create_file(
            file_path=self.repo_path,
            new_content=serialized,
            commit_message="chore(memory): sync platform projects, hypotheses and run history",
        )
        return {
            "ok": bool(result.get("ok")),
            "synced": bool(result.get("ok")),
            "commit_sha": result.get("commit_sha", ""),
            "error": result.get("error", ""),
        }
