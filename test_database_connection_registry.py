import inspect
import json
import socket

import pytest
from sqlalchemy import create_engine, text

from database_connection_registry import (
    DatabaseConnectionDenied,
    DatabaseConnectionRegistry,
    inspect_database_schema,
    query_sql_database,
)


def _postgres_env(*, host="db.example.test", ip="93.184.216.34", allow_private=False):
    config = {
        "analytics": {
            "url_env": "GEOLINK_TEST_ANALYTICS_URL",
            "allowed_hosts": [host],
            "allow_private_network": allow_private,
        }
    }
    return {
        "GEOLINK_DATABASE_CONNECTIONS_JSON": json.dumps(config),
        "GEOLINK_TEST_ANALYTICS_URL": (
            f"postgresql+psycopg://geolink:top-secret@{host}:5432/analytics"
        ),
    }, ip


def _dns(ip):
    def resolve(host, port, type=socket.SOCK_STREAM):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]
    return resolve


def test_postgresql_connection_is_server_resolved_allowlisted_and_ip_pinned():
    env, ip = _postgres_env()
    registry = DatabaseConnectionRegistry(env, dns_resolver=_dns(ip))
    url = registry.resolve_url("analytics")

    assert url.host == "db.example.test"
    assert url.query["hostaddr"] == ip
    assert url.query["sslmode"] == "verify-full"
    assert url.query["connect_timeout"] == "5"
    assert url.query["options"] == "-c statement_timeout=5000"
    assert url.password == "top-secret"


def test_postgresql_connection_rejects_unlisted_hosts_and_private_dns_by_default():
    env, _ = _postgres_env(host="approved.example.test", ip="10.10.0.5")
    env["GEOLINK_TEST_ANALYTICS_URL"] = (
        "postgresql+psycopg://geolink:secret@unlisted.example.test:5432/analytics"
    )
    registry = DatabaseConnectionRegistry(env, dns_resolver=_dns("10.10.0.5"))
    with pytest.raises(DatabaseConnectionDenied, match="allowlist"):
        registry.resolve_url("analytics")

    env, _ = _postgres_env(ip="10.10.0.5")
    registry = DatabaseConnectionRegistry(env, dns_resolver=_dns("10.10.0.5"))
    with pytest.raises(DatabaseConnectionDenied, match="private"):
        registry.resolve_url("analytics")


def test_private_database_requires_explicit_server_side_opt_in():
    env, _ = _postgres_env(ip="10.10.0.5", allow_private=True)
    registry = DatabaseConnectionRegistry(env, dns_resolver=_dns("10.10.0.5"))
    assert registry.resolve_url("analytics").query["hostaddr"] == "10.10.0.5"


@pytest.mark.parametrize("ip", ["127.0.0.1", "169.254.169.254", "0.0.0.0", "224.0.0.1"])
def test_postgresql_connection_always_rejects_loopback_link_local_and_special_addresses(ip):
    env, _ = _postgres_env(ip=ip, allow_private=True)
    registry = DatabaseConnectionRegistry(env, dns_resolver=_dns(ip))
    with pytest.raises(DatabaseConnectionDenied):
        registry.resolve_url("analytics")


def test_model_cannot_supply_a_raw_database_url_or_unregistered_connection_id():
    env, ip = _postgres_env()
    registry = DatabaseConnectionRegistry(env, dns_resolver=_dns(ip))
    with pytest.raises(DatabaseConnectionDenied, match="connection_id is invalid"):
        registry.resolve_url("postgresql://user:password@db.example.test/db")
    with pytest.raises(DatabaseConnectionDenied, match="not registered"):
        registry.resolve_url("unregistered")


def test_registry_rejects_direct_url_fields_and_malformed_configuration():
    env, ip = _postgres_env()
    config = {"analytics": {"url": env["GEOLINK_TEST_ANALYTICS_URL"]}}
    env["GEOLINK_DATABASE_CONNECTIONS_JSON"] = json.dumps(config)
    with pytest.raises(DatabaseConnectionDenied, match="invalid schema"):
        DatabaseConnectionRegistry(env, dns_resolver=_dns(ip)).resolve_url("analytics")


