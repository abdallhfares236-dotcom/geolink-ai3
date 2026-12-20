# Bounded scheduled PostgreSQL planner

This workflow starts one short planner session every five minutes. It is a low-cost
periodic execution path for deployments that do not have an always-on planner host.

## Required opt-in

The workflow safely skips unless both conditions are true:

- Repository variable `GEOLINK_ENABLE_CLOUD_PLANNER=true`.
- Repository secret `GEOLINK_DATABASE_URL` points to the shared PostgreSQL database
  used by the chat intake and workers.

The secret-bearing job is restricted to `refs/heads/main`. Unmerged feature branches
cannot access the database secret. No credentials are created or changed by this
workflow.

## Execution limits and model policy

Each session processes at most one pending goal-intake request and runs one bounded
planning cycle. It uses deterministic dependency planning in this integration slice.
Both free and paid model inference are explicitly disabled; no provider key is needed.
The planner persists goal revisions and dispatches ready work into the shared
PostgreSQL task queue. Separate governed workers execute tasks.

This is scheduled periodic work, not a 24/7 daemon. GitHub Actions may delay scheduled
runs, and each run ends after its bounded cycle.

## Enablement

After merging this workflow to the default branch, set the repository variable and
secret above. The workflow does not print the database URL or any secret. If either
setting is absent, it exits successfully before checkout or database access.
