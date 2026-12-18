# GeoLink persistent cloud runtime

## What is now connected

The Streamlit UI and the background worker now use the same queue factory:

- `GEOLINK_QUEUE_BACKEND=sqlite` remains the default local/single-host mode.
- `GEOLINK_QUEUE_BACKEND=postgresql` requires `GEOLINK_DATABASE_URL`; missing or invalid configuration fails closed instead of silently creating a second SQLite queue.
- UI task submission, recent-job status, and worker polling share the PostgreSQL `geolink_jobs` table. This closes the former UI-SQLite / worker-PostgreSQL split.
- Worker provider defaults to `mock`; paid and free model calls are disabled in the deployment templates.

## Deployment modes

### External managed PostgreSQL

Use `docker-compose.cloud.yml` for the web app and worker(s) against a persistent PostgreSQL database:

```bash
export GEOLINK_DATABASE_URL='postgresql+psycopg://USER:PASSWORD@HOST:5432/DATABASE'
export GEOLINK_WEB_BIND='127.0.0.1'
docker compose -f docker-compose.cloud.yml up -d --build
```

Keep the database URL in the host secret manager or protected environment, never in Git. Put a TLS-enabled URL in production. The web process persists workspace and institutional memory in its named volume; the durable task queue is PostgreSQL.

The cloud compose stack also starts a fenced continuous planner. Submit a durable multi-step goal from the running planner container:

```bash
docker compose -f docker-compose.cloud.yml exec geolink-planner \
  python -m cloud_planner_service create-goal \
  --goal-id research_report_01 \
  --objective "Prepare a verified research report" \
  --step "Collect and organize source material" \
  --step "Analyze evidence and identify gaps" \
  --step "Write and check the final report"
```

Steps are persisted in PostgreSQL and released sequentially as prior queue jobs complete. Check progress with:

```bash
docker compose -f docker-compose.cloud.yml exec geolink-planner \
  python -m cloud_planner_service status
```

The planner uses the shared database lease/fencing and can be restarted or deployed on a separate host with `docker-compose.planner.yml`; only the current lease owner performs planning transitions. The default planner payloads explicitly select `mock`, so this runtime validates durable orchestration without spending model credits. Model-driven planning/inference remains behind task-scoped provider approvals.

To scale workers on this host:

```bash
docker compose -f docker-compose.cloud.yml up -d --scale geolink-worker=4
```

For independent worker hosts, copy the repository or a pinned image to each host, set the same trusted `GEOLINK_DATABASE_URL`, then run:

```bash
docker compose -f docker-compose.worker.yml up -d --scale geolink-worker=2
```

Each host must have network access to the same PostgreSQL service, TLS and firewall rules configured, and a unique `GEOLINK_WORKER_ID` prefix. The worker image defaults to mock mode; do not turn on provider execution without task-scoped approval, exact model allowlists, and a shared budget/usage policy.

### Self-hosted PostgreSQL on one cloud VM

For a low-cost single-VM deployment with persistent Docker volumes and automatic daily dumps:

1. Generate a URL-safe random password, e.g. `openssl rand -hex 32`.
2. Export `GEOLINK_POSTGRES_PASSWORD` without committing it.
3. Start the stack:

```bash
export GEOLINK_POSTGRES_PASSWORD="$(openssl rand -hex 32)"
export GEOLINK_WEB_BIND='127.0.0.1'
docker compose -f docker-compose.cloud.yml -f docker-compose.selfhosted.yml up -d --build
```

This mode stores PostgreSQL data in `geolink_postgres_data` and daily custom-format backups in `geolink_postgres_backups` (14-day local retention). It is a single-host self-hosted database, not a managed HA database. Keep a second off-host encrypted copy of backups; a disk/VM loss can destroy both local volumes.

## Backup and restore rehearsal

The backup loop writes a temporary dump, validates it with `pg_restore --list`, atomically renames it, and writes a SHA-256 sidecar. It never prints the database password.

To inspect backups:

```bash
docker compose -f docker-compose.cloud.yml -f docker-compose.selfhosted.yml exec geolink-postgres-backup ls -lh /backups
```

To rehearse restoration without overwriting the source database, copy a dump into the backup container or mount it read-only, then run:

```bash
docker compose -f docker-compose.cloud.yml -f docker-compose.selfhosted.yml exec geolink-postgres-backup \
  bash /usr/local/bin/postgres_restore_rehearsal.sh /backups/geolink-YYYYMMDDTHHMMSSZ.dump
```

The script restores into a newly created `geolink_restore_*` database, verifies that public tables exist, and drops the rehearsal database on exit. Set `KEEP_RESTORE_DB=true` to retain it for inspection. This is a restore rehearsal, not a production restore or cutover.

For real SQLite-to-PostgreSQL cutover, use `migrate_sqlite_planning_to_postgres` only after quiescing writers, taking independent backups of all source databases, restoring those backups in a rehearsal, comparing counts and job mappings, and approving a maintenance window. No real user data is migrated by this deployment package.

## Long-running background execution

The durable background path is now:

1. Streamlit validates and enqueues a `TaskRequest` into the configured shared PostgreSQL queue.
2. One or more independent `worker_service` processes claim work using `SKIP LOCKED`, lease tokens, heartbeats, and retry rules.
3. The UI reads task status/results from that same PostgreSQL queue after refresh.
4. If a worker host stops, its lease expires and another worker can recover the task according to queue retry policy.

Docker uses `restart: unless-stopped`; multiple worker hosts can connect to the same database. This provides durable queued work and recoverable worker execution. It does not guarantee exactly-once external side effects; handlers must remain idempotent. The continuous planner and its PostgreSQL fencing are available in the codebase, but this compose stack does not silently create strategic goals or authorize model inference.

GitHub Actions remains a bounded supplementary scheduler, not an always-on daemon. The optional `.github/workflows/cloud-queue-worker.yml` polls a configured persistent PostgreSQL queue hourly and can also be dispatched manually. It skips safely when the `GEOLINK_DATABASE_URL` secret is absent, runs in mock mode, and stops after a task/runtime budget. Use persistent worker containers above for continuous processing. The worker CLI supports `--max-tasks` and `--max-runtime-seconds`; persistent containers omit both limits.

## Security and operational limits

- Keep `GEOLINK_WORKER_PROVIDER=mock`, `GEOLINK_ALLOW_PAID_CALLS=false`, and `GEOLINK_ALLOW_FREE_CALLS=false` until a separate provider approval and budget setup is reviewed.
- Never commit database URLs, provider keys, or passwords.
- Do not expose PostgreSQL to the public internet. Use a private network, firewall allowlist, TLS, and managed secrets.
- Self-hosted backups on the same VM are not disaster recovery. Copy encrypted backups off-host and test restoration periodically.
- The Streamlit workspace, continuity, and memory files remain SQLite on the web volume; scale the web app only after those stores are migrated to shared transactional storage.
