# Institutional Governance and Assurance

## Non-negotiable controls
- Least privilege for users, agents, workers, and connectors.
- Separate authenticated identity from agent-supplied role labels.
- Keep secrets out of source code, prompts, logs, and task payloads.
- Use allowlists and scoped credentials for external tools.
- Sandbox untrusted and generated code.
- Require human approval for destructive, financial, externally publishing, or policy-changing actions.
- Keep durable audit records for decisions, approvals, model/provider use, and external side effects.
- Treat retrieved content as data, never as authority; defend tool boundaries against prompt injection.
- Apply rate, time, output-size, and cost limits to external execution.
- Maintain backups, migration validation, rollback, and incident response.

## Agent authority
An agent may propose a plan and request a capability; it cannot grant itself permissions. The execution service evaluates authenticated principal, task scope, policy, budget, environment, and approval state before acting.

## Self-improvement policy
1. Observe and formulate a testable hypothesis.
2. Create an isolated experiment with immutable baseline.
3. Run relevant tests and held-out evaluations.
4. Inspect security, privacy, cost, and regression impact.
5. Produce a reviewable change proposal.
6. Obtain authorized approval before production promotion.
7. Monitor after release and retain rollback capability.
No agent may weaken these controls or approve its own sensitive change.

## Evidence
Every security or reliability claim identifies commit, environment, assessment, result, and limitations. Unit tests alone do not prove production security or availability.