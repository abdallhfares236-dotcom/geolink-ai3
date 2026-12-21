"""Server-configured, read-only database connections for GeoLink tools.

Model/tool arguments contain an opaque connection_id, never a database URL.
Connection URLs are loaded only from named server environment variables.
"""
from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import json
import os
import re
import socket
from pathlib import Path
from typing import Any, Callable, Mapping

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine, URL, make_url


_CONNECTION_ID = re.compile(r"^[a-z][a-z0-9_.-]{1,63}$")
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{1,127}$")
_MAX_CONFIG_BYTES = 16 * 1024
_MAX_QUERY_BYTES = 64 * 1024
_FORBIDDEN_SQL = re.compile(
    r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|REPLACE|ATTACH|DETACH|"
    r"VACUUM|PRAGMA|COPY|CALL|DO|GRANT|REVOKE|SET|RESET|EXECUTE|PREPARE|MERGE)\b",
    re.IGNORECASE,
)


class DatabaseConnectionDenied(PermissionError):
    """A database connection or query failed a server-side policy check."""


@dataclass(frozen=True)
class DatabaseBinding:
    connection_id: str
    url_env: str
    allowed_hosts: tuple[str, ...]
    allow_private_network: bool
    allowed_paths: tuple[Path, ...]


class DatabaseConnectionRegistry:
    """Resolve model-visible connection IDs to deployment-owned read-only URLs."""

    def __init__(
        self,
        environ: Mapping[str, str] | None = None,
        *,
        dns_resolver: Callable[..., Any] | None = None,
        engine_factory: Callable[..., Engine] | None = None,
    ) -> None:
        self.environ = os.environ if environ is None else environ
        self.dns_resolver = dns_resolver or socket.getaddrinfo
        self.engine_factory = engine_factory or create_engine

    @staticmethod
    def _validate_connection_id(connection_id: str) -> str:
        if not isinstance(connection_id, str) or not _CONNECTION_ID.fullmatch(connection_id.strip()):
            raise DatabaseConnectionDenied("connection_id is invalid")
        return connection_id.strip()

    def _bindings(self) -> dict[str, DatabaseBinding]:
        raw = str(self.environ.get("GEOLINK_DATABASE_CONNECTIONS_JSON", "")).strip()
        if not raw:
            raise DatabaseConnectionDenied("no server-configured database connections are available")
        if len(raw.encode("utf-8")) > _MAX_CONFIG_BYTES:
            raise DatabaseConnectionDenied("database connection registry exceeds its size limit")
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            raise DatabaseConnectionDenied("database connection registry is invalid JSON") from None
        if not isinstance(payload, dict) or len(payload) > 50:
            raise DatabaseConnectionDenied("database connection registry must be an object with at most 50 entries")

        result: dict[str, DatabaseBinding] = {}
        allowed_fields = {"url_env", "allowed_hosts", "allow_private_network", "allowed_paths"}
        for connection_id, item in payload.items():
            if not isinstance(connection_id, str) or not _CONNECTION_ID.fullmatch(connection_id):
                raise DatabaseConnectionDenied("database registry contains an invalid connection ID")
            if not isinstance(item, dict) or set(item) - allowed_fields:
                raise DatabaseConnectionDenied("database registry entry has an invalid schema")
            url_env = item.get("url_env")
            if not isinstance(url_env, str) or not _ENV_NAME.fullmatch(url_env):
                raise DatabaseConnectionDenied("database registry entry must reference a server environment variable")

            hosts = item.get("allowed_hosts", [])
            if not isinstance(hosts, list) or any(not isinstance(host, str) or not host.strip() for host in hosts):
                raise DatabaseConnectionDenied("allowed_hosts must be a list of hostnames")
            normalized_hosts: list[str] = []
            for host in hosts:
                clean = host.strip().lower().rstrip(".")
                try:
                    ipaddress.ip_address(clean)
                except ValueError:
                    pass
                else:
                    raise DatabaseConnectionDenied("database host allowlists must contain DNS names, not IP literals")
                if clean.startswith("*.") or "/" in clean or ":" in clean:
                    raise DatabaseConnectionDenied("wildcard and network database host entries are not supported")
                normalized_hosts.append(clean)

            allow_private = item.get("allow_private_network", False)
            if not isinstance(allow_private, bool):
                raise DatabaseConnectionDenied("allow_private_network must be a boolean")

            raw_paths = item.get("allowed_paths", [])
            if not isinstance(raw_paths, list) or any(not isinstance(path, str) or not path.strip() for path in raw_paths):
                raise DatabaseConnectionDenied("allowed_paths must be a list of absolute paths")
            paths: list[Path] = []
            for raw_path in raw_paths:
                path = Path(raw_path).expanduser()
                if not path.is_absolute():
                    raise DatabaseConnectionDenied("SQLite allowed_paths must be absolute")
                paths.append(path.resolve())

            result[connection_id] = DatabaseBinding(
                connection_id=connection_id,
                url_env=url_env,
                allowed_hosts=tuple(sorted(set(normalized_hosts))),
                allow_private_network=allow_private,
                allowed_paths=tuple(paths),
            )
        return result

    def _resolve_postgresql_url(self, binding: DatabaseBinding, raw_url: str) -> URL:
        try:
            url = make_url(raw_url)
        except Exception:
            raise DatabaseConnectionDenied("configured PostgreSQL URL is invalid") from None
        if url.get_backend_name() != "postgresql":
            raise DatabaseConnectionDenied("only PostgreSQL and SQLite connections are currently supported")
        host = (url.host or "").lower().rstrip(".")
        if not host or host not in binding.allowed_hosts:
            raise DatabaseConnectionDenied("database hostname is not in the exact server allowlist")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise DatabaseConnectionDenied("database hostname must be an allowlisted DNS name")

        port = int(url.port or 5432)
        try:
            infos = self.dns_resolver(host, port, type=socket.SOCK_STREAM)
            addresses = sorted({str(item[4][0]) for item in infos})
        except Exception:
            raise DatabaseConnectionDenied("database hostname could not be safely resolved") from None
        if not addresses:
            raise DatabaseConnectionDenied("database hostname returned no addresses")

        parsed_addresses = []
        for address in addresses:
            try:
                ip = ipaddress.ip_address(address)
            except ValueError:
                raise DatabaseConnectionDenied("database DNS returned an invalid address") from None
            if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
                raise DatabaseConnectionDenied("database DNS resolved to a prohibited address")
            if not ip.is_global and not (binding.allow_private_network and ip.is_private):
                raise DatabaseConnectionDenied("private database addresses require explicit server authorization")
            parsed_addresses.append(ip)

        # Pin the driver connection to one address returned by the validated DNS
        # lookup while preserving the hostname for TLS certificate verification.
        query = dict(url.query)
        sslmode = str(query.get("sslmode", "verify-full")).lower()
        if sslmode != "verify-full":
            raise DatabaseConnectionDenied("PostgreSQL connections require TLS certificate and hostname verification")
        query["sslmode"] = "verify-full"
        query["hostaddr"] = str(parsed_addresses[0])
        query["connect_timeout"] = "5"
        query["options"] = "-c statement_timeout=5000"
        return url.set(query=query)

    @staticmethod
    def _resolve_sqlite_url(binding: DatabaseBinding, raw_url: str) -> URL:
        try:
            url = make_url(raw_url)
        except Exception:
            raise DatabaseConnectionDenied("configured SQLite URL is invalid") from None
        if url.get_backend_name() != "sqlite":
            raise DatabaseConnectionDenied("only PostgreSQL and SQLite connections are currently supported")
        database = url.database
        if not database or database == ":memory:":
            raise DatabaseConnectionDenied("SQLite connections must point to an approved persistent file")
        path = Path(database).expanduser()
        if not path.is_absolute():
            raise DatabaseConnectionDenied("SQLite database path must be absolute")
        resolved = path.resolve()
        if not binding.allowed_paths or not any(
            resolved == root or root in resolved.parents for root in binding.allowed_paths
        ):
            raise DatabaseConnectionDenied("SQLite database path is outside the configured path allowlist")
        if not resolved.is_file():
            raise DatabaseConnectionDenied("configured SQLite database file does not exist")
        return URL.create(
            drivername="sqlite+pysqlite",
            database=f"file:{resolved}",
            query={"mode": "ro", "uri": "true"},
        )

    def list_connections(self) -> list[dict[str, str]]:
        """Return safe metadata for configured IDs; never return URLs, hosts, or credentials."""
        items: list[dict[str, str]] = []
        for connection_id, binding in sorted(self._bindings().items()):
            raw_url = str(self.environ.get(binding.url_env, "")).strip()
            if not raw_url:
                continue
            try:
                dialect = make_url(raw_url).get_backend_name()
            except Exception:
                continue
            if dialect in {"postgresql", "sqlite"}:
                items.append({
                    "connection_id": connection_id,
                    "dialect": dialect,
                    "access": "read_only",
                })
        return items

    def resolve_url(self, connection_id: str) -> URL:
        clean_id = self._validate_connection_id(connection_id)
        binding = self._bindings().get(clean_id)
        if binding is None:
            raise DatabaseConnectionDenied("database connection ID is not registered")
        raw_url = str(self.environ.get(binding.url_env, "")).strip()
        if not raw_url:
            raise DatabaseConnectionDenied("registered database connection is not configured on the server")
        try:
            backend = make_url(raw_url).get_backend_name()
        except Exception:
            raise DatabaseConnectionDenied("configured database URL is invalid") from None
        if backend == "postgresql":
            return self._resolve_postgresql_url(binding, raw_url)
        if backend == "sqlite":
            return self._resolve_sqlite_url(binding, raw_url)
        raise DatabaseConnectionDenied("database dialect is not supported by the guarded connector")

    def create_engine(self, connection_id: str) -> Engine:
        """Create a short-lived engine from a trusted server-side binding."""
        return self.engine_factory(self.resolve_url(connection_id), pool_pre_ping=True, future=True)


