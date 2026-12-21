# Registered read-only database connectors

GeoLink's model-visible database tools accept an opaque `connection_id`, never a
connection URL. Credentials and database URLs remain in server configuration.

## Configure a PostgreSQL connection

Set a server environment variable containing the URL (or bind it through the
deployment's secret manager):

```bash
GEOLINK_ANALYTICS_DATABASE_URL='postgresql+psycopg://geolink_reader:REDACTED@analytics-db.internal:5432/analytics'
```

Then register only the variable name and the exact DNS hostname in the registry:

```bash
GEOLINK_DATABASE_CONNECTIONS_JSON='{
  "analytics": {
    "url_env": "GEOLINK_ANALYTICS_DATABASE_URL",
    "allowed_hosts": ["analytics-db.internal"],
    "allow_private_network": true
  }
}'
```

The URL itself must not be placed in `GEOLINK_DATABASE_CONNECTIONS_JSON`,
chat messages, tool arguments, source control, or logs. Private network access
requires explicit `allow_private_network: true` and an exact host allowlist.
Loopback, link-local, metadata, multicast, reserved, and unspecified addresses
are always denied. DNS is resolved and one validated address is pinned into the
PostgreSQL connection parameters. TLS certificate and hostname verification are mandatory; the default is
`sslmode=verify-full`. Configure the appropriate CA for private database hosts.

## Configure a SQLite file

SQLite is read-only and must be inside an explicitly configured absolute path:

```bash
GEOLINK_LOCAL_LEDGER_URL='sqlite:////app/data/ledger.sqlite'
GEOLINK_DATABASE_CONNECTIONS_JSON='{
  "local_ledger": {
    "url_env": "GEOLINK_LOCAL_LEDGER_URL",
    "allowed_paths": ["/app/data"]
  }
}'
```

The connector reopens SQLite with `mode=ro` and enables `PRAGMA query_only`.
A file outside the allowed path is rejected.

## Model-visible tools

- `list_database_connections()` returns only configured opaque IDs, dialects, and read-only status; it never reveals URLs, hosts, or credentials.
- `inspect_database_schema(connection_id)`
- `query_sql_database(connection_id, sql_query, max_rows=100)`

The model never receives a raw database URL or password. Only registered IDs are
accepted. The query tool permits one bounded `SELECT` or read-only `WITH`
statement, rejects comments and multiple statements, caps rows at 500, and uses
read-only transactions for PostgreSQL or read-only SQLite mode. PostgreSQL
queries have a five-second statement timeout.

## Supported dialects and limits

This initial guarded adapter supports PostgreSQL and SQLite. MySQL, MariaDB,
SQL Server, Oracle, and other SQLAlchemy dialects require dedicated read-only
transaction and network-policy adapters before they can be enabled. Do not add
an unreviewed dialect by merely accepting its URL scheme.

Use a dedicated least-privilege database role with SELECT-only grants. Read-only
transactions are defense in depth, not a substitute for database permissions.
For remote hosts, also enforce outbound network policies and firewall rules.
No database connections are available until a server operator configures the
registry and corresponding environment variables.
