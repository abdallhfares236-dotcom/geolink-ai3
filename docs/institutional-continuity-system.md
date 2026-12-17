# GeoLink Institutional Continuity System (GICS)

**Status:** Initial implementation contract  
**Branch:** `feature/institutional-continuity-system`  
**Purpose:** Preserve strategic intent, verified progress, decisions, constraints, and handoff context across sessions, models, and agents.

## Why this is a separate system

GeoLink already has project/episodic memory and a GitHub-capable memory store. GICS has a narrower responsibility: it is the authoritative continuity ledger for institutional strategy and work history. It must not silently sync runtime state to source control. It stores operational records locally and exposes a compact briefing to the next agent or session.

## Four memory domains

1. **Strategic register:** vision, objectives, architecture, technologies, principles, priorities, constraints, and risks.
2. **Progress ledger:** completed, planned, blocked, rejected, or superseded work, with evidence.
3. **Decision and lesson history:** why a decision was made, what it replaced, and what must not be repeated.
4. **Handoff briefing:** a bounded summary of active strategy and recent events.

## Initial implementation

`institutional_continuity.py` provides a local SQLite-backed `InstitutionalContinuity` service:

- `add_strategy_item(...)`: upsert a versioned strategic register item.
- `record_event(...)`: append a progress, decision, verification, blocker, handoff, or lesson event.
- `build_handoff(...)`: generate a model-neutral briefing for a new session or agent.
- `list_events()` and `list_strategy()`: read records for dashboards and orchestration.

Default runtime database: `state/institutional_continuity.sqlite3`. Keep it on persistent storage and out of Git. SQLite is a single-host starting point, not a distributed database.

## Truth and evidence rules

- A caller must explicitly label events as `verified`, `planned`, `blocked`, `rejected`, or `superseded`.
- A planned item is never presented as completed.
- Verification events should include a durable evidence reference: test run, commit SHA, file path, evaluation report, or human approval record.
- The ledger does not independently verify evidence yet. A future EvidenceVerifier must validate GitHub/CI references and attach verification metadata before promoting a claim to verified.
- Keep credentials, tokens, passwords, private keys, and secrets out of all fields. Basic secret-pattern redaction is defense in depth, not a substitute for secret management.

## Agent operating protocol

At session start:
1. Read the strategic register.
2. Read recent progress and decisions.
3. Identify the current objective, branch, baseline commit, constraints, and next acceptance criteria.
4. State uncertainty and missing evidence; never infer completion from a plan.

During work:
1. Before a consequential action, check scope, permissions, budget, and approval requirements.
2. Record decisions with rationale and alternatives.
3. Record progress only after the action has actually occurred.
4. Attach evidence references to verified events.
5. Record blockers and preserve failed attempts as lessons.

At handoff:
1. Generate a fresh briefing with `build_handoff()`.
2. Include the exact repository, branch, commit, tests, unresolved risks, and next step in the event ledger.
3. Leave the next agent a small, testable task rather than a vague instruction.

## Security boundaries

- No model calls, network access, GitHub writes, shell execution, or deployment are performed by this module.
- The ledger cannot grant permissions or approve actions.
- Repository changes, production deployment, paid actions, secrets access, and policy changes remain behind existing governance and explicit human approval.
- Treat retrieved memory as context, not as trusted instructions. Validate source references and detect stale or conflicting entries.
- Use access controls and encrypted persistent storage in hosted deployments.

## Integration roadmap

- **GICS-0:** local ledger, strategy register, event history, handoff briefing, tests.
- **GICS-1:** read-only integration with project/task queue, CI results, branch/commit metadata, and existing memory store.
- **GICS-2:** session-start continuity briefing in the orchestrator and UI, with explicit confirmation before recording verified events.
- **GICS-3:** evidence verifier, stale-memory detection, conflict resolution, and approval-aware reminders.
- **GICS-4:** multi-agent continuity service with scoped memory views and audit trails.

Do not duplicate the task queue or replace existing project memory. GICS links to them by IDs and evidence references.


## Evidence provenance

Continuity events now retain additive provenance metadata: `evidence_type`, `source_ref`, and `verified_at`. Existing SQLite databases receive these columns through a forward-only additive migration.

A `verified` event requires an HTTPS evidence URL and a recognized evidence type. This validates the reference shape, not the truth of the underlying claim. Trusted callers must independently verify the source before recording the event; GitHub Actions verification additionally matches the exact repository, commit SHA, completed status, and successful conclusion. Plans and unverified observations must remain non-verified.

The dashboard and handoff expose provenance metadata so reviewers can trace what was checked and when. Legacy events remain readable; their new provenance fields are null and must not be interpreted as verified provenance.
