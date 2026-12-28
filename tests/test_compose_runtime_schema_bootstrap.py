"""Compose regression tests for explicit PostgreSQL queue schema bootstrap."""
from pathlib import Path

import yaml


def test_persistent_compose_bootstraps_queue_schema_before_runtime_services():
    compose = yaml.safe_load(Path("compose.yaml").read_text(encoding="utf-8"))
    services = compose["services"]

    initializer = services["postgres-schema-init"]
    assert initializer["command"] == [
        "python", "-m", "scripts.initialize_postgres_task_queue_schema",
        "--confirm-schema-migration",
    ]
    assert initializer["restart"] == "no"
    assert initializer["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert "GEOLINK_DATABASE_URL" in initializer["environment"]

    for name in ("web", "planner", "worker"):
        dependencies = services[name]["depends_on"]
        assert dependencies["postgres"]["condition"] == "service_healthy"
        assert dependencies["postgres-schema-init"]["condition"] == "service_completed_successfully"


def test_compose_initializer_uses_the_explicit_bootstrap_not_runtime_ddl():
    compose = yaml.safe_load(Path("compose.yaml").read_text(encoding="utf-8"))
    command = compose["services"]["postgres-schema-init"]["command"]
    assert "--confirm-schema-migration" in command
    assert "initialize=True" not in " ".join(command)

def test_compose_planner_and_worker_override_the_streamlit_image_healthcheck():
    compose = yaml.safe_load(Path("compose.yaml").read_text(encoding="utf-8"))
    expected = {
        "planner": "cloud_planner_service",
        "worker": "worker_service",
    }
    for service_name, module in expected.items():
        healthcheck = compose["services"][service_name]["healthcheck"]
        assert healthcheck["test"] == [
            "CMD", "python", "-m", "scripts.process_healthcheck", module,
        ]
        assert healthcheck["interval"] == "30s"
        assert healthcheck["timeout"] == "5s"

def test_legacy_sqlite_compose_binds_web_to_loopback_and_checks_worker_liveness():
    legacy = yaml.safe_load(Path("docker-compose.yml").read_text(encoding="utf-8"))
    web = legacy["services"]["geolink-web"]
    worker = legacy["services"]["geolink-worker"]
    assert web["ports"] == ["127.0.0.1:8501:8501"]
    assert worker["healthcheck"]["test"] == [
        "CMD", "python", "-m", "scripts.process_healthcheck", "worker_service",
    ]
