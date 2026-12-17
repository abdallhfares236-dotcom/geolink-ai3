# GeoLink AI Recovery Baseline

Date: 2026-12-16

## Scope and safety boundaries

- Repository: `abdallhfares236-dotcom/geolink-ai3` only.
- Baseline commit: `eac71fbf209d451446a16de37cf7fcf556ab1257`.
- Protected branch: `main`; this recovery effort must not commit to or push to it.
- Recovery branch: `recovery/phase-0-1-baseline`.
- Backup branch: `backup/pre-recovery-2026-12-16`.
- Runtime state under `state/` is preserved. Do not print, rewrite, reset, or delete it during baseline work.
- No live model calls, GitHub self-writes, deployment, or autonomous code execution are permitted in baseline CI.

## Findings verified from repository source

1. The current application path is Streamlit and imports `GeminiGateway`, `GeoLinkAgentEngine`, `GovernanceManager`, `SkillRegistry`, and `WorkspaceStore`.
2. `model_gateway.py` currently defines `GeminiGateway`; current learning/orchestration modules import `ModelGateway`. The contract is inconsistent.
3. `geolink_orchestrator.py` expects a `generate(...)` interface and provider metadata, unlike the current `GeminiGateway.generate_step(...)` interface.
4. `tools.call_rest_api` accepts arbitrary HTTP(S) destinations and currently lacks sufficient private-network/redirect/response-size protections.
5. Skill validation and execution must not be treated as a security sandbox.
6. `github_self_evolver.py` contains repository write functionality. It must remain unavailable to autonomous execution until branch/PR-only controls and explicit human approval are enforced.
7. `geolink_autonomous_night_shift.py` is YAML-formatted despite its Python extension; it must not be executed or compiled as Python.
8. Existing test files are not yet a reliable CI suite: `test_five_stages.py` defines `run_all_checks()` rather than pytest-discoverable tests, while `test_gateway_503.py` imports a currently undefined `ModelGateway` and executes assertions at import time.
9. Requirements currently omit pytest.

## Recovery principles

- Preserve the current UI, governance, and all operational state.
- Restore capabilities through explicit adapters and stable interfaces, not blind historical file copies.
- Keep Mock/offline tests independent of API keys and network access.
- Use read-only CI permissions.
- Keep provider credentials in GitHub secrets or local environment variables; never commit them.
- Do not merge to `main` without review.

## Planned implementation sequence

### Phase 0 — repository protection
- Preserve the baseline using the backup branch.
- Work only on the recovery branch.
- Keep the current main head unchanged.

### Phase 1 — baseline contracts and CI
- Add development-only pytest requirements.
- Add static repository sanity checks.
- Add a read-only CI workflow that runs those checks.
- Do not claim that static checks prove application runtime correctness.

### Phase 2 — gateway compatibility
- Define a provider-neutral request/response contract.
- Add a Mock adapter and tests requiring no secrets.
- Add Gemini compatibility without breaking the existing UI's `GeminiGateway`.
- Add OpenAI/DeepSeek adapters only behind the same contract and opt-in credentials.

### Phase 3 — tools and execution security
- Centralize tool registration and authorization.
- Block private, loopback, link-local, and metadata-service destinations; validate redirects and DNS resolution.
- Bound timeouts and response sizes.
- Move untrusted code/skills into a real isolated execution boundary.

### Phase 4 — orchestration and agents
- Reconcile current orchestration APIs with the gateway contract.
- Add task routing, specialist agents, evaluation, and supervisor policies.
- Keep agent permissions least-privilege.

### Phase 5 — durable memory and long-running jobs
- Preserve and version current state.
- Add atomic writes, schema validation, recovery, and durable task checkpoints.
- Separate operational state from source control.

### Phase 6 — controlled evolution
- Proposal -> isolated branch -> tests -> human approval -> pull request.
- Disable autonomous direct writes to protected branches.
- Never auto-merge self-generated changes.

## Baseline CI limitations

The initial workflow intentionally runs static syntax and repository-integrity checks only. It does not claim to validate model connectivity, application startup, provider fallback, agent orchestration, sandbox isolation, or cloud durability. Those require dedicated tests in later phases.
