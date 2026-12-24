"""Load approved portable skill instructions into role-scoped worker context.

Portable skill bodies are reference data only. This module never executes skill
code, grants tools, or interprets the manifest's allowed-tools field.
"""
from __future__ import annotations

import re
from typing import Any


class ApprovedPortableSkillContext:
    """Resolve digest-verified, approved instruction context for one worker task."""

    def __init__(
        self,
        lifecycle: Any,
        *,
        max_skills: int = 8,
        max_total_characters: int = 16000,
    ) -> None:
        if not callable(getattr(lifecycle, "list", None)) or not callable(
            getattr(lifecycle, "load_approved_for_context", None)
        ):
            raise TypeError("lifecycle must expose list and load_approved_for_context")
        if isinstance(max_skills, bool) or not isinstance(max_skills, int) or not 1 <= max_skills <= 32:
            raise ValueError("max_skills must be between 1 and 32")
        if (
            isinstance(max_total_characters, bool)
            or not isinstance(max_total_characters, int)
            or not 256 <= max_total_characters <= 64000
        ):
            raise ValueError("max_total_characters must be between 256 and 64000")
        self.lifecycle = lifecycle
        self.max_skills = max_skills
        self.max_total_characters = max_total_characters

    @staticmethod
    def _roles(manifest: dict[str, Any]) -> frozenset[str]:
        metadata = manifest.get("metadata")
        if not isinstance(metadata, dict):
            return frozenset({"general"})
        raw = metadata.get("geolink.roles", "general")
        if not isinstance(raw, str):
            return frozenset({"general"})
        roles = frozenset(item.strip().lower() for item in raw.split(",") if item.strip())
        return roles or frozenset({"general"})

    @staticmethod
    def _tokens(value: Any) -> frozenset[str]:
        if not isinstance(value, str):
            return frozenset()
        return frozenset(re.findall(r"[a-z0-9]{2,64}", value.lower()))

    @classmethod
    def _relevance_score(cls, request: Any, name: str, manifest: dict[str, Any]) -> int | None:
        """Rank only already-approved, role-matched skills; never grants authority."""
        if request is None:
            return None
        task_tokens = cls._tokens(getattr(request, "task_type", ""))
        objective_tokens = cls._tokens(getattr(request, "objective", ""))
        capabilities = getattr(request, "requested_capabilities", ())
        if not isinstance(capabilities, (tuple, list)):
            capabilities = ()
        capability_tokens = cls._tokens(" ".join(
            item for item in capabilities if isinstance(item, str)
        ))
        description = manifest.get("description", "")
        metadata = manifest.get("metadata")
        keywords = metadata.get("geolink.keywords", "") if isinstance(metadata, dict) else ""
        skill_tokens = (
            cls._tokens(name)
            | cls._tokens(description)
            | cls._tokens(keywords)
        )
        # Task type is the strongest signal; declared capabilities outrank free-form
        # objective wording. Objective text can rank context, never authorize tools.
        return (
            4 * len(task_tokens & skill_tokens)
            + 3 * len(capability_tokens & skill_tokens)
            + len(objective_tokens & skill_tokens)
        )

    def resolve_for_execution(self, request: Any, context: Any) -> dict[str, Any]:
        definition = getattr(context, "definition", None)
        role = getattr(definition, "role", "general")
        if not isinstance(role, str) or not role.strip():
            role = "general"
        role = role.strip().lower()

        entries = self.lifecycle.list(status="approved_for_context", limit=500)
        if not isinstance(entries, list):
            raise ValueError("portable skill catalog returned an invalid list")

        ranked: list[tuple[int, str, dict[str, Any]]] = []
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("status") != "approved_for_context":
                continue
            metadata = entry.get("manifest")
            if not isinstance(metadata, dict):
                raise ValueError("approved portable skill has an invalid manifest")
            roles = self._roles(metadata)
            if role not in roles and "general" not in roles:
                continue
            name = entry.get("skill_name")
            if not isinstance(name, str) or not name:
                raise ValueError("approved portable skill has an invalid name")
            score = self._relevance_score(request, name, metadata)
            if score is not None and score <= 0:
                continue
            ranked.append((score if score is not None else 0, name, entry))

        # Deterministic tie-breaking avoids catalog recency silently deciding which
        # instruction set enters a model prompt. Legacy callers without a request
        # retain the previous role-only behavior.
        if request is not None:
            ranked.sort(key=lambda item: (-item[0], item[1]))
        selected = [(name, entry) for _, name, entry in ranked[:self.max_skills]]

        sections: list[str] = []
        selected_skills: list[dict[str, Any]] = []
        total = 0
        for name, entry in selected:
            loaded = self.lifecycle.load_approved_for_context(name)
            if not isinstance(loaded, dict):
                raise ValueError("portable skill loader returned an invalid record")
            if (
                loaded.get("trust_boundary") != "untrusted_instructions"
                or loaded.get("tool_permissions") != []
                or loaded.get("network_access") is not False
                or loaded.get("code_execution") is not False
                or loaded.get("catalog_version") != entry.get("version")
            ):
                raise PermissionError("portable skill context trust boundary changed")
            manifest = loaded.get("manifest")
            if not isinstance(manifest, dict) or manifest.get("name") != name:
                raise ValueError("portable skill manifest does not match catalog identity")
            instructions = manifest.get("instructions")
            if not isinstance(instructions, str) or not instructions.strip():
                raise ValueError("approved portable skill has no instruction body")
            description = manifest.get("description", "")
            if not isinstance(description, str):
                description = ""
            section = f"Skill: {name}\nDescription: {description[:1024]}\n{instructions.strip()}"
            total += len(section)
            if total > self.max_total_characters:
                raise ValueError("approved portable skill context exceeds configured size limit")
            content_sha256 = entry.get("content_sha256")
            if not isinstance(content_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", content_sha256):
                raise ValueError("approved portable skill has no valid content digest")
            selected_skills.append({
                "skill_name": name,
                "revision": loaded.get("catalog_version"),
                "content_sha256": content_sha256,
            })
            sections.append(section)

        instructions = "\n\n".join(sections) if sections else None
        return {"instructions": instructions, "selected_skills": selected_skills}

    def __call__(self, request: Any, context: Any) -> str | None:
        return self.resolve_for_execution(request, context)["instructions"]
