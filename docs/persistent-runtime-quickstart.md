# Persistent self-hosted GeoLink runtime

This Compose stack provides a persistent, restartable **single-host** runtime. `compose.yaml` is the recommended PostgreSQL profile. The older `docker-compose.yml` remains a single-host SQLite compatibility profile; it binds the web port to loopback and is not the shared PostgreSQL deployment path.

- PostgreSQL is the shared durable task queue and planner store.
- The web app, continuous planner, and worker are separate restartable processes.
- PostgreSQL backups are written daily, verified with `pg_restore --list`, checksummed, and retained locally for 14 days.
- A one-shot PostgreSQL schema-init service explicitly bootstraps the task-queue schema before the web, planner, and worker processes start.
- Planner and worker containers use module-specific process liveness probes instead of inheriting the Streamlit web healthcheck.
- The starter worker is explicitly mock-only and performs no external model inference.

## Start

Requirements: Docker Engine with the Compose v2 plugin, a Linux host/VM that remains powered on, and enough disk space for PostgreSQL and backups.

```bash
cp .env.example .env
# Replace the password with a URL-safe random value:
openssl rand -hex 32
# Put the generated value in .env as GEOLINK_POSTGRES_PASSWORD.
docker compose config --quiet
docker compose up -d --build
docker compose ps
```

The web app binds to `127.0.0.1:8501` by default. Use a TLS reverse proxy for remote access; do not expose the Streamlit port or PostgreSQL directly to the public internet. The PostgreSQL service has no published host port.

On first startup, `postgres-schema-init` waits for PostgreSQL health and runs the explicit, idempotent `scripts.initialize_postgres_task_queue_schema --confirm-schema-migration` command. The web, planner, and worker services wait for that one-shot job to finish successfully. This bootstraps only the core task-queue schema; it does not apply unrelated operator migrations (for example worker presence, provider approvals, executive management, or the institutional learning ledger). For an existing database, take and verify a backup, review pending migrations, and apply each required migration separately with an authorized schema-owner role during a controlled maintenance window. Runtime constructors remain read-only.

## Submit and inspect a durable goal

```bash
docker compose exec planner python -m cloud_planner_service create-goal \
  --goal-id research_report_01 \
  --objective "Prepare a verified research report" \
  --step "Collect and organize source material" \
  --step "Analyze evidence and identify gaps" \
  --step "Write and verify the report"

docker compose exec planner python -m cloud_planner_service status
```

The planner persists the goal and its ordered steps in PostgreSQL. The worker polls the same database and uses queue leases, ownership tokens, and retry handling. Planner/worker healthchecks confirm that the intended Python module process is alive; they are liveness probes, not proof that every task is completing or that external providers are healthy. Docker's `restart: unless-stopped` restarts the processes after a crash or host reboot (provided Docker is enabled at boot).

Scale mock workers on this isolated sandbox database with:

```bash
docker compose up -d --scale worker=3
```

Each worker receives a hostname-suffixed identity. The queue's lease/fencing protocol coordinates concurrent claims.

## Critical execution boundary

The included worker uses `GEOLINK_WORKER_PROVIDER=mock` and explicitly sets
`GEOLINK_ALLOW_MOCK_CLOUD_TASKS=true`. This is **only for a dedicated isolated
sandbox database created by this Compose stack**. It verifies orchestration,
durability, recovery, and queue plumbing; it does not perform real research,
external API actions, or model inference. Never point this mock worker at a
production/shared queue.

The free-only OpenRouter worker is a separate, opt-in path. Its existing GitHub
Actions workflow requires the explicit repository variable
`GEOLINK_ENABLE_FREE_MODEL_WORKER=true`, `GEOLINK_DATABASE_URL`,
`OPENROUTER_API_KEY`, and a valid task-scoped approval for the exact task and
model. Do not enable it until queue contents, model selection, and approvals have
been reviewed. Paid model execution is not enabled by this stack.

## Backups and restore rehearsal

Backups are stored in the Docker volume `geolink_postgres_backups`. List them:

```bash
docker compose exec postgres-backup ls -lh /backups
```

Rehearse a restore without overwriting the source database:

```bash
docker compose exec postgres-backup \
  bash /usr/local/bin/postgres_restore_rehearsal.sh /backups/geolink-YYYYMMDDTHHMMSSZ.dump
```

For disaster recovery, copy encrypted backups off-host. A backup volume on the same VM is not protection against VM or disk loss. Test restore periodically.

## Operational limits

- This is a persistent single-host deployment template, not a hosted service provisioned by this repository change.
- 24/7 availability depends on the host, network, disk, Docker daemon, PostgreSQL health, and operator maintenance.
- This does not provide high availability, multi-region failover, or exactly-once external side effects.
- Workspace and some institutional memory stores remain local persistent volumes; do not horizontally scale the web app until those stores are migrated to shared storage.
- No production database is migrated, no provider key is configured, and no external model is invoked by this starter stack.

## Start automatically at host boot (systemd)

After validating the stack and configuring `.env`, run the installer from the repository directory:

```bash
sudo bash scripts/install_systemd_service.sh
systemctl status geolink-ai3.service
```

The installer validates Compose configuration, requires an absolute safe install path, resolves the Docker executable, and then installs a systemd unit. The unit starts the stack after Docker and network-online, and Docker restart policies recover individual containers. The installer is not run by CI and does not provision a host.
