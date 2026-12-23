# Free-only Gemini worker route

GeoLink can use the pinned Gemini API free-tier model `gemini-4-hydrogen` for scheduled worker tasks. This route is opt-in and task-scoped.

## Safety contract

- The worker accepts only task approvals whose provider is `gemini` and whose model is exactly `gemini-4-hydrogen`.
- The model is classified as `free_only`; a paid approval does not authorize it, and a free approval cannot authorize another Gemini model.
- PostgreSQL provider approvals are required for shared workers.
- No provider fallback is attempted. Missing credentials, unavailable free-tier access, or quota exhaustion fail the task rather than switching to a paid model.
- Google Search grounding is not enabled. Research workers continue to use their separately configured retrieval path.
- The free tier has data-use terms that may allow Google to use prompts and responses to improve products. Do not send credentials, secrets, or sensitive personal data to this route.

## Required configuration

1. Keep `GEOLINK_DATABASE_URL` configured as an Actions secret.
2. Ensure `GEMINI_API_KEY` is configured as an Actions secret.
3. Set `GEOLINK_ENABLE_CLOUD_PLANNER=true` to run scheduled planner cycles.
4. Set `GEOLINK_ENABLE_FREE_MODEL_WORKER=true` to opt in to worker execution.
5. Leave `GEOLINK_FREE_WORKER_PROVIDER` unset or set it to `gemini`. The default is Gemini; `openrouter` remains an explicit alternative.
6. Ensure `GEOLINK_PROVIDER_APPROVER_ALLOWLIST` contains the authorized GitHub approver.
7. Apply the reviewed worker-presence and provider-approval PostgreSQL migrations before enabling the worker.

## Approving a task

Use the **GeoLink Task-Scoped Provider Approval Admin** workflow on `main`:

1. Run `list` to inspect the bounded pending-task inbox.
2. For an eligible task, run `grant` with provider `gemini`, model `gemini-4-hydrogen`, the exact task ID, and an audit reason.
3. The approval is bound to that task and expires. Revocation demotes a still-queued task.
4. The worker claims only `ai.task.approved.gemini` routes.

The scheduled worker remains disabled until the explicit enablement variable is set. A successful scheduled workflow with the worker disabled is a safe skip, not evidence that a task executed.
