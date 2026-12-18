# Live provider connectivity check (no inference)

GeoLink can verify configured provider reachability without sending a model prompt.

Run from the repository root:

```bash
python provider_live_check.py
python provider_live_check.py --providers openai,gemini,anthropic
python provider_live_check.py --providers openai,groq --require-all
```

The command uses `ProviderHealthService` and its bounded provider-specific HTTPS model-list probes (or the loopback-only Ollama tags endpoint). It reports provider ID, reachability state, latency, timestamp and a non-secret reason. It never prints credential values, sends prompts, invokes tools, or performs model inference. Thus it is suitable as a zero-inference connectivity preflight, but it does not prove that a generation request, tool call, budget settlement or remote agent workflow will succeed.

Remote provider credentials are read only from the documented environment variables:

- OpenAI: `OPENAI_API_KEY`
- Groq: `GROQ_API_KEY`
- DeepSeek: `DEEPSEEK_API_KEY`
- Gemini: `GEMINI_API_KEY` or `GOOGLE_API_KEY`
- Anthropic: `ANTHROPIC_API_KEY`
- Hugging Face: `HF_TOKEN`
- OpenRouter: `OPENROUTER_API_KEY` (GitHub Actions Secret; authenticated GET only)
- Ollama: no key; local service must be available at loopback `OLLAMA_BASE_URL` (default `http://127.0.0.1:11434`)

Use `--require-all` only when every selected provider is expected to be configured. Without it, missing credentials are reported as unconfigured and do not fail the preflight. A configured provider that is unreachable returns a non-zero exit status.

## What this does not do

- No paid inference or model-generation requests.
- No provider key setup, retrieval or persistence.
- No A2A/MCP endpoint calls; those require their own trusted endpoint configuration and authentication.
- No deployment, production migration or changes to `main`.

For a complete live acceptance test, run this preflight first, then separately authorize one bounded generation/tool-call test per provider and one A2A/MCP lifecycle test per remote endpoint. Those latter tests may incur provider charges and must remain behind explicit task approvals and budget reservations.


## GitHub Actions configuration

For the hosted workflow, provider API credentials must be configured as GitHub Actions **Secrets** (repository or organization secrets available to this repository), using the exact names below:

- `OPENAI_API_KEY`, `GEMINI_API_KEY` (or `GOOGLE_API_KEY`), `GROQ_API_KEY`, `DEEPSEEK_API_KEY`, `ANTHROPIC_API_KEY`, `HF_TOKEN`.
- A2A/MCP bearer credentials: `GEOLINK_A2A_BEARER_TOKEN`, `GEOLINK_MCP_BEARER_TOKEN`.

A2A/MCP endpoint URLs may be configured either as Actions Secrets or as repository/organization Actions Variables, using the exact names `GEOLINK_A2A_BASE_URL` and `GEOLINK_MCP_ENDPOINT`. Bearer tokens and provider API keys must not be stored as Actions Variables.

The current workflow does not bind a GitHub Environment. Environment-scoped secrets therefore will not be available unless the workflow job is explicitly assigned to that environment. A successful workflow with a provider reported as `not_configured` means the corresponding credential was not injected into that run; it does not test whether an unprovided key is valid. Every push to `feature/openrouter-free-only-provider-v1` automatically triggers this zero-inference health workflow; it can also be started manually with `workflow_dispatch`. After adding or rotating repository Actions Secrets, a new push or manual dispatch is required to verify the new values.

Never print, commit, or send secret values in logs, repository files, or chat.

## OpenRouter free-only boundary

The OpenRouter adapter uses the OpenAI-compatible chat-completions endpoint. `ModelGateway.generate` rejects missing model IDs, placeholders, and IDs that do not end in `:free` before network access. The provider registry classifies this route as `free_only`, not as a paid provider. It requires the independent trusted `allow_free_calls` approval, explicit per-task provider allowlist, configured credential, and concrete model ID ending in `:free`; `allow_paid_calls` alone cannot authorize it. The live preflight only performs an authenticated GET against the model catalog and never sends inference. A `:free` suffix is not a guarantee of uninterrupted availability or quota; recheck current pricing and availability before selecting a model.
