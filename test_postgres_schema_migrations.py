"""Integration tests for advisory-lock serialized PostgreSQL schema migrations."""
import os
import threading
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from postgres_schema_migrations import Migration, MigrationError, PostgreSQLMigrationRunner


@pytest.fixture
def migration_runners():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    schema = "geolink_migration_test_" + uuid.uuid4().hex[:10]
    parsed = make_url(url)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    admin = create_engine(parsed, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped_url = parsed.set(query=query).render_as_string(hide_password=False)
    runner_a = PostgreSQLMigrationRunner(scoped_url, namespace="geolink")
    runner_b = PostgreSQLMigrationRunner(scoped_url, namespace="geolink")
    try:
        yield runner_a, runner_b
    finally:
        runner_a.close()
        runner_b.close()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def sample_migrations():
    return (
        Migration(1, "create_alpha", ("CREATE TABLE alpha (id INTEGER PRIMARY KEY)",)),
        Migration(2, "create_beta", ("CREATE TABLE beta (id INTEGER PRIMARY KEY)",)),
    )


def test_migrations_apply_in_order_and_are_idempotent(migration_runners):
    runner, _ = migration_runners
    first = runner.apply(sample_migrations())
    second = runner.apply(sample_migrations())
    assert first == {"namespace": "geolink", "applied_versions": [1, 2], "current_version": 2}
    assert second == {"namespace": "geolink", "applied_versions": [], "current_version": 2}
    assert runner.status()["current_version"] == 2


def test_migration_checksum_drift_fails_closed(migration_runners):
    runner, _ = migration_runners
    runner.apply(sample_migrations())
    changed = (
        Migration(1, "create_alpha", ("CREATE TABLE alpha (id BIGINT PRIMARY KEY)",)),
        Migration(2, "create_beta", ("CREATE TABLE beta (id INTEGER PRIMARY KEY)",)),
    )
    with pytest.raises(MigrationError, match="drift"):
        runner.apply(changed)


def test_migration_failure_rolls_back_ddl_and_history(migration_runners):
    runner, _ = migration_runners
    broken = (Migration(1, "broken", (
        "CREATE TABLE should_rollback (id INTEGER PRIMARY KEY)",
        "THIS IS NOT VALID SQL",
    )),)
    with pytest.raises(Exception):
        runner.apply(broken)
    status = runner.status()
    assert status["current_version"] == 0
    with runner.engine.connect() as conn:
        exists = conn.execute(text("SELECT to_regclass('should_rollback')")).scalar_one()
    assert exists is None


def test_concurrent_migration_attempts_apply_each_version_once(migration_runners):
    runner_a, runner_b = migration_runners
    barrier = threading.Barrier(2)
    results, errors = [], []

    def apply(runner):
        try:
            barrier.wait()
            results.append(runner.apply(sample_migrations()))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=apply, args=(runner_a,)),
               threading.Thread(target=apply, args=(runner_b,))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert sorted(len(item["applied_versions"]) for item in results) == [0, 2]
    assert runner_a.status()["current_version"] == 2


def test_migrations_reject_gaps_and_unsafe_names():
    with pytest.raises(ValueError, match="contiguous"):
        PostgreSQLMigrationRunner._validate((Migration(2, "later", ("SELECT 1",)),))
    with pytest.raises(ValueError, match="names"):
        PostgreSQLMigrationRunner._validate((Migration(1, "Not Safe", ("SELECT 1",)),))



def test_migration_runner_does_not_dispose_an_injected_shared_engine(migration_runners):
    runner, _ = migration_runners
    shared_engine = runner.engine
    url = shared_engine.url.render_as_string(hide_password=False)
    secondary = PostgreSQLMigrationRunner(url, namespace="geolink", engine=shared_engine)
    secondary.close()
    with shared_engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar_one() == 1


def test_migration_namespace_rejects_unquoted_identifier_characters():
    with pytest.raises(ValueError, match="namespace"):
        PostgreSQLMigrationRunner("postgresql://example.invalid/db", namespace="geo-link")