def _prepare_read_only(connection: Any, dialect_name: str) -> None:
    if dialect_name == "postgresql":
        connection.exec_driver_sql("SET TRANSACTION READ ONLY")
        connection.exec_driver_sql("SET LOCAL statement_timeout = '5000ms'")
    elif dialect_name == "sqlite":
        connection.exec_driver_sql("PRAGMA query_only = ON")
        connection.exec_driver_sql("PRAGMA busy_timeout = 5000")
    else:
        raise DatabaseConnectionDenied("database dialect has no enforced read-only adapter")


def _validate_read_query(sql_query: str) -> str:
    if not isinstance(sql_query, str) or not sql_query.strip():
        raise DatabaseConnectionDenied("SQL query must be a non-empty string")
    clean = sql_query.strip()
    if len(clean.encode("utf-8")) > _MAX_QUERY_BYTES:
        raise DatabaseConnectionDenied("SQL query exceeds the configured size limit")
    if ";" in clean or "--" in clean or "/*" in clean or "*/" in clean:
        raise DatabaseConnectionDenied("SQL comments and multiple statements are not supported")
    if not re.match(r"^(SELECT|WITH)\b", clean, re.IGNORECASE):
        raise DatabaseConnectionDenied("only a single SELECT or read-only WITH query is allowed")
    if _FORBIDDEN_SQL.search(clean) or re.search(r"\bFOR\s+(?:UPDATE|SHARE)\b", clean, re.IGNORECASE):
        raise DatabaseConnectionDenied("SQL query contains a prohibited operation")
    return clean