def test_sqlite_connection_is_confined_to_configured_path_and_read_only(tmp_path, monkeypatch):
    db_path = tmp_path / "approved.db"
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE records (id INTEGER PRIMARY KEY, value TEXT)"))
        connection.execute(text("INSERT INTO records(value) VALUES ('alpha'), ('beta')"))
    engine.dispose()

    config = {
        "local_ledger": {
            "url_env": "GEOLINK_LOCAL_LEDGER_URL",
            "allowed_paths": [str(tmp_path)],
        }
    }
    monkeypatch.setenv("GEOLINK_DATABASE_CONNECTIONS_JSON", json.dumps(config))
    monkeypatch.setenv("GEOLINK_LOCAL_LEDGER_URL", f"sqlite:///{db_path}")

    result = query_sql_database("local_ledger", "SELECT id, value FROM records ORDER BY id")
    assert result["ok"] is True
    assert result["row_count"] == 2
    assert result["rows"][0]["value"] == "alpha"

    denied = query_sql_database("local_ledger", "INSERT INTO records(value) VALUES ('no')")
    assert denied["ok"] is False
    assert "denied" in denied["error"]

    semicolon = query_sql_database(
        "local_ledger", "SELECT id FROM records; DELETE FROM records"
    )
    assert semicolon["ok"] is False


def test_sqlite_path_outside_allowlist_is_rejected(tmp_path):
    db_path = tmp_path / "outside.db"
    engine = create_engine(f"sqlite:///{db_path}")
    engine.dispose()
    config = {
        "outside": {
            "url_env": "GEOLINK_OUTSIDE_DB_URL",
            "allowed_paths": [str(tmp_path / "approved")],
        }
    }
    env = {
        "GEOLINK_DATABASE_CONNECTIONS_JSON": json.dumps(config),
        "GEOLINK_OUTSIDE_DB_URL": f"sqlite:///{db_path}",
    }
    with pytest.raises(DatabaseConnectionDenied, match="path allowlist"):
        DatabaseConnectionRegistry(env).resolve_url("outside")


def test_schema_inspection_uses_only_registered_connection_ids(tmp_path, monkeypatch):
    db_path = tmp_path / "schema.db"
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE safe_table (id INTEGER PRIMARY KEY)"))
    engine.dispose()

    monkeypatch.setenv("GEOLINK_DATABASE_CONNECTIONS_JSON", json.dumps({
        "schema": {
            "url_env": "GEOLINK_SCHEMA_DB_URL",
            "allowed_paths": [str(tmp_path)],
        }
    }))
    monkeypatch.setenv("GEOLINK_SCHEMA_DB_URL", f"sqlite:///{db_path}")

    result = inspect_database_schema("schema")
    assert result["ok"] is True
    assert "safe_table" in result["tables"]
    assert list(inspect.signature(inspect_database_schema).parameters) == ["connection_id"]



def test_postgresql_connection_rejects_tls_downgrade():
    env, ip = _postgres_env()
    env["GEOLINK_TEST_ANALYTICS_URL"] += "?sslmode=require"
    registry = DatabaseConnectionRegistry(env, dns_resolver=_dns(ip))
    with pytest.raises(DatabaseConnectionDenied, match="require TLS certificate"):
        registry.resolve_url("analytics")



def test_connection_discovery_returns_only_opaque_ids_and_safe_metadata():
    from database_connection_registry import list_database_connections

    env = {
        "GEOLINK_DATABASE_CONNECTIONS_JSON": json.dumps({
            "analytics": {
                "url_env": "GEOLINK_ANALYTICS_URL",
                "allowed_hosts": ["db.example.test"],
                "allow_private_network": True,
            },
            "local_ledger": {
                "url_env": "GEOLINK_LEDGER_URL",
                "allowed_paths": ["/var/lib/geolink"],
            },
        }),
        "GEOLINK_ANALYTICS_URL": "postgresql+psycopg://user:password@db.example.test:5432/analytics",
        "GEOLINK_LEDGER_URL": "sqlite:////var/lib/geolink/ledger.sqlite",
    }
    # The listing does not need to connect to PostgreSQL or disclose its host/URL.
    from database_connection_registry import DatabaseConnectionRegistry
    result = DatabaseConnectionRegistry(env).list_connections()

    assert result == [
        {"connection_id": "analytics", "dialect": "postgresql", "access": "read_only"},
        {"connection_id": "local_ledger", "dialect": "sqlite", "access": "read_only"},
    ]
    assert "password" not in str(result)
    assert "db.example.test" not in str(result)
