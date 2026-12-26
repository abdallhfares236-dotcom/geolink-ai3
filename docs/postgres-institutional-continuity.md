# PostgreSQL institutional continuity

The institutional strategy register and work-event ledger can use a shared PostgreSQL database so independent web and worker processes observe the same strategic context.

## Explicit activation

SQLite remains the safe default. To opt into PostgreSQL, first provision the schema and then set:

- \`GEOLINK_CONTINUITY_BACKEND=postgresql\`
- \`GEOLINK_DATABASE_URL=postgresql+psycopg://...\`

Do not place database URLs or credentials in source control. Use the deployment secret store.

## Apply the migration

From the repository root, with the database URL supplied through the environment:

\`\`\`bash
python -m scripts.apply_institutional_continuity_migration
\`\`\`

The migration is idempotent and records version \`20261226_institutional_continuity\` in \`geolink_schema_migrations\`.

## Runtime guarantees

- The runtime adapter performs a read-only schema preflight and DML only.
- Runtime startup never creates or alters PostgreSQL tables.
- If PostgreSQL is explicitly selected and the schema is missing, startup fails closed with a migration instruction.
- Baseline strategy rows are inserted with \`ON CONFLICT DO NOTHING\`; existing decisions are not overwritten.
- Verified GitHub Actions evidence must match both the repository/run URL and the repository@commit reference.
- Institutional context is wrapped as untrusted reference data and does not grant permissions to agents.

## CI

The PostgreSQL integration test applies the migration to the isolated CI PostgreSQL service, then verifies that a second store instance sees data written by the first. This demonstrates shared-database visibility across independent connections, not production deployment or permanent 24/7 operation.