def list_database_connections() -> dict[str, Any]:
    """List server-configured database connection IDs without revealing URLs or hosts."""
    try:
        return {"ok": True, "connections": DatabaseConnectionRegistry().list_connections()}
    except Exception as exc:
        return {"ok": False, "error": f"database connection listing denied or failed ({type(exc).__name__})"}

def inspect_database_schema(connection_id: str) -> dict[str, Any]:
    """Inspect an explicitly registered database by opaque connection ID only."""
    engine = None
    try:
        registry = DatabaseConnectionRegistry()
        engine = registry.create_engine(connection_id)
        with engine.begin() as connection:
            _prepare_read_only(connection, engine.dialect.name)
            inspector = inspect(connection)
            tables_info: dict[str, list[dict[str, str]]] = {}
            for table_name in inspector.get_table_names():
                tables_info[str(table_name)] = [
                    {"name": str(column.get("name", "")), "type": str(column.get("type", ""))}
                    for column in inspector.get_columns(table_name)
                ]
        return {"ok": True, "connection_id": connection_id, "table_count": len(tables_info), "tables": tables_info}
    except Exception as exc:
        return {"ok": False, "error": f"database inspection denied or failed ({type(exc).__name__})"}
    finally:
        if engine is not None:
            engine.dispose()


def query_sql_database(connection_id: str, sql_query: str, max_rows: int = 100) -> dict[str, Any]:
    """Run one bounded read-only query against a server-registered connection ID."""
    engine = None
    try:
        clean_sql = _validate_read_query(sql_query)
        if isinstance(max_rows, bool) or not isinstance(max_rows, int):
            raise DatabaseConnectionDenied("max_rows must be an integer")
        safe_limit = max(1, min(max_rows, 500))
        registry = DatabaseConnectionRegistry()
        engine = registry.create_engine(connection_id)
        with engine.begin() as connection:
            _prepare_read_only(connection, engine.dialect.name)
            result = connection.execute(text(clean_sql))
            columns = list(result.keys())
            rows = [dict(zip(columns, row)) for row in result.fetchmany(safe_limit)]
        return {
            "ok": True,
            "connection_id": connection_id,
            "row_count": len(rows),
            "columns": columns,
            "rows": rows,
        }
    except Exception as exc:
        return {"ok": False, "error": f"database query denied or failed ({type(exc).__name__})"}
    finally:
        if engine is not None:
            engine.dispose()
