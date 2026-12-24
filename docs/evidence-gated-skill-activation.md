# Evidence-gated skill activation requests

A skill-effectiveness review approval is not an activation approval.

The `request_evaluation_gated_skill_activation` boundary requires:
- A persisted evaluation whose SHA-256 digest matches its stored payload.
- `automatic_promotion=false` and `human_review_required=true`.
- A verified evidence status and `candidate_improved` outcome.
- An exact candidate revision match.
- The exact review request to be approved and digest-bound to that evaluation.
- The portable skill to remain quarantined with no tool, network, or code-execution grants.

Only then does the gate ask the existing portable-skill lifecycle to create its separate digest-bound activation approval request. A second human decision is still required before that lifecycle can activate instruction-context access. The gate never calls activation, consumes an approval, loads instructions, dispatches a worker, or changes permissions.

This is a request-time policy boundary, not proof of deployed enforcement across all callers. The existing portable-skill lifecycle remains independently protected by its own digest-bound human approval.
