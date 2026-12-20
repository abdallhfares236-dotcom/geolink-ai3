# Bounded scheduled PostgreSQL planner

This workflow starts one short planner session every five minutes. It is a low-cost
periodic execution path for deployments that do not have an always-on planner host.

## Required opt-in

The workflow safely skips unless both conditions are true:

- Repository variable `GEOLINK_ENABLE_CLOUD_PLANNER=true`.
- Repository secret `GEOLINK_DATABASE_URL` points to the shared PostgreSQL database
  used by chat intake and workers.

The secret-bearing job is restricted to `refs/heads/main`. Unmerged feature branches
cannot access the database secret. No credentials are created or changed by this
workflow.

## What each session does

Each run processes at most one pending goal-intake request and advances one bounded
planning cycle. It uses deterministic dependency planning in this integration slice.
Both free and paid model inference are explicitly disabled; no provider key is needed.
Ready work is persisted into the shared PostgreSQL task queue with stable task
identities and dependencies.

**This scheduled workflow does not execute queued model tasks.** The worker runtime now
supports the same PostgreSQL queue through `GEOLINK_QUEUE_BACKEND=postgresql`, but
real task execution remains gated on trusted provider approval and budget enforcement.
The safe mock provider is for tests and synthetic smoke checks only; it must not be
used to mark real user goals as completed. This separation prevents mock output from
being mistaken for actual work.

## Worker runtime interface

A deployment with its own governed worker configuration can attach a worker to the
shared queue by setting `GEOLINK_QUEUE_BACKEND=postgresql` and
`GEOLINK_DATABASE_URL`, then invoking:

```bash
python -m worker_service --max-tasks 1 --max-runtime-seconds 45
```

The runtime limit and task limit bound the session. Do not enable a cloud provider
until its credentials, trusted approval, allowlist, and budget/settlement adapters
are configured and validated. Never put the database URL or provider credentials
in workflow inputs or task payloads.

## Enablement and operational limits

After merging this workflow to the default branch, set the repository variable and
secret above. The workflow does not print the database URL or any secret. If either
setting is absent, it exits successfully before checkout or database access.

This is scheduled periodic work, not a 24/7 daemon. GitHub Actions may delay scheduled
runs, and each run ends after its bounded cycle.
