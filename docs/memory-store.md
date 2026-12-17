# GeoLink institutional memory store

## Default backend

`GeoLinkMemoryStore()` uses a file-backed SQLite database by default:

- Default path: `data/platform_memory.sqlite3`
- Override: `GEOLINK_MEMORY_DB=/absolute/or/relative/path.sqlite3`
- Journal: SQLite WAL
- Writes: explicit transactions with `BEGIN IMMEDIATE`
- Concurrency: optimistic snapshot versions; a stale writer receives
  `ConcurrentMemoryUpdateError` rather than silently overwriting newer state.

The JSON adapter remains available for compatibility by passing `local_path`
without `database_path`. If both are passed, SQLite is the active backend and
the JSON file is considered a one-time migration source.

## Migration and corruption handling

When a SQLite database has no state row and the legacy JSON file exists, the
store imports and normalizes that snapshot once. The original JSON file is not
deleted or rewritten by migration.

Unreadable legacy JSON or an invalid SQLite payload raises
`MemoryStoreCorruptionError`. The store does not silently return an empty state
that could later overwrite recoverable data.

## Remote synchronization

Remote GitHub reads and writes are explicit opt-ins:

- `load(prefer_remote=True)` explicitly prefers the remote snapshot.
- `save(state, sync_github=True)` explicitly requests remote synchronization.
- The default for both is local-only.
- `sync_training_log` and `record_orchestration_run` also default to
  `sync_github=False`.

The SQLite storage version is metadata and is not serialized into the remote
JSON document. API keys, prompts, and arbitrary model payloads must not be
stored in memory records.

## Docker persistence

Docker Compose sets:

```yaml
GEOLINK_MEMORY_DB: /app/data/platform_memory.sqlite3
```

The path is inside the named `geolink_data` volume, which is mounted by the
web service and worker service. Do not run `docker compose down -v` unless
permanent deletion of application state is intended. Back up the volume before
upgrading or migrating the database.

## GitHub Actions continuity bridge

The guarded Cloud Evolution workflow restores the most recent memory artifact
for the current ref and uploads the updated SQLite file and JSON report after
each run. Artifacts are retained for 30 days. Scheduled runs do not call model
APIs; manual model calls require explicit workflow input and may incur provider
charges.

Artifacts provide bounded workflow continuity, not a production database
guarantee. A long-running deployment should use a persistent host volume or a
managed database. SQLite is a single-host store; multiple application hosts
should move to PostgreSQL or another transactional shared database before
concurrent distributed writes are enabled.
