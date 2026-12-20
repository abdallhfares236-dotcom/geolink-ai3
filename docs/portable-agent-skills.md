# Portable Agent Skills integration

GeoLink supports the Agent Skills directory format through `agent_skill_spec.py`.

## Format and loading

A portable skill is a directory containing `SKILL.md` with YAML frontmatter and Markdown instructions. The parser validates:
- required `name` and `description`;
- lowercase name syntax, 64-character limit, and exact parent-directory match;
- optional `license`, `compatibility`, string-to-string `metadata`, and experimental `allowed-tools`;
- YAML safety, file-size limits, and directory/file path containment.

`SkillRegistry.discover_portable_skills()` loads metadata only. `load_portable_skill(name)` loads the instruction body on demand. The parser never executes scripts and never grants permissions. The `allowed-tools` field is informational metadata only; actual tool access must still be intersected with GeoLink's server-side ToolRegistry, role permissions, durable approvals, and allowlists.

The initial parser uses PyYAML's `safe_load`; arbitrary Python YAML object constructors are not enabled. It intentionally rejects unknown frontmatter keys to make format/version mismatches visible.

## Security and rollout

- Skills are discovered from immediate child directories of the configured skills root.
- `SKILL.md` symlinks or skill directories escaping the configured root are rejected.
- File size is capped at 128 KiB.
- Discovery reports invalid directories without activating them.
- Existing custom Python skill staging, sandboxing, approvals, and promotion remain separate; this change does not automatically import or execute external skills.

## Standards references

- [Agent Skills specification](https://agentskills.io/specification)
- [Agent Skills reference validator](https://github.com/agentskills/agentskills/tree/main/skills-ref)
