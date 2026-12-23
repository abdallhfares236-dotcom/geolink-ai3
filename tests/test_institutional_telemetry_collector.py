from institutional_telemetry_collector import (
    TelemetryCollectionError,
    collect_snapshot,
)


def registered_connection(dialect="postgresql"):
    return {
        "ok": True,
        "connections": [{
            "connection_id": "geolink-primary",
            "dialect": dialect,
            "access": "read_only",
        }],
    }


def full_schema():
    return {
        "ok": True,
        "tables": {
            "geolink_jobs": [{"name": "status"}, {"name": "lease_until"}],
            "geolink_provider_approvals": [{"name": "status"}, {"name": "expires_at"}],
            "geolink_budget_accounts": [
                {"name": "limit_minor"}, {"name": "reserved_minor"}, {"name": "spent_minor"}
            ],
            "geolink_budget_reservations": [{"name": "state"}],
            "geolink_worker_presence": [
                {"name": "instance_id"}, {"name": "status"}, {"name": "lease_expires_at"}
            ],
        },
    }


def test_collects_aggregate_postgres_metrics_without_identifiers():
    queries = []

    def query_fn(connection_id, sql, max_rows):
        queries.append(sql)
        assert connection_id == "geolink-primary"
        assert max_rows == 1
        assert sql.lstrip().upper().startswith("SELECT")
        assert not any(word in sql.upper() for word in ("UPDATE ", "INSERT ", "DELETE ", "DROP "))
        if "failed_tasks" in sql:
            assert "lease_until IS NULL" in sql
            return {"ok": True, "rows": [{"failed_tasks": 2, "expired_leases": 1}]}
        if "expired_approvals" in sql:
            assert "status='expired'" in sql
            return {"ok": True, "rows": [{"expired_approvals": 3}]}
        if "exhausted_budgets" in sql:
            return {"ok": True, "rows": [{"exhausted_budgets": 4}]}
        if "over_budget_tasks" in sql:
            return {"ok": True, "rows": [{"over_budget_tasks": 5}]}
        if "expired_presence_leases" in sql:
            return {"ok": True, "rows": [{"expired_presence_leases": 6}]}
        raise AssertionError("unexpected query")

    snapshot = collect_snapshot(
        "geolink-primary",
        list_fn=registered_connection,
        inspect_fn=lambda _: full_schema(),
        query_fn=query_fn,
    )

    assert len(queries) == 5
    assert snapshot["queue"] == {
        "observed": True, "failed_tasks": 2, "expired_leases": 1,
        "stale_owner_writes": None,
    }
    assert snapshot["approvals"] == {
        "observed": True, "expired_approvals": 3,
        "revoked_task_routes": None, "unapproved_claims": None,
    }
    assert snapshot["budgets"] == {
        "observed": True, "exhausted_budgets": 4,
        "over_budget_tasks": 5, "unknown_cost_tasks": None,
    }
    assert snapshot["workers"] == {"observed": True, "expired_presence_leases": 6, "fencing_rejections": None}
    assert snapshot["workflows"] == {"observed": False}
    assert snapshot["source"]["task_identifiers_included"] is False
    assert snapshot["source"]["credentials_included"] is False


def test_unregistered_or_non_postgres_connection_is_rejected_before_inspection():
    inspected = []
    try:
        collect_snapshot(
            "geolink-primary",
            list_fn=lambda: registered_connection("sqlite"),
            inspect_fn=lambda _: inspected.append(True),
        )
    except TelemetryCollectionError:
        pass
    else:
        raise AssertionError("SQLite must not be treated as PostgreSQL telemetry")
    assert inspected == []


def test_invalid_connection_identifier_is_rejected():
    try:
        collect_snapshot("../secrets")
    except ValueError:
        pass
    else:
        raise AssertionError("connection ID path-like input must be rejected")


def test_missing_tables_are_explicitly_unobserved_not_zero():
    snapshot = collect_snapshot(
        "geolink-primary",
        list_fn=registered_connection,
        inspect_fn=lambda _: {"ok": True, "tables": {}},
        query_fn=lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("no query should run when the table is absent")
        ),
    )
    assert snapshot["queue"]["observed"] is False
    assert snapshot["approvals"]["observed"] is False
    assert snapshot["budgets"]["observed"] is False


def test_invalid_aggregate_fails_closed():
    def query_fn(connection_id, sql, max_rows):
        return {"ok": True, "rows": [{"failed_tasks": True, "expired_leases": 0}]}

    try:
        collect_snapshot(
            "geolink-primary",
            list_fn=registered_connection,
            inspect_fn=lambda _: full_schema(),
            query_fn=query_fn,
        )
    except TelemetryCollectionError:
        pass
    else:
        raise AssertionError("boolean count must not be accepted as an integer")


def test_query_failure_does_not_fabricate_healthy_zeroes():
    def query_fn(connection_id, sql, max_rows):
        return {"ok": False, "error": "redacted"}

    try:
        collect_snapshot(
            "geolink-primary",
            list_fn=registered_connection,
            inspect_fn=lambda _: full_schema(),
            query_fn=query_fn,
        )
    except TelemetryCollectionError:
        pass
    else:
        raise AssertionError("failed telemetry query must abort collection")


def test_partial_live_snapshot_never_claims_full_institution_health():
    from institutional_audit_runner import build_report

    def query_fn(connection_id, sql, max_rows):
        if "failed_tasks" in sql:
            row = {"failed_tasks": 0, "expired_leases": 0}
        elif "expired_approvals" in sql:
            row = {"expired_approvals": 0}
        elif "exhausted_budgets" in sql:
            row = {"exhausted_budgets": 0}
        elif "over_budget_tasks" in sql:
            row = {"over_budget_tasks": 0}
        elif "expired_presence_leases" in sql:
            row = {"expired_presence_leases": 0}
        else:
            raise AssertionError("unexpected telemetry query")
        return {"ok": True, "rows": [row]}

    snapshot = collect_snapshot(
        "geolink-primary",
        list_fn=registered_connection,
        inspect_fn=lambda _: full_schema(),
        query_fn=query_fn,
    )
    report = build_report(snapshot)
    codes = {item["code"] for item in report["findings"]}
    assert report["status"] == "attention_required"
    assert "invalid_workers_metric_fencing_rejections" in codes
    assert "telemetry_missing_workflows" in codes
    assert "invalid_queue_metric_stale_owner_writes" in codes
    assert "invalid_approvals_metric_unapproved_claims" in codes
    assert "invalid_budgets_metric_unknown_cost_tasks" in codes


def test_malformed_schema_tables_are_treated_as_unobserved():
    snapshot = collect_snapshot(
        "geolink-primary",
        list_fn=registered_connection,
        inspect_fn=lambda _: {"ok": True, "tables": None},
        query_fn=lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("no query should run for malformed schema metadata")
        ),
    )
    assert snapshot["queue"]["observed"] is False
    assert snapshot["workers"]["observed"] is False
    assert snapshot["approvals"]["observed"] is False
    assert snapshot["budgets"]["observed"] is False
