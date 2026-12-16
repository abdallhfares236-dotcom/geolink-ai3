# GeoLink Worker Runtime

## Purpose

`worker_runtime.py` adds a small, offline-first dispatch layer between the persistent task queue and reviewed worker implementations.

## Safety model

- A worker is registered only with an explicit, trusted Python callable supplied by application code.
- Registration never invokes the handler.
- Task payloads are treated strictly as JSON data. The dispatcher never imports, evaluates, compiles, or executes payload strings or model-generated code.
- Unknown task types are not claimed; they remain queued until a matching worker is registered.
- Worker handlers run in the current Python process. They are trusted application code, **not sandboxed**. Do not register model-generated or user-supplied code as a handler.
- The first version does not provide OS-level isolation, process supervision, network restrictions, or hard execution timeouts. A future live execution layer must use a separate process/container/remote worker with resource and network controls.
- The dispatcher automatically renews the queue lease in a lightweight background thread while a handler is running. Handlers may still call `context.heartbeat()` for explicit progress checkpoints. If the worker process exits, the renewal thread exits too and the queue can reclaim the job after lease expiry.
- Results and errors are stored in the SQLite queue. Do not place credentials or secrets in task payloads or returned results.

## Components

- `WorkerDefinition`: stable identity, role, task-type routes, capabilities, and provider label.
- `WorkerRegistry`: validates definitions and enforces one registered worker per task type.
- `WorkerContext`: exposes job identity and a lease heartbeat callback.
- `WorkerDispatcher`: claims only task types registered in the registry, invokes the matching trusted handler, and records completion or retry/failure.

## Minimal example

```python
from task_queue import SQLiteTaskQueue
from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry

queue = SQLiteTaskQueue("data/geolink_jobs.sqlite3")
registry = WorkerRegistry()
registry.register(
    WorkerDefinition("researcher-1", "Researcher", "researcher", ("research",)),
    lambda payload, context: {"summary": "Mock result for " + payload["goal"]},
)
queue.enqueue("research", {"goal": "map the architecture"})
print(WorkerDispatcher(queue, registry).dispatch_once("worker-process-1"))
```

The example handler is a trusted, application-defined mock. Provider integration, tool permission enforcement, and isolated execution are intentionally separate future steps.


## Orchestrator integration

The orchestrator accepts an optional `worker_dispatcher` alongside an explicitly configured `task_queue`. It validates that both components share the exact same queue instance. Call `dispatch_background_task(worker_id)` to claim and process at most one supported task. If no dispatcher is configured, dispatch fails closed with a clear runtime error; the orchestrator never creates a queue or worker registry implicitly.


## Bubblewrap sandbox primitive

`sandbox_runtime.py` provides an optional `SandboxRunner` for standalone Python
source. It refuses to run unless the host is Linux and Bubblewrap is installed.
It uses user/mount/network/PID namespaces through `--unshare-all`, read-only
runtime mounts, a temporary writable workspace, a cleared environment, Python
isolated mode, process-group termination, bounded source/output, and POSIX
resource limits. It never falls back to an in-process handler or a plain
subprocess when Bubblewrap is unavailable.

This is an optional primitive with an explicit
`create_sandbox_worker_handler(runner)` adapter for `WorkerDispatcher`.
Register that adapter only for a dedicated task type such as
`sandbox.python`; it accepts exactly one `source` field and treats unavailable,
timeout, and other sandbox failures as permanent rather than retrying through
an unsafe fallback. It is not auto-registered. Its `inspect()` method checks
prerequisites; call `probe()` to run a harmless isolated program and verify
that user namespaces are actually permitted. Runtime
mounts are intentionally limited to the Python installation and system library
directories, not the user's home or project directories. Additional project
inputs must be explicitly staged into the temporary workspace. The sandbox
does not make a compromised host safe, and its security depends on the host
kernel, Bubblewrap configuration, and deployment policy.
