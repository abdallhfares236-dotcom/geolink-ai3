"""Portable Agent Skills manifest parsing with fail-closed validation.

This module implements the metadata subset of the Agent Skills specification.
It never executes bundled scripts and never grants tool permissions.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml


MAX_SKILL_FILE_BYTES = 128 * 1024
ALLOWED_FRONTMATTER_KEYS = {
    "name", "description", "license", "compatibility", "metadata", "allowed-tools"
}


@dataclass(frozen=True)
class AgentSkillManifest:
    name: str
    description: str
    license: str | None
    compatibility: str | None
    metadata: dict[str, str]
    allowed_tools: tuple[str, ...]
    skill_dir: str
    instructions: str | None = None

    def to_dict(self, *, include_instructions: bool = False) -> dict[str, Any]:
        data = asdict(self)
        if not include_instructions:
            data.pop("instructions", None)
        data["allowed_tools"] = list(self.allowed_tools)
        return data


def _validate_name(value: Any) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 64:
        raise ValueError("name must be a string of 1-64 characters")
    if value.startswith("-") or value.endswith("-") or "--" in value:
        raise ValueError("name cannot start/end with a hyphen or contain consecutive hyphens")
    if any(
        not (
            char == "-"
            or char.isdigit()
            or (char.isalpha() and char.islower())
        )
        for char in value
    ):
        raise ValueError("name may contain only lowercase alphanumeric characters and hyphens")
    return value


def _resolve_skill_paths(skill_dir: str | Path, root_dir: str | Path | None) -> tuple[Path, Path]:
    candidate = Path(skill_dir)
    try:
        resolved_dir = candidate.resolve(strict=True)
    except OSError as exc:
        raise ValueError("skill directory does not exist") from exc
    if not resolved_dir.is_dir():
        raise ValueError("skill path must be a directory")
    root = Path(root_dir).resolve(strict=True) if root_dir is not None else resolved_dir.parent
    if not root.is_dir() or not resolved_dir.is_relative_to(root):
        raise ValueError("skill directory escapes the configured skills root")
    manifest = resolved_dir / "SKILL.md"
    try:
        resolved_manifest = manifest.resolve(strict=True)
    except OSError as exc:
        raise ValueError("SKILL.md is missing") from exc
    if not resolved_manifest.is_relative_to(resolved_dir) or not resolved_manifest.is_file():
        raise ValueError("SKILL.md must be a regular file inside the skill directory")
    if resolved_manifest.stat().st_size > MAX_SKILL_FILE_BYTES:
        raise ValueError("SKILL.md exceeds the 128 KiB safety limit")
    return resolved_dir, resolved_manifest


def parse_agent_skill_content(
    content: str,
    *,
    expected_name: str,
    include_instructions: bool = True,
    skill_dir: str = "",
) -> AgentSkillManifest:
    """Parse a bounded SKILL.md string without requiring a local filesystem path."""
    if (
        not isinstance(content, str)
        or chr(0) in content
        or len(content.encode("utf-8")) > MAX_SKILL_FILE_BYTES
    ):
        raise ValueError("SKILL.md content is invalid or exceeds the 128 KiB safety limit")
    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("SKILL.md must start with YAML frontmatter delimited by ---")
    try:
        closing = lines.index("---", 1)
    except ValueError as exc:
        raise ValueError("SKILL.md YAML frontmatter is not closed") from exc
    frontmatter_text = "\n".join(lines[1:closing])
    try:
        metadata = yaml.safe_load(frontmatter_text)
    except yaml.YAMLError as exc:
        raise ValueError("SKILL.md frontmatter contains invalid YAML") from exc
    if not isinstance(metadata, dict):
        raise ValueError("SKILL.md frontmatter must be a YAML mapping")
    unknown = set(metadata) - ALLOWED_FRONTMATTER_KEYS
    if unknown:
        raise ValueError(f"unsupported frontmatter keys: {', '.join(sorted(map(str, unknown)))}")

    name = _validate_name(metadata.get("name"))
    if name != expected_name:
        raise ValueError("skill name must match its parent directory name or expected identity")
    description = metadata.get("description")
    if not isinstance(description, str) or not 1 <= len(description.strip()) <= 1024:
        raise ValueError("description must contain 1-1024 non-empty characters")

    license_value = metadata.get("license")
    if license_value is not None and not isinstance(license_value, str):
        raise ValueError("license must be a string")
    compatibility = metadata.get("compatibility")
    if compatibility is not None and (
        not isinstance(compatibility, str) or not 1 <= len(compatibility.strip()) <= 500
    ):
        raise ValueError("compatibility must contain 1-500 characters when provided")

    extra = metadata.get("metadata") or {}
    if not isinstance(extra, dict) or any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in extra.items()
    ):
        raise ValueError("metadata must be a mapping of string keys to string values")

    allowed = metadata.get("allowed-tools", "")
    if not isinstance(allowed, str):
        raise ValueError("allowed-tools must be a space-separated string")
    allowed_tools = tuple(dict.fromkeys(token for token in allowed.split() if token))

    instructions = "\n".join(lines[closing + 1:]).lstrip("\n") if include_instructions else None
    return AgentSkillManifest(
        name=name,
        description=description.strip(),
        license=license_value.strip() if isinstance(license_value, str) else None,
        compatibility=compatibility.strip() if isinstance(compatibility, str) else None,
        metadata=dict(extra),
        allowed_tools=allowed_tools,
        skill_dir=skill_dir,
        instructions=instructions,
    )


def parse_agent_skill(
    skill_dir: str | Path,
    *,
    root_dir: str | Path | None = None,
    include_instructions: bool = True,
) -> AgentSkillManifest:
    """Parse one portable skill directory; fail closed on malformed metadata."""
    resolved_dir, manifest_path = _resolve_skill_paths(skill_dir, root_dir)
    content = manifest_path.read_text(encoding="utf-8")
    return parse_agent_skill_content(
        content,
        expected_name=resolved_dir.name,
        include_instructions=include_instructions,
        skill_dir=str(resolved_dir),
    )


def discover_agent_skills(root_dir: str | Path) -> dict[str, Any]:
    """Discover metadata only; invalid folders are reported and never activated."""
    root = Path(root_dir).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("skills root must be a directory")
    skills: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for candidate in sorted(root.iterdir(), key=lambda item: item.name):
        if not candidate.is_dir():
            continue
        try:
            manifest = parse_agent_skill(
                candidate, root_dir=root, include_instructions=False
            )
            skills.append(manifest.to_dict(include_instructions=False))
        except (OSError, ValueError) as exc:
            errors.append({"directory": candidate.name, "error": str(exc)})
    return {"skills": skills, "errors": errors}
