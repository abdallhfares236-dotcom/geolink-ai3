"""Versioned PostgreSQL schema migrations serialized by transaction advisory locks."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any, Iterable

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine


class MigrationError(RuntimeError):
    """Schema history is inconsistent or a migration could not be applied."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    statements: tuple[str, ...]


class PostgreSQLMigrationRunner:
    """Apply trusted, ordered SQL migrations exactly once per database namespace."""

    def __init__(self, database_url: str, *, namespace: str = "geolink",
                 engine: Engine | None = None) -> None:
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a PostgreSQL database URL is required")
        if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
            raise ValueError("PostgreSQLMigrationRunner requires a PostgreSQL URL")
        if not isinstance(namespace, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", namespace):
            raise ValueError("namespace must be a lowercase identifier")
        normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1).replace(
            "postgresql://", "postgresql+psycopg://", 1
        )
        self.namespace = namespace
        self._owns_engine = engine is None
        self.engine = (
            engine if engine is not None
            else create_engine(normalized, pool_pre_ping=True, future=True)
        )
        digest = hashlib.sha256(("geolink-schema:" + namespace).encode()).digest()[:8]
        self._lock_key = int.from_bytes(digest, byteorder="big", signed=True)

    @staticmethod
    def _validate(migrations: Iterable[Migration]) -> tuple[Migration, ...]:
        items = tuple(migrations)
        if any(not isinstance(item, Migration) for item in items):
            raise TypeError("migrations must contain Migration objects")
        if not items:
            return ()
        versions = [item.version for item in items]
        if any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in versions):
            raise ValueError("migration versions must be positive integers")
        if versions != sorted(versions) or versions != list(range(1, len(items) + 1)):
            raise ValueError("migration versions must be ordered and contiguous from 1")
        for item in items:
            if not isinstance(item.name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,79}", item.name):
                raise ValueError("migration names must be lowercase identifiers")
            if not isinstance(item.statements, tuple) or not item.statements:
                raise ValueError("each migration must contain a non-empty tuple of SQL statements")
            if any(not isinstance(sql, str) or not sql.strip() or len(sql.encode("utf-8")) > 256 * 1024
                   for sql in item.statements):
                raise ValueError("migration SQL statements must be non-empty and at most 256 KiB")
        return items

    @staticmethod
    def _checksum(migration: Migration) -> str:
        canonical = json.dumps(
            {"version": migration.version, "name": migration.name, "statements": migration.statements},
            ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def apply(self, migrations: Iterable[Migration]) -> dict[str, Any]:
        items = self._validate(migrations)
        applied: list[int] = []
        with self.engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": self._lock_key})
            conn.execute(text(f"""
                CREATE TABLE IF NOT EXISTS {self.namespace}_schema_migrations (
                    version INTEGER PRIMARY KEY CHECK(version > 0),
                    name VARCHAR(80) NOT NULL,
                    checksum CHAR(64) NOT NULL,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                )
            """))
            rows = conn.execute(text(
                f"SELECT version,name,checksum FROM {self.namespace}_schema_migrations ORDER BY version"
            )).mappings().all()
            recorded = {int(row["version"]): row for row in rows}
            known = {item.version: item for item in items}
            if set(recorded) - set(known):
                raise MigrationError("database contains migration versions unknown to this release")
            for version, row in recorded.items():
                migration = known[version]
                if row["name"] != migration.name or row["checksum"].strip() != self._checksum(migration):
                    raise MigrationError(f"migration history drift detected at version {version}")
            if recorded and sorted(recorded) != list(range(1, max(recorded) + 1)):
                raise MigrationError("database migration history contains a version gap")
            current = max(recorded, default=0)
            for migration in items:
                if migration.version <= current:
                    continue
                if migration.version != current + 1:
                    raise MigrationError("cannot apply a migration while an earlier version is missing")
                for statement in migration.statements:
                    conn.execute(text(statement))
                conn.execute(text(f"""
                    INSERT INTO {self.namespace}_schema_migrations(version,name,checksum)
                    VALUES (:version,:name,:checksum)
                """), {"version": migration.version, "name": migration.name,
                       "checksum": self._checksum(migration)})
                applied.append(migration.version)
                current = migration.version
        return {"namespace": self.namespace, "applied_versions": applied, "current_version": current}

    def status(self) -> dict[str, Any]:
        with self.engine.connect() as conn:
            exists = conn.execute(text("SELECT to_regclass(:table_name)"),
                                  {"table_name": f"{self.namespace}_schema_migrations"}).scalar_one()
            if exists is None:
                return {"namespace": self.namespace, "current_version": 0, "migrations": []}
            rows = conn.execute(text(
                f"SELECT version,name,checksum,applied_at FROM {self.namespace}_schema_migrations ORDER BY version"
            )).mappings().all()
        return {"namespace": self.namespace, "current_version": max((int(r["version"]) for r in rows), default=0),
                "migrations": [dict(row) for row in rows]}

    def close(self) -> None:
        if self._owns_engine:
            self.engine.dispose()
