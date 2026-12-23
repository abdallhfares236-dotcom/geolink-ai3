"""Shared PostgreSQL catalog and lifecycle for governed portable Agent Skills."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from agent_skill_spec import MAX_SKILL_FILE_BYTES, parse_agent_skill, parse_agent_skill_content


_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")


class PostgreSQLPortableSkillCatalog:
    """Cross-process catalog with row locks and digest-conditional transitions."""

    def __init__(self, database_url: str, *, engine: Engine | None = None):
        if not isinstance(database_url, str) or not database_url.strip():
            raise ValueError("a PostgreSQL database URL is required")
        if not database_url.startswith(("postgresql://", "postgresql+psycopg://", "postgres://")):
            raise ValueError("PostgreSQLPortableSkillCatalog requires a PostgreSQL URL")
        normalized = database_url.replace("postgres://", "postgresql+psycopg://", 1).replace(
            "postgresql://", "postgresql+psycopg://", 1
        )
        self.engine = engine or create_engine(normalized, pool_pre_ping=True, future=True)
        self._owns_engine = engine is None

    @staticmethod
    def initialize_schema(engine: Engine) -> None:
        """Create the catalog schema for isolated tests; production uses the SQL migration."""
        with engine.begin() as connection:
            connection.execute(text("""
                CREATE TABLE IF NOT EXISTS geolink_portable_skills (
                    skill_name VARCHAR(64) PRIMARY KEY,
                    content_sha256 CHAR(64) NOT NULL CHECK (content_sha256 ~ '^[a-f0-9]{64}$'),
                    manifest_json TEXT NOT NULL,
                    skill_content TEXT CHECK (
                        skill_content IS NULL OR octet_length(skill_content) <= 131072
                    ),
                    status VARCHAR(32) NOT NULL CHECK (
                        status IN ('quarantined','approved_for_context')
                    ),
                    approval_request_id VARCHAR(200),
                    approval_actor_role VARCHAR(80),
                    instruction_context_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                    tool_permissions_json TEXT NOT NULL DEFAULT '[]'
                        CHECK (tool_permissions_json = '[]'),
                    network_access BOOLEAN NOT NULL DEFAULT FALSE CHECK (network_access = FALSE),
                    code_execution BOOLEAN NOT NULL DEFAULT FALSE CHECK (code_execution = FALSE),
                    version BIGINT NOT NULL DEFAULT 1 CHECK (version > 0),
                    staged_by VARCHAR(80) NOT NULL,
                    staged_at TIMESTAMPTZ NOT NULL,
                    approved_at TIMESTAMPTZ,
                    updated_at TIMESTAMPTZ NOT NULL,
                    CHECK (
                        (status = 'approved_for_context' AND instruction_context_enabled = TRUE)
                        OR (status = 'quarantined' AND instruction_context_enabled = FALSE)
                    )
                )
            """))
            connection.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_geolink_portable_skills_status_updated
                ON geolink_portable_skills(status, updated_at DESC)
            """))

    _PUBLIC_COLUMNS = (
        "skill_name,content_sha256,manifest_json,status,approval_request_id,"
        "approval_actor_role,instruction_context_enabled,tool_permissions_json,"
        "network_access,code_execution,version,staged_by,staged_at,approved_at,updated_at"
    )

    @staticmethod
    def _validate_name(name: str) -> str:
        if not isinstance(name, str) or not _NAME.fullmatch(name) or "--" in name:
            raise ValueError("skill_name must be a valid lowercase portable skill identifier")
        return name

    @staticmethod
    def _validate_digest(digest: str) -> str:
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise ValueError("content_sha256 must be a lowercase SHA-256 digest")
        return digest

    @staticmethod
    def _record(row: Any, *, include_skill_content: bool = False) -> dict[str, Any]:
        item = dict(row)
        item["manifest"] = json.loads(item.pop("manifest_json"))
        item["tool_permissions"] = json.loads(item.pop("tool_permissions_json"))
        if not include_skill_content:
            item.pop("skill_content", None)
        return item

    def stage(self, *, skill_name: str, content_sha256: str, manifest: dict[str, Any],
              skill_content: str, actor_role: str) -> dict[str, Any]:
        name = self._validate_name(skill_name)
        digest = self._validate_digest(content_sha256)
        if (
            not isinstance(manifest, dict) or manifest.get("name") != name
            or "skill_dir" in manifest or "instructions" in manifest
        ):
            raise ValueError("manifest must match skill_name and contain portable metadata only")
        if (
            not isinstance(skill_content, str)
            or chr(0) in skill_content
            or len(skill_content.encode("utf-8")) > MAX_SKILL_FILE_BYTES
            or hashlib.sha256(skill_content.encode("utf-8")).hexdigest() != digest
        ):
            raise ValueError("skill_content must be bounded UTF-8 content matching content_sha256")
        parsed = parse_agent_skill_content(
            skill_content, expected_name=name, include_instructions=False,
        ).to_dict(include_instructions=False)
        parsed.pop("skill_dir", None)
        if parsed != manifest:
            raise ValueError("manifest metadata must be derived from the staged skill content")
        if not isinstance(actor_role, str) or not actor_role.strip() or len(actor_role) > 80:
            raise ValueError("actor_role must contain 1-80 characters")
        now = datetime.now(timezone.utc)
        manifest_json = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        with self.engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO geolink_portable_skills
                    (skill_name,content_sha256,manifest_json,skill_content,status,staged_by,staged_at,updated_at)
                VALUES (:name,:digest,:manifest,:content,'quarantined',:actor,:now,:now)
                ON CONFLICT (skill_name) DO NOTHING
            """), {"name": name, "digest": digest, "manifest": manifest_json,
                   "content": skill_content, "actor": actor_role, "now": now})
            row = connection.execute(text("""
                SELECT * FROM geolink_portable_skills
                WHERE skill_name=:name FOR UPDATE
            """), {"name": name}).mappings().one()
            if row["content_sha256"] == digest:
                if row["skill_content"] is None:
                    connection.execute(text("""
                        UPDATE geolink_portable_skills
                        SET skill_content=:content, manifest_json=:manifest, updated_at=:now
                        WHERE skill_name=:name AND content_sha256=:digest
                          AND skill_content IS NULL
                    """), {"name": name, "digest": digest, "manifest": manifest_json,
                           "content": skill_content, "now": now})
                    row = connection.execute(text("""
                        SELECT * FROM geolink_portable_skills WHERE skill_name=:name
                    """), {"name": name}).mappings().one()
                elif row["skill_content"] != skill_content:
                    raise ValueError("stored skill content conflicts with the approved digest")
                return self._record(row)
            connection.execute(text("""
                UPDATE geolink_portable_skills
                SET content_sha256=:digest, manifest_json=:manifest, skill_content=:content,
                    status='quarantined', approval_request_id=NULL,
                    approval_actor_role=NULL, instruction_context_enabled=FALSE,
                    tool_permissions_json='[]', network_access=FALSE, code_execution=FALSE,
                    version=version+1, staged_by=:actor, staged_at=:now,
                    approved_at=NULL, updated_at=:now
                WHERE skill_name=:name
            """), {"name": name, "digest": digest, "manifest": manifest_json,
                   "content": skill_content, "actor": actor_role, "now": now})
            updated = connection.execute(text("""
                SELECT * FROM geolink_portable_skills WHERE skill_name=:name
            """), {"name": name}).mappings().one()
        return self._record(updated)

    def get(
        self, skill_name: str, *, include_skill_content: bool = False
    ) -> dict[str, Any] | None:
        name = self._validate_name(skill_name)
        columns = "*" if include_skill_content else self._PUBLIC_COLUMNS
        with self.engine.connect() as connection:
            row = connection.execute(text(
                f"SELECT {columns} FROM geolink_portable_skills WHERE skill_name=:name"
            ), {"name": name}).mappings().first()
        return self._record(row, include_skill_content=include_skill_content) if row is not None else None

    def list(self, *, status: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 5000:
            raise ValueError("limit must be an integer between 1 and 5000")
        if status not in {None, "quarantined", "approved_for_context"}:
            raise ValueError("unsupported portable skill status")
        if status is None:
            query = f"""
                SELECT {self._PUBLIC_COLUMNS} FROM geolink_portable_skills
                ORDER BY updated_at DESC, skill_name ASC LIMIT :limit
            """
            parameters = {"limit": limit}
        else:
            query = f"""
                SELECT {self._PUBLIC_COLUMNS} FROM geolink_portable_skills
                WHERE status=:status
                ORDER BY updated_at DESC, skill_name ASC LIMIT :limit
            """
            parameters = {"status": status, "limit": limit}
        with self.engine.connect() as connection:
            rows = connection.execute(text(query), parameters).mappings().all()
        return [self._record(row) for row in rows]

    def attach_approval(self, *, skill_name: str, content_sha256: str,
                        request_id: str, actor_role: str,
                        expected_request_id: str | None = None) -> bool:
        name = self._validate_name(skill_name)
        digest = self._validate_digest(content_sha256)
        with self.engine.begin() as connection:
            result = connection.execute(text("""
                UPDATE geolink_portable_skills
                SET approval_request_id=:request, approval_actor_role=:actor, updated_at=:now
                WHERE skill_name=:name AND content_sha256=:digest
                  AND status='quarantined'
                  AND approval_request_id IS NOT DISTINCT FROM :expected
            """), {"name": name, "digest": digest, "request": request_id,
                   "actor": actor_role, "expected": expected_request_id,
                   "now": datetime.now(timezone.utc)})
            return result.rowcount == 1

    def activate(self, *, skill_name: str, content_sha256: str,
                 request_id: str, actor_role: str) -> dict[str, Any] | None:
        name = self._validate_name(skill_name)
        digest = self._validate_digest(content_sha256)
        now = datetime.now(timezone.utc)
        with self.engine.begin() as connection:
            result = connection.execute(text("""
                UPDATE geolink_portable_skills
                SET status='approved_for_context', instruction_context_enabled=TRUE,
                    tool_permissions_json='[]', network_access=FALSE, code_execution=FALSE,
                    approved_at=:now, updated_at=:now, version=version+1
                WHERE skill_name=:name AND content_sha256=:digest
                  AND status='quarantined' AND approval_request_id=:request
                  AND approval_actor_role=:actor
            """), {"name": name, "digest": digest, "request": request_id,
                   "actor": actor_role, "now": now})
            if result.rowcount != 1:
                return None
            row = connection.execute(text("""
                SELECT * FROM geolink_portable_skills WHERE skill_name=:name
            """), {"name": name}).mappings().one()
        return self._record(row)

    def deactivate(self, skill_name: str) -> bool:
        name = self._validate_name(skill_name)
        with self.engine.begin() as connection:
            result = connection.execute(text("""
                UPDATE geolink_portable_skills
                SET status='quarantined', instruction_context_enabled=FALSE,
                    approval_request_id=NULL, approval_actor_role=NULL,
                    approved_at=NULL, tool_permissions_json='[]',
                    network_access=FALSE, code_execution=FALSE,
                    version=version+1, updated_at=:now
                WHERE skill_name=:name
            """), {"name": name, "now": datetime.now(timezone.utc)})
            return result.rowcount == 1

    def close(self) -> None:
        if self._owns_engine:
            self.engine.dispose()


class PostgreSQLPortableSkillLifecycle:
    """Portable skill lifecycle backed by a shared PostgreSQL catalog."""

    TOOL_NAME = "skill.portable.activate"
    REQUESTED_BY = "geolink:portable-skill-lifecycle"

    def __init__(self, skill_registry: Any, catalog: PostgreSQLPortableSkillCatalog):
        if not callable(getattr(skill_registry, "discover_portable_skills", None)):
            raise TypeError("skill_registry must expose portable skill discovery")
        approval = getattr(skill_registry, "approval_service", None)
        if not all(callable(getattr(approval, name, None)) for name in ("request", "decide", "consume")):
            raise TypeError("skill_registry must expose a durable approval service")
        self.skill_registry = skill_registry
        self.approval_service = approval
        self.catalog = catalog
        self.skills_root = Path(skill_registry.skills_dir).resolve(strict=True)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _read_current(self, skill_name: str, *, include_instructions: bool = False):
        name = str(skill_name or "").strip()
        if not name or name != Path(name).name or name in {".", ".."}:
            raise ValueError("invalid portable skill name")
        manifest = parse_agent_skill(
            self.skills_root / name, root_dir=self.skills_root,
            include_instructions=include_instructions,
        )
        raw = (Path(manifest.skill_dir) / "SKILL.md").read_bytes()
        return manifest.to_dict(include_instructions=include_instructions), hashlib.sha256(raw).hexdigest()

    @staticmethod
    def _verified_catalog_manifest(
        entry: dict[str, Any], skill_name: str, *, include_instructions: bool
    ) -> tuple[dict[str, Any], str]:
        content = entry.get("skill_content")
        if not isinstance(content, str):
            raise ValueError("portable skill content is not persisted; re-stage it from its source")
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if digest != entry.get("content_sha256"):
            raise ValueError("stored portable skill content digest mismatch")
        parsed = parse_agent_skill_content(
            content, expected_name=skill_name, include_instructions=include_instructions,
        )
        manifest = parsed.to_dict(include_instructions=include_instructions)
        manifest.pop("skill_dir", None)
        metadata_only = parsed.to_dict(include_instructions=False)
        metadata_only.pop("skill_dir", None)
        if metadata_only != entry.get("manifest"):
            raise ValueError("stored portable skill manifest does not match its content")
        return manifest, digest

    @staticmethod
    def _binding(entry: dict[str, Any]):
        arguments = {"skill_name": entry["skill_name"], "sha256": entry["content_sha256"]}
        definition = {
            "name": "skill.portable.activate", "version": 1,
            "activation_mode": "instruction_context_only", "tool_grants": [],
            "network_access": False, "code_execution": False,
        }
        return arguments, definition

    def stage(self, skill_name: str, *, actor_role: str = "researcher") -> dict[str, Any]:
        manifest, digest = self._read_current(skill_name)
        manifest.pop("skill_dir", None)  # host-local paths must never enter the shared catalog
        skill_content = (self.skills_root / manifest["name"] / "SKILL.md").read_bytes().decode("utf-8")
        entry = self.catalog.stage(
            skill_name=manifest["name"], content_sha256=digest,
            manifest=manifest, skill_content=skill_content, actor_role=actor_role,
        )
        governance = getattr(self.skill_registry, "governance", None)
        if callable(getattr(governance, "log_audit", None)):
            governance.log_audit(
                actor_role=actor_role, action="stage_portable_skill",
                status="quarantined", target=manifest["name"],
                details={"sha256": digest, "catalog": "postgresql"},
            )
        return {"ok": True, "status": entry["status"], "entry": entry}

    def list(self, *, status: str | None = None, limit: int = 500):
        return self.catalog.list(status=status, limit=limit)

    def request_activation(self, skill_name: str, *, actor_role: str = "admin") -> dict[str, Any]:
        entry = self.catalog.get(skill_name, include_skill_content=True)
        if not entry or entry["status"] != "quarantined":
            return {"ok": False, "status": "not_eligible"}
        try:
            _, digest = self._verified_catalog_manifest(
                entry, skill_name, include_instructions=False,
            )
        except (OSError, UnicodeError, ValueError):
            return {"ok": False, "status": "content_invalid"}
        old_id = entry.get("approval_request_id")
        if isinstance(old_id, str):
            old = self.approval_service.store.get_request(old_id)
            if (
                old and old.get("tool_name") == self.TOOL_NAME
                and old.get("actor_role") == actor_role
                and old.get("requested_by") == self.REQUESTED_BY
                and old.get("status") in {"pending", "approved"}
            ):
                return {"ok": True, "status": old["status"], "request_id": old_id}
        arguments, definition = self._binding(entry)
        try:
            request = self.approval_service.request(
                tool_name=self.TOOL_NAME, actor_role=actor_role,
                requested_by=self.REQUESTED_BY, arguments=arguments,
                definition=definition, ttl_seconds=900,
            )
        except (TypeError, ValueError, OSError):
            return {"ok": False, "status": "approval_store_unavailable"}
        attached = self.catalog.attach_approval(
            skill_name=skill_name, content_sha256=digest,
            request_id=request["request_id"], actor_role=actor_role,
            expected_request_id=old_id if isinstance(old_id, str) else None,
        )
        if not attached:
            return {"ok": False, "status": "catalog_changed"}
        return {"ok": True, "status": "pending", "request_id": request["request_id"]}

    def decide_activation(self, request_id: str, *, decision: str, reason: str = ""):
        request = self.approval_service.store.get_request(request_id)
        if not request or request.get("tool_name") != self.TOOL_NAME:
            return {"ok": False, "status": "not_found"}
        return self.approval_service.decide(request_id, decision=decision, reason=reason)

    def activate(self, skill_name: str, *, actor_role: str = "admin") -> dict[str, Any]:
        entry = self.catalog.get(skill_name, include_skill_content=True)
        if not entry or entry["status"] != "quarantined":
            return {"ok": False, "status": "not_eligible"}
        try:
            _, digest = self._verified_catalog_manifest(
                entry, skill_name, include_instructions=False,
            )
        except (OSError, UnicodeError, ValueError):
            return {"ok": False, "status": "content_invalid"}
        request_id = entry.get("approval_request_id")
        if not isinstance(request_id, str) or entry.get("approval_actor_role") != actor_role:
            return {"ok": False, "status": "approval_required"}
        arguments, definition = self._binding(entry)
        atomic_activate = getattr(
            self.approval_service.store, "consume_and_activate_portable_skill", None
        )
        if callable(atomic_activate):
            result = atomic_activate(
                request_id, tool_name=self.TOOL_NAME, actor_role=actor_role,
                actor_id=self.REQUESTED_BY, arguments=arguments, definition=definition,
                skill_name=skill_name, content_sha256=digest,
            )
            if not result.get("ok"):
                return {"ok": False, "status": "approval_" + str(result.get("status", "denied"))}
            return {"ok": True, "status": result["status"], "entry": result["entry"]}

        consumed = self.approval_service.consume(
            request_id, tool_name=self.TOOL_NAME, actor_role=actor_role,
            actor_id=self.REQUESTED_BY, arguments=arguments, definition=definition,
        )
        if not consumed.get("ok"):
            return {"ok": False, "status": "approval_" + str(consumed.get("status", "denied"))}
        activated = self.catalog.activate(
            skill_name=skill_name, content_sha256=digest,
            request_id=request_id, actor_role=actor_role,
        )
        if activated is None:
            return {"ok": False, "status": "catalog_changed_after_approval"}
        return {"ok": True, "status": activated["status"], "entry": activated}

    def load_approved_for_context(self, skill_name: str) -> dict[str, Any]:
        entry = self.catalog.get(skill_name, include_skill_content=True)
        if not entry or entry["status"] != "approved_for_context":
            raise PermissionError("portable skill is not approved for instruction context")
        manifest, _ = self._verified_catalog_manifest(
            entry, skill_name, include_instructions=True,
        )
        return {
            "manifest": manifest,
            "trust_boundary": "untrusted_instructions",
            "tool_permissions": [],
            "network_access": False,
            "code_execution": False,
            "catalog_version": entry["version"],
        }

    def deactivate(self, skill_name: str, *, actor_role: str = "admin") -> dict[str, Any]:
        if not self.catalog.deactivate(skill_name):
            return {"ok": False, "status": "not_found"}
        governance = getattr(self.skill_registry, "governance", None)
        if callable(getattr(governance, "log_audit", None)):
            governance.log_audit(
                actor_role=actor_role, action="deactivate_portable_skill",
                status="quarantined", target=skill_name,
            )
        return {"ok": True, "status": "quarantined"}
