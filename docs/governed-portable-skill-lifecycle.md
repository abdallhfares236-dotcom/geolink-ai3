# Governed portable skill lifecycle

Portable Agent Skills are instruction packages, not executable Python plugins. GeoLink keeps their content separate from executable custom skills.

## Lifecycle

1. **Discover**: parse SKILL.md with the existing fail-closed parser. Invalid manifests and paths are rejected.
2. **Quarantine**: stage metadata and the exact SHA-256 digest in a separate portable catalog. This does not expose instructions to an agent.
3. **Approve**: create a durable approval request bound to the skill name and exact digest. Any content change invalidates the request.
4. **Activate for context**: consume the one-time approval and permit instruction-context loading only.
5. **Revoke**: return the skill to quarantine and block further context loading.

## Trust boundary

- The Markdown instruction body is always treated as untrusted input.
- allowed-tools is recorded as a request for review only; it never grants capabilities.
- Portable skill activation grants no tool permissions, network access, code execution, production mutation, or provider spending.
- Tool access must continue to be decided by GeoLink's independent server-side tool registry, role policy, allowlists, and task-bound approvals.
- The exact manifest digest is checked both when approval is requested and when instructions are loaded.
- A corrupt catalog fails closed rather than silently resetting to an empty catalog.

## API

Use PortableSkillLifecycle(skill_registry) to share the existing SkillRegistry approval service and governance audit trail. The catalog is stored separately from executable skill registries.

- stage(name)
- request_activation(name)
- decide_activation(request_id, decision=...)
- activate(name)
- load_approved_for_context(name)
- deactivate(name)

This is a local durable catalog backed by atomic JSON replacement and the configured approval store. It is not yet a distributed PostgreSQL skill registry and does not claim cross-machine coordination.
