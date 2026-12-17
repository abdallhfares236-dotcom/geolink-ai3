# Usage Ledger

`UsageLedger` stores a minimal, durable record of model usage in SQLite.

## What is recorded

- Task/event identifier (used as an idempotency key)
- Provider and model
- Input, output, and total token counts when the provider reports them
- Request latency when available
- Whether the response was mock/local or a live provider response
- Timestamp

It deliberately does not store prompts, model responses, API keys, or arbitrary provider payloads.

## Use with the model task adapter

```python
from model_gateway import ModelGateway
from model_task_adapter import create_model_task_handler
from usage_ledger import UsageLedger

ledger = UsageLedger("data/geolink_usage.sqlite3")
handler = create_model_task_handler(
    ModelGateway(),
    default_provider="mock",
    usage_ledger=ledger,
)
```

The gateway normalizes documented token counters from OpenAI-compatible responses and Gemini usage metadata. If a provider omits usage data, the corresponding values remain unknown; they are never estimated from prompt length.

## Costs and budgets

`estimated_cost` is intentionally NULL. No pricing is invented or assumed. A future pricing catalog must be versioned by provider, model, currency, effective date, and source before cost estimates or budget enforcement are enabled. The current task adapter continues to reject budgeted tasks because enforceable spend limits are not yet implemented.

## Boundaries

This ledger measures calls made through the new model-task adapter when it is configured with a ledger. It does not yet intercept every direct call to `ModelGateway` or the legacy `GeminiGateway`. SQLite is local/single-host storage, not a distributed billing service.
