# Failed queue task triage

The executive diagnostic now emits only bounded, fixed-label failure codes and at most 20 task references. It never selects or logs raw `last_error` strings, full payloads, credentials or provider response bodies.

| Error code | Meaning | Recovery posture |
|---|---|---|
| `model.free_provider_not_authorized` | The task has no valid exact free-provider approval. | No provider call should have been authorized. Obtain the exact task-scoped free approval, then have an operator review before requeue. |
| `model.provider_policy_denied` | The selected provider/model/route violates current policy. | Correct the task route or allowlist and obtain the exact task-scoped approval; operator review before requeue. |
| `approval_required` | The exact task approval is missing or expired. | Do not requeue until a human reviewer grants a new exact approval. |
| `model.provider_http_429`, `model.provider_http_4xx`, `model.provider_http_5xx`, `model.provider_failed`, `provider_error`, `timeout` | The provider or network outcome may be ambiguous. | Manual reconciliation only. Never auto-retry; verify provider-side outcome and billing before any new attempt. |
| `route_mismatch` | The task type and requested worker route disagree. | Fix routing, preserve the original record, then operator review. |
| `lease_error` | Ownership or fencing state needs reconciliation. | Verify the lease token and whether a handler/provider side effect occurred before considering recovery. |
| `unclassified` | No safe classification was possible. | Manual review only; no automatic retry. |

Every sample explicitly sets `automatic_retry_allowed=false`. A diagnostic classification is not an authorization to requeue. The system does not automatically retry any of the existing failed tasks. In particular, provider/network errors are not replayed until their external outcome and possible cost are reconciled.
