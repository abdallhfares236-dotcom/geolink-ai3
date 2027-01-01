import pytest

from scripts.postgres_schema_preflight import (
    COMPONENT_TABLES,
    COMPONENT_REQUIRED_COLUMNS,
    enabled_components,
    evaluate_schema,
    normalize_postgres_url,
)


def test_normalize_postgres_urls_without_changing_credentials():
    assert normalize_postgres_url("postgres://u:p@db.example/geolink") == (
        "postgresql+psycopg://u:p@db.example/geolink"
    )
    assert normalize_postgres_url("postgresql://u:p@db.example/geolink") == (
        "postgresql+psycopg://u:p@db.example/geolink"
    )
    original = "postgresql+psycopg://u:p@db.example/geolink"
    assert normalize_postgres_url(original) == original


@pytest.mark.parametrize("value", ["", "sqlite:///tmp.db", "mysql://db/geolink"])
def test_reject_non_postgres_urls(value):
    with pytest.raises(ValueError):
        normalize_postgres_url(value)


def test_enabled_components_are_explicit_and_default_to_planner_only():
    assert enabled_components({}) == ("planner",)
    assert enabled_components({
        "GEOLINK_ENABLE_FREE_MODEL_WORKER": "true",
        "GEOLINK_ENABLE_EXECUTIVE_SUPERVISOR": "TRUE",
        "GEOLINK_PROVIDER_APPROVAL_BACKEND": "postgresql",
        "GEOLINK_ENABLE_PORTABLE_SKILL_CONTEXT": "true",
    }) == (
        "planner", "worker_presence", "workforce_evaluation",
        "executive_supervisor", "provider_approvals", "portable_skills",
    )
    assert enabled_components({
        "GEOLINK_ENABLE_FREE_MODEL_WORKER": "false",
        "GEOLINK_ENABLE_EXECUTIVE_SUPERVISOR": "false",
        "GEOLINK_PROVIDER_APPROVAL_BACKEND": "sqlite",
    }) == ("planner",)


def test_schema_report_identifies_worker_presence_migration_without_writes():
    report = evaluate_schema(
        COMPONENT_TABLES["planner"],
        ("planner", "worker_presence"),
        schema="geolink",
    )
    assert report["status"] == "degraded"
    assert report["read_only"] is True
    assert report["migration_execution"] == "not_performed"
    worker = report["components"][1]
    assert worker["status"] == "blocked"
    assert worker["missing_tables"] == ["geolink_worker_presence"]
    assert worker["migration_hint"] == "migrations/20261222_worker_presence.sql"


def test_schema_report_is_ready_only_when_every_enabled_component_exists():
    tables = {
        table
        for component in COMPONENT_TABLES.values()
        for table in component
    }
    observed_columns = {
        table: columns
        for component_columns in COMPONENT_REQUIRED_COLUMNS.values()
        for table, columns in component_columns.items()
    }
    report = evaluate_schema(
        tables, COMPONENT_TABLES.keys(), observed_columns=observed_columns
    )
    assert report["status"] == "ready"
    assert all(item["status"] == "ready" for item in report["components"])


def test_unknown_components_fail_closed():
    with pytest.raises(ValueError, match="unknown schema component"):
        evaluate_schema([], ("planner", "arbitrary_feature"))


def test_schema_report_blocks_worker_presence_table_with_incomplete_columns():
    tables = {
        table
        for component in COMPONENT_TABLES.values()
        for table in component
    }
    columns = {
        "geolink_worker_presence": (
            "instance_id", "worker_id", "hostname", "role", "model_provider",
            "task_types_json", "capabilities_json", "status", "started_at",
            "last_seen_at",
        )
    }
    report = evaluate_schema(
        tables, ("worker_presence",), observed_columns=columns
    )
    worker = report["components"][0]
    assert report["status"] == "degraded"
    assert worker["status"] == "blocked"
    assert worker["missing_tables"] == []
    assert worker["missing_columns"] == ["geolink_worker_presence.lease_expires_at"]


def test_incomplete_worker_columns_keep_migration_remediation_hint():
    tables = {
        table
        for component in COMPONENT_TABLES.values()
        for table in component
    }
    columns = {
        "geolink_worker_presence": ("instance_id", "worker_id")
    }
    report = evaluate_schema(
        tables, ("worker_presence",), observed_columns=columns
    )
    worker = report["components"][0]
    assert worker["missing_tables"] == []
    assert worker["missing_columns"]
    assert worker["migration_hint"] == "migrations/20261222_worker_presence.sql"



def test_schema_report_blocks_executive_tables_with_incomplete_columns():
    tables = {
        table
        for component in COMPONENT_TABLES.values()
        for table in component
    }
    columns = {
        table: required
        for table, required in COMPONENT_REQUIRED_COLUMNS["executive_supervisor"].items()
    }
    columns["geolink_executive_cycles"] = ("cycle_id", "cycle_json", "created_at")
    report = evaluate_schema(
        tables, ("executive_supervisor",), observed_columns=columns,
    )
    executive = report["components"][0]
    assert report["status"] == "degraded"
    assert executive["status"] == "blocked"
    assert executive["missing_tables"] == []
    assert executive["missing_columns"] == ["geolink_executive_cycles.content_hash"]
    assert executive["migration_hint"] == "migrations/20261223_executive_management.sql"


def test_schema_report_blocks_missing_executive_tables_without_writes():
    report = evaluate_schema(
        COMPONENT_TABLES["planner"],
        ("executive_supervisor",),
        schema="geolink",
    )
    executive = report["components"][0]
    assert report["status"] == "degraded"
    assert report["read_only"] is True
    assert report["migration_execution"] == "not_performed"
    assert executive["status"] == "blocked"
    assert executive["missing_tables"] == list(
        COMPONENT_TABLES["executive_supervisor"]
    )
    assert executive["missing_columns"] == []
    assert executive["migration_hint"] == "migrations/20261223_executive_management.sql and migrations/20270102_workforce_staging_evidence.sql"



def test_workforce_evaluation_schema_is_required_with_worker_enablement():
    enabled = enabled_components({
        "GEOLINK_ENABLE_FREE_MODEL_WORKER": "true",
    })
    assert "workforce_evaluation" in enabled
    report = evaluate_schema(
        COMPONENT_TABLES["planner"] + COMPONENT_TABLES["executive_supervisor"],
        enabled,
    )
    item = next(
        component for component in report["components"]
        if component["component"] == "workforce_evaluation"
    )
    assert item["status"] == "blocked"
    assert item["missing_tables"] == ["geolink_agent_evaluation_evidence"]
    assert item["migration_hint"] == "migrations/20270101_agent_evaluation_evidence.sql"


def test_staging_evidence_schema_is_not_a_prerequisite_for_general_supervision():
    from scripts.postgres_schema_preflight import COMPONENT_TABLES, MIGRATION_HINTS

    assert "geolink_workforce_staging_evidence" not in COMPONENT_TABLES["executive_supervisor"]
    assert MIGRATION_HINTS["executive_supervisor"] == "migrations/20261223_executive_management.sql"
