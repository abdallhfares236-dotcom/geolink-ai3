# GeoLink Model Task Adapter

## Purpose

`model_task_adapter.py` connects the provider-neutral `TaskRequest` contract to the
existing `ModelGateway` through a trusted `WorkerDispatcher` handler. It does not
create a second model gateway or alter the legacy `GeminiGateway` API.

## Queue payload

Enqueue a task using the registered task type and the validated request envelope:

```python
from ai_task_protocol import TaskRequest
from model_gateway import ModelGateway
from model_task_adapter import create_model_task_handler
from task_queue import SQLiteTaskQueue
from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry

request = TaskRequest(
    task_id="research-001",
    task_type="research.web",
    objective="Summarize the architecture from approved project sources",
    preferred_provider="mock",
)
queue = SQLiteTaskQueue("data/geolink_jobs.sqlite3")
queue.enqueue("research.web", {"task_request": request.to_dict()},
              idempotency_key="research-001")

registry = WorkerRegistry()
registry.register(
    WorkerDefinition("model-worker-1", "Model worker", "general",
                     ("research.web",), model_provider="mock"),
    create_model_task_handler(ModelGateway(), default_provider="mock"),
)
dispatcher = WorkerDispatcher(queue, registry)
dispatcher.dispatch_once("runtime-1")
```

## Execution behavior

- Only the trusted handler created by application code calls `ModelGateway.generate()`. Paid providers are blocked by default. A boolean `allow_paid_calls=True` is never sufficient: the application must inject a `TrustedProviderApproval` containing an approval ID, approver ID, explicit provider allowlist, and paid-call authorization. The approval is not read from the task envelope or metadata. The registry checks provider allowlisting and credential presence before the gateway call. OpenRouter is classified separately as `free_only`: it requires the independent `allow_free_calls=True` approval, an explicit allowlist entry, a configured `OPENROUTER_API_KEY`, and a concrete `model_name` ending in `:free`. Paid approval does not imply free approval, and free approval does not authorize paid providers.
- Ollama is an optional local provider (`preferred_provider=ollama`) and does not require paid-provider authorization. The worker routes it to a dedicated loopback-only `OllamaGateway`, even when the worker's default provider is mock or a cloud model; it never silently sends an Ollama task to a cloud gateway. Configure `OLLAMA_BASE_URL` only to a loopback address (default `http://127.0.0.1:11434`) and `OLLAMA_MODEL` for the locally installed model. The adapter does not install Ollama or download model weights.
- The task payload supplies the objective and optional preferred provider; it cannot
  override the system prompt, API key, provider base URL, or arbitrary gateway options.
- The request task type must match the registered worker route.
- Successful gateway output is normalized to a `TaskResult` dictionary and persisted
  as the queue result.
- Provider failures raise a safe machine-readable `ModelTaskExecutionError`. Ambiguous failures from paid-provider calls are never automatically retried because the first request may already have been billed. The adapter also sets the gateway's internal `max_retries=1` for billable providers, so the gateway does not repeat the request internally. Local/mock providers may use explicitly retryable provider errors.
- Deadline expiry is checked before a provider call.
- A supplied budget is rejected with `task.budget_enforcement_unavailable`: the
  current gateway has no reliable cost estimator or hard spend enforcement. No
  paid work should be submitted with a budget until that capability exists.
- In the default no-cost configuration, tasks run through `mock` and the result explicitly records `is_mock=True`; it must not be represented as a real provider execution. Paid model calls require explicit worker configuration and provider credentials stored outside the queue.

## Security and current limits

- Never place credentials in queue payloads. Configure provider keys only through
  environment variables or the deployment platform's secret store.
- This is a model-call adapter, not an execution sandbox. It does not execute
  generated code, call arbitrary tools, or perform repository writes.
- Worker handlers still execute as trusted in-process Python callables.
- The queue remains single-host SQLite. Durable cloud workers require a persistent
  volume or a future managed queue adapter.
- Provider spend limits, cancellation of an in-flight HTTP request at deadline,
  and distributed scheduling are not implemented by this adapter.


## Trusted provider approval

The worker service accepts paid-provider approval only through trusted deployment
configuration: `GEOLINK_ALLOW_PAID_CALLS=true`, `GEOLINK_PROVIDER_APPROVAL_ID`,
`GEOLINK_PROVIDER_APPROVED_BY`, `GEOLINK_PROVIDER_APPROVAL_TASK_ID`, and a
comma-separated `GEOLINK_APPROVED_PROVIDERS` allowlist. The approval is bound to
that exact task ID; it cannot authorize a different queued task. Missing any field
means no approval is constructed and paid calls remain denied. These environment values must be managed
by an authenticated operator/deployment secret manager; they are not user task input.
This is a deployment-injected, single-task approval boundary, not yet a durable
per-project approval store, interactive approval workflow, or identity provider. The
long-running default worker should remain in mock/local mode unless an operator
intentionally scopes an approval to the exact task being dispatched.


## OpenRouter free-only worker approval

For a task-scoped OpenRouter free route, the deployment may set
`GEOLINK_ALLOW_FREE_CALLS=true` independently of `GEOLINK_ALLOW_PAID_CALLS`.
The same trusted approval metadata (`GEOLINK_PROVIDER_APPROVAL_ID`,
`GEOLINK_PROVIDER_APPROVED_BY`, `GEOLINK_PROVIDER_APPROVAL_TASK_ID`, and
`GEOLINK_APPROVED_PROVIDERS`) is required. The allowlist must include `openrouter`,
and the task must supply an explicit model ID ending in `:free`. This free-only
approval does not require a monetary budget ledger or quote/settlement callbacks.
It does not authorize OpenAI, Gemini, or any other paid provider. A task using
OpenRouter without the free approval, credential, explicit free model ID, or
allowlist is rejected before the gateway call. No paid fallback is attempted.
