"""Integration tests for verified, non-destructive planning-state migration."""
import os
import hashlib
import json
import sqlite3
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from postgres_institutional_state import (
    InstitutionalStateConflict,
    PostgreSQLInstitutionalStateStore,
)
from sqlite_planning_state_migration import SQLitePlanningStateMigrator


@pytest.fixture
def source_db(tmp_path):
    path = tmp_path / "planning.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE geolink_goals (
            goal_id TEXT PRIMARY KEY, objective TEXT NOT NULL, team_id TEXT NOT NULL,
            active_revision INTEGER NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL
        );
        CREATE TABLE geolink_plan_revisions (
            goal_id TEXT NOT NULL, revision INTEGER NOT NULL, run_id TEXT NOT NULL,
            plan_json TEXT NOT NULL, status TEXT NOT NULL, created_at REAL NOT NULL,
            PRIMARY KEY(goal_id,revision), UNIQUE(run_id)
        );
        CREATE TABLE geolink_plan_jobs (
            goal_id TEXT NOT NULL, revision INTEGER NOT NULL, step_id TEXT NOT NULL,
            job_id TEXT NOT NULL, created_at REAL NOT NULL,
            PRIMARY KEY(goal_id,revision,step_id)
        );
        CREATE TABLE geolink_plan_completed (
            goal_id TEXT NOT NULL, revision INTEGER NOT NULL, step_id TEXT NOT NULL,
            source_revision INTEGER NOT NULL, PRIMARY KEY(goal_id,revision,step_id)
        );
        CREATE TABLE geolink_plan_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT, goal_id TEXT NOT NULL,
            revision INTEGER NOT NULL, event_type TEXT NOT NULL,
            detail_json TEXT NOT NULL, created_at REAL NOT NULL
        );
        INSERT INTO geolink_goals VALUES
          ('goal-alpha','Build a safe control plane','team-core',1,1700000000,1700000100);
        INSERT INTO geolink_plan_revisions VALUES
          ('goal-alpha',1,'goal-alpha-r1',
           '{"team_id":"team-core","run_id":"goal-alpha-r1","steps":[]}',
           'queued',1700000000);
        INSERT INTO geolink_plan_jobs VALUES
          ('goal-alpha',1,'step-a','job-a',1700000020);
        INSERT INTO geolink_plan_completed VALUES
          ('goal-alpha',1,'step-zero',1);
        INSERT INTO geolink_plan_events
          (goal_id,revision,event_type,detail_json,created_at)
          VALUES ('goal-alpha',1,'goal_created','{"step_count":0}',1700000000);
    """)
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def pg_store():
    url = os.getenv("GEOLINK_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("GEOLINK_TEST_POSTGRES_URL is not configured")
    parsed = make_url(url)
    if parsed.drivername in {"postgresql", "postgres"}:
        parsed = parsed.set(drivername="postgresql+psycopg")
    admin = create_engine(parsed, future=True)
    schema = "geolink_migration_test_" + uuid.uuid4().hex[:12]
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    query = dict(parsed.query)
    query["options"] = f"-csearch_path={schema}"
    scoped = parsed.set(query=query)
    store = PostgreSQLInstitutionalStateStore(
        scoped.render_as_string(hide_password=False)
    )
    try:
        yield store, admin, schema
    finally:
        store.engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_snapshot_captures_all_five_tables_and_is_repeatable(source_db, pg_store):
    store, _, _ = pg_store
    migrator = SQLitePlanningStateMigrator(str(source_db), store)
    first = migrator.snapshot()
    second = migrator.snapshot()
    assert first["sha256"] == second["sha256"]
    assert first["row_counts"] == {
        "goals": 1, "revisions": 1, "jobs": 1, "completed": 1, "events": 1
    }
    assert migrator.verify(first)


def test_dry_run_does_not_write_to_postgres_or_modify_sqlite(source_db, pg_store):
    store, _, _ = pg_store
    before = source_db.read_bytes()
    migrator = SQLitePlanningStateMigrator(str(source_db), store)
    result = migrator.import_snapshot(migrator.snapshot(), dry_run=True)
    assert result["status"] == "verified"
    assert result["dry_run"] is True
    assert source_db.read_bytes() == before
    with store.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM geolink_control_goals")).scalar_one() == 0


def test_import_is_idempotent_and_preserves_source(source_db, pg_store):
    store, _, _ = pg_store
    migrator = SQLitePlanningStateMigrator(str(source_db), store)
    snapshot = migrator.snapshot()
    before = source_db.read_bytes()
    first = migrator.import_snapshot(snapshot, dry_run=False)
    second = migrator.import_snapshot(snapshot, dry_run=False)
    assert first["inserted"] == {
        "goals": 1, "revisions": 1, "jobs": 1, "completed": 1, "events": 1
    }
    assert second["inserted"] == {
        "goals": 0, "revisions": 0, "jobs": 0, "completed": 0, "events": 0
    }
    assert source_db.read_bytes() == before
    with store.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM geolink_control_goals")).scalar_one() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM geolink_control_plan_jobs")).scalar_one() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM geolink_control_plan_completed")).scalar_one() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM geolink_control_plan_events")).scalar_one() == 1


def test_checksum_detects_snapshot_tampering(source_db, pg_store):
    store, _, _ = pg_store
    migrator = SQLitePlanningStateMigrator(str(source_db), store)
    snapshot = migrator.snapshot()
    snapshot["records"]["goals"][0]["objective"] = "tampered"
    with pytest.raises(ValueError, match="checksum"):
        migrator.import_snapshot(snapshot, dry_run=False)


def test_conflicting_existing_goal_aborts_import_transaction(source_db, pg_store):
    store, _, _ = pg_store
    store.create_goal(
        goal_id="goal-alpha", objective="Different objective", team_id="team-core",
        run_id="other-run", plan={"steps": []}, event_id="preexisting-event",
    )
    migrator = SQLitePlanningStateMigrator(str(source_db), store)
    with pytest.raises(InstitutionalStateConflict, match="goal"):
        migrator.import_snapshot(migrator.snapshot(), dry_run=False)
    with store.engine.connect() as conn:
        assert conn.execute(text(
            "SELECT COUNT(*) FROM geolink_control_plan_revisions WHERE goal_id='goal-alpha'"
        )).scalar_one() == 1


def test_snapshot_rejects_credential_like_fields(source_db, pg_store):
    store, _, _ = pg_store
    conn = sqlite3.connect(source_db)
    conn.execute(
        "UPDATE geolink_plan_revisions SET plan_json=?",
        ('{"steps":[],"nested":{"api_key":"never-export"}}',),
    )
    conn.commit()
    conn.close()
    with pytest.raises(ValueError, match="credential-like"):
        SQLitePlanningStateMigrator(str(source_db), store).snapshot()


def _refresh_snapshot_checksum(snapshot):
    body = {"format_version": snapshot["format_version"], "records": snapshot["records"]}
    encoded = json.dumps(
        body, ensure_ascii=False, allow_nan=False, sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    snapshot["sha256"] = hashlib.sha256(encoded).hexdigest()
    snapshot["byte_length"] = len(encoded)
    return snapshot


def test_verify_rejects_credential_fields_even_with_recomputed_checksum(source_db, pg_store):
    store, _, _ = pg_store
    migrator = SQLitePlanningStateMigrator(str(source_db), store)
    snapshot = migrator.snapshot()
    snapshot["records"]["revisions"][0]["plan"]["api_key"] = "do-not-import"
    _refresh_snapshot_checksum(snapshot)
    with pytest.raises(ValueError, match="credential-like"):
        migrator.verify(snapshot)


def test_verify_rejects_dangling_plan_job_references(source_db, pg_store):
    store, _, _ = pg_store
    migrator = SQLitePlanningStateMigrator(str(source_db), store)
    snapshot = migrator.snapshot()
    snapshot["records"]["jobs"][0]["goal_id"] = "missing-goal"
    _refresh_snapshot_checksum(snapshot)
    with pytest.raises(ValueError, match="missing revision"):
        migrator.verify(snapshot)


def test_verify_rejects_inconsistent_row_counts(source_db, pg_store):
    store, _, _ = pg_store
    migrator = SQLitePlanningStateMigrator(str(source_db), store)
    snapshot = migrator.snapshot()
    snapshot["row_counts"]["jobs"] = 99
    with pytest.raises(ValueError, match="row counts"):
        migrator.verify(snapshot)
