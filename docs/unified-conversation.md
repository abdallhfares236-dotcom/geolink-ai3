# GeoLink unified conversation interface

GeoLink's chat input is the single front door for user work. The sidebar is reserved
for creating and switching conversations only; it does not contain separate pages
for models, tools, agents, workers, or institutional capabilities. Model and work
preferences live in a collapsed conversation-settings panel. Tools, agents, background
workers, governance, and institutional continuity are reached through the same chat input.

## Routing behavior

- Ordinary messages go to the conversational agent.
- Explicit requests for the agent team (for example, "فريق الوكلاء") go to the
  existing multi-agent workflow.
- Explicit background requests (for example, "في الخلفية" or "بعد إغلاق المحادثة")
  are registered with the background queue. Registration is not completion.
- Explicit slash commands are handled locally where possible and do not call a model.

## Chat commands

| Command | Purpose |
| --- | --- |
| `/help` | Show command help |
| `/capabilities` | Show one combined status of models, tools, API contracts, skills, agents, and queue |
| `/status` | Show queue and institutional status |
| `/providers` | Show configured provider capabilities without exposing credentials |
| `/tools` | List registered conversation tools and their descriptions |
| `/usage` | Show model call counts and token usage; cost stays unknown without verified pricing |
| `/openapi-preview || JSON` | Safely parse OpenAPI 3.x and register declarative operation contracts |
| `/api-tools` | List discovered API contracts; they are not live connectors |
| `/ask-once provider [model] || prompt` | Make exactly one explicit provider request from chat; credentialed calls are not retried |
| `/jobs` | List recent background jobs |
| `/skills` | List registered skills |
| `/approvals` | List pending human approvals; does not approve them |
| `/audit` | Show recent audit events |
| `/strategy` | Show strategy items |
| `/sandbox` | List staged skills and test status |
| `/propose-skill name || function || description || python code` | Stage and test a proposed skill |
| `/promote-skill name` | Request guarded promotion; human approval remains required |
| `/handoff` | Export the institutional handoff text into the conversation |
| `/team goal` | Run the existing agent team workflow |
| `/background goal` | Register a background task |
| `/long goal || step 1 || step 2` | Persist a multi-step task |
| `/run-job id` | Execute the next step of a saved long-running task |
| `/resume-job id` | Resume a paused long-running task |

## API discovery boundary\n\nOpenAPI import accepts JSON documents up to 512 KiB, resolves only local component references, and requires HTTPS servers (loopback HTTP is allowed for local development). It registers declarative tool contracts only. No network requests, remote reference fetches, credential storage, generated code, or live API execution occur in this stage. Specs that declare authentication are rejected until a reviewed secret-store adapter exists; credential-like path/query/header parameters and nested body fields cannot be supplied as ordinary tool arguments. Mutating operations are marked as requiring approval.\n\n## Safety boundaries

- The router selects a lane; it does not grant permissions.
- Human approval is not inferred from chat text or UI actions.
- Gemini-backed interactive chat and team inference are locked by default; a configured API key alone does not authorize billable inference. Local commands and offline tools remain available.
- External one-shot chat calls use `/ask-once`; typing this command is explicit intent for one request. Paid inference remains hard-disabled even with that command until a verified pricing catalog and enforceable per-call spending cap exist. Free-tier providers still require explicit model selection and may have provider-side terms.
- Any future credentialed one-shot call is limited to one HTTP attempt to avoid accidental duplicate billing after ambiguous timeouts. Token usage is recorded without storing prompts; estimated cost remains unknown until verified pricing is available.
- OpenRouter requires an explicitly named model ending in `:free`; the model label alone is not a guarantee of provider-side zero cost, so review provider terms.
- A background queue receipt is not evidence that a worker completed the task.
- Local commands and status reads do not require model inference.
