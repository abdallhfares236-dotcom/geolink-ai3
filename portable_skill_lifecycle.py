"""Governed lifecycle for portable Agent Skills.

Portable instructions are untrusted content, not executable code. This lifecycle
stages exact manifest revisions, requires durable human approval before exposing
instructions to an agent context, and never converts requested tools into grants.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent_skill_spec import parse_agent_skill


class PortableSkillLifecycle:
    """Quarantine, approve, activate, and revoke portable instruction skills."""

    TOOL_NAME = "skill.portable.activate"
    REQUESTED_BY = "geolink:portable-skill-lifecycle"

    def __init__(self, skill_registry: Any, catalog_file: str | Path | None = None):
        if not callable(getattr(skill_registry, "discover_portable_skills", None)):
            raise TypeError("skill_registry must expose portable skill discovery")
        approval = getattr(skill_registry, "approval_service", None)
        if not all(callable(getattr(approval, name, None)) for name in ("request", "decide", "consume")):
            raise TypeError("skill_registry must expose a durable approval service")
        self.skill_registry = skill_registry
        self.approval_service = approval
        self.skills_root = Path(skill_registry.skills_dir).resolve(strict=True)
        self.catalog_file = Path(
            catalog_file or (Path(skill_registry.registry_file).parent / "portable_skills_registry.json")
        )
        self.catalog_file.parent.mkdir(parents=True, exist_ok=True)
        if not self.catalog_file.exists():
            self._save([])

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _load(self) -> list[dict[str, Any]]:
        try:
            payload = json.loads(self.catalog_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("portable skill catalog is unavailable or corrupt") from exc
        if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
            raise RuntimeError("portable skill catalog has an invalid structure")
        return payload

    def _save(self, items: list[dict[str, Any]]) -> None:
        temporary = self.catalog_file.with_suffix(self.catalog_file.suffix + ".tmp")
        temporary.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.catalog_file)

    def _read_current(self, skill_name: str) -> tuple[dict[str, Any], str]:
        name = str(skill_name or "").strip()
        if not name or name != Path(name).name or name in {".", ".."}:
            raise ValueError("invalid portable skill name")
        manifest = parse_agent_skill(
            self.skills_root / name, root_dir=self.skills_root, include_instructions=False
        )
        raw = (Path(manifest.skill_dir) / "SKILL.md").read_bytes()
        return manifest.to_dict(include_instructions=False), hashlib.sha256(raw).hexdigest()

    @staticmethod
    def _approval_binding(entry: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        arguments = {"skill_name": entry["name"], "sha256": entry["sha256"]}
        definition = {
            "name": "skill.portable.activate",
            "version": 1,
            "activation_mode": "instruction_context_only",
            "tool_grants": [],
            "network_access": False,
            "code_execution": False,
        }
        return arguments, definition

    def stage(self, skill_name: str, *, actor_role: str = "researcher") -> dict[str, Any]:
        """Validate and quarantine a portable skill; does not execute or activate it."""
        manifest, digest = self._read_current(skill_name)
        items = self._load()
        existing = next((item for item in items if item.get("name") == manifest["name"]), None)
        if existing and existing.get("sha256") == digest:
            return {"ok": True, "status": existing["status"], "entry": existing, "unchanged": True}

        entry = {
            "name": manifest["name"],
            "description": manifest["description"],
            "license": manifest.get("license"),
            "compatibility": manifest.get("compatibility"),
            "metadata": manifest.get("metadata") or {},
            "requested_tools": manifest.get("allowed_tools") or [],
            "sha256": digest,
            "status": "quarantined",
            "staged_by": actor_role,
            "staged_at": self._now(),
            "approval_request_id": None,
            "instruction_context_enabled": False,
            "tool_permissions": [],
            "network_access": False,
            "code_execution": False,
        }
        items = [item for item in items if item.get("name") != entry["name"]]
        items.append(entry)
        self._save(items)
        governance = getattr(self.skill_registry, "governance", None)
        if callable(getattr(governance, "log_audit", None)):
            governance.log_audit(
                actor_role=actor_role, action="stage_portable_skill",
                status="quarantined", target=entry["name"],
                details={"sha256": digest, "requested_tools_are_informational": True},
            )
        return {"ok": True, "status": "quarantined", "entry": entry, "unchanged": False}

    def list(self, *, status: str | None = None) -> list[dict[str, Any]]:
        items = self._load()
        return [item for item in items if status is None or item.get("status") == status]

    def request_activation(self, skill_name: str, *, actor_role: str = "admin") -> dict[str, Any]:
        items = self._load()
        entry = next((item for item in items if item.get("name") == skill_name), None)
        if not entry or entry.get("status") != "quarantined":
            return {"ok": False, "status": "not_eligible"}
        try:
            _, digest = self._read_current(skill_name)
        except (OSError, UnicodeError, ValueError):
            return {"ok": False, "status": "content_invalid"}
        if digest != entry.get("sha256"):
            return {"ok": False, "status": "content_changed"}
        old_id = entry.get("approval_request_id")
        if isinstance(old_id, str):
            old = self.approval_service.store.get_request(old_id)
            if (
                old
                and old.get("tool_name") == self.TOOL_NAME
                and old.get("actor_role") == actor_role
                and old.get("requested_by") == self.REQUESTED_BY
                and old.get("status") in {"pending", "approved"}
            ):
                return {"ok": True, "status": old["status"], "request_id": old_id}
        arguments, definition = self._approval_binding(entry)
        try:
            request = self.approval_service.request(
                tool_name=self.TOOL_NAME, actor_role=actor_role,
                requested_by=self.REQUESTED_BY, arguments=arguments,
                definition=definition, ttl_seconds=900,
            )
        except (TypeError, ValueError, OSError):
            return {"ok": False, "status": "approval_store_unavailable"}
        entry["approval_request_id"] = request["request_id"]
        self._save(items)
        return {"ok": True, "status": "pending", "request_id": request["request_id"]}

    def decide_activation(self, request_id: str, *, decision: str, reason: str = "") -> dict[str, Any]:
        request = self.approval_service.store.get_request(request_id)
        if not request or request.get("tool_name") != self.TOOL_NAME:
            return {"ok": False, "status": "not_found"}
        return self.approval_service.decide(request_id, decision=decision, reason=reason)

    def activate(self, skill_name: str, *, actor_role: str = "admin") -> dict[str, Any]:
        """Consume approval for this exact digest; activation only permits context loading."""
        items = self._load()
        entry = next((item for item in items if item.get("name") == skill_name), None)
        if not entry or entry.get("status") != "quarantined":
            return {"ok": False, "status": "not_eligible"}
        try:
            manifest, digest = self._read_current(skill_name)
        except (OSError, UnicodeError, ValueError):
            return {"ok": False, "status": "content_invalid"}
        if digest != entry.get("sha256"):
            return {"ok": False, "status": "content_changed"}
        request_id = entry.get("approval_request_id")
        if not isinstance(request_id, str):
            return {"ok": False, "status": "approval_required"}
        arguments, definition = self._approval_binding(entry)
        consumed = self.approval_service.consume(
            request_id, tool_name=self.TOOL_NAME, actor_role=actor_role,
            actor_id=self.REQUESTED_BY, arguments=arguments, definition=definition,
        )
        if not consumed.get("ok"):
            return {"ok": False, "status": "approval_" + str(consumed.get("status", "denied"))}
        entry.update({
            "status": "approved_for_context",
            "instruction_context_enabled": True,
            "tool_permissions": [],
            "network_access": False,
            "code_execution": False,
            "approved_at": self._now(),
            "approved_manifest": manifest,
        })
        self._save(items)
        return {"ok": True, "status": entry["status"], "entry": entry}

    def load_approved_for_context(self, skill_name: str) -> dict[str, Any]:
        """Return instructions as untrusted context only after approval of the exact digest."""
        items = self._load()
        entry = next((item for item in items if item.get("name") == skill_name), None)
        if not entry or entry.get("status") != "approved_for_context":
            raise PermissionError("portable skill is not approved for instruction context")
        manifest, digest = self._read_current(skill_name)
        if digest != entry.get("sha256"):
            raise ValueError("portable skill content changed after approval")
        full = parse_agent_skill(
            self.skills_root / skill_name, root_dir=self.skills_root, include_instructions=True
        ).to_dict(include_instructions=True)
        return {
            "manifest": full,
            "trust_boundary": "untrusted_instructions",
            "tool_permissions": [],
            "network_access": False,
            "code_execution": False,
        }

    def deactivate(self, skill_name: str, *, actor_role: str = "admin") -> dict[str, Any]:
        items = self._load()
        entry = next((item for item in items if item.get("name") == skill_name), None)
        if not entry:
            return {"ok": False, "status": "not_found"}
        entry.update({
            "status": "quarantined",
            "instruction_context_enabled": False,
            "tool_permissions": [],
            "deactivated_at": self._now(),
        })
        self._save(items)
        governance = getattr(self.skill_registry, "governance", None)
        if callable(getattr(governance, "log_audit", None)):
            governance.log_audit(
                actor_role=actor_role, action="deactivate_portable_skill",
                status="quarantined", target=skill_name,
            )
        return {"ok": True, "status": "quarantined"}
