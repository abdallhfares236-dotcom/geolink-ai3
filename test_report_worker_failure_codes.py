from datetime import datetime, timezone, timedelta

from scripts.report_worker_failure_codes import build_report, classify_worker_error, diagnose_approval


def test_classifies_task_scoped_provider_approval_failure_without_raw_message():
    raw = "ModelTaskExecutionError: model.provider_approval_unavailable"
    assert classify_worker_error(raw) == "model.provider_approval_unavailable"


def test_classifies_free_model_configuration_failure():
    raw = "ValueError: OpenRouter requires an explicit free-only model ID ending in :free."
    assert classify_worker_error(raw) == "openrouter_model_id_invalid"


def test_diagnostic_report_never_contains_raw_error_or_task_payload():
    secret = "api_key=must-not-appear"
    report = build_report([{
        "status": "failed",
        "task_type": "ai.task.approved.openrouter.research",
        "last_error": "RuntimeError: " + secret,
        "task_id": "task-private-123",
    }], task_ref_key="test-only-secret-key")
    serialized = str(report)
    assert secret not in serialized
    assert "task-private-123" not in serialized
    assert "last_error" not in serialized
    assert report["groups"][0]["error_code"] == "worker_runtimeerror"


def test_diagnostic_distinguishes_missing_and_ineligible_provider_approvals():
    missing = build_report([{
        "status": "failed", "task_type": "ai.task.approved.openrouter",
        "last_error": "ModelTaskExecutionError: model.provider_policy_denied",
    }])
    assert missing["groups"][0]["approval_diagnosis"] == "approval_missing"

    denied = build_report([{
        "status": "failed", "task_type": "ai.task.approved.openrouter",
        "last_error": "ModelTaskExecutionError: model.provider_policy_denied",
        "approval_status": "approved", "allow_free_calls": False,
        "allowed_providers_json": '["openrouter"]',
        "allowed_models_json": '["openai/gpt-oss-20b:free"]',
        "approval_expires_at": 9999999999,
        "task_model": "openai/gpt-oss-20b:free",
    }])
    assert denied["groups"][0]["approval_diagnosis"] == "free_calls_not_authorized"


def test_diagnostic_requires_exact_task_model_instead_of_inference():
    row = {
        "approval_status": "approved",
        "allow_free_calls": True,
        "allowed_providers_json": ["openrouter"],
        "allowed_models_json": ["openai/gpt-oss-20b:free"],
        "approval_expires_at": datetime.now(timezone.utc) + timedelta(hours=1),
        "task_model": None,
    }
    assert diagnose_approval(row) == "approval_eligible"
    row["allowed_models_json"] = ["openai/gpt-oss-20b:free", "another/model:free"]
    assert diagnose_approval(row) == "task_model_missing"
    row["allowed_models_json"] = ["openai/gpt-oss-20b:free"]
    row["task_model"] = "openai/gpt-oss-20b:free"
    assert diagnose_approval(row) == "approval_eligible"
    assert "openai/gpt-oss-20b:free" not in str(build_report([{
        **row, "status": "failed", "task_type": "ai.task.approved.openrouter",
        "last_error": "ModelTaskExecutionError: model.provider_policy_denied",
    }], task_ref_key="test-only-secret-key"))


def test_diagnostic_accepts_postgresql_jsonb_lists_and_datetime_expiry():
    row = {
        "approval_status": "approved",
        "allow_free_calls": True,
        "allowed_providers_json": ["openrouter"],
        "allowed_models_json": ["openai/gpt-oss-20b:free"],
        "approval_expires_at": datetime.now(timezone.utc) + timedelta(hours=1),
        "task_model": "openai/gpt-oss-20b:free",
    }
    assert diagnose_approval(row) == "approval_eligible"


def test_diagnostic_fails_closed_on_invalid_expiry_and_allowlists():
    base = {
        "approval_status": "approved",
        "allow_free_calls": True,
        "allowed_providers_json": ["openrouter"],
        "allowed_models_json": ["openai/gpt-oss-20b:free"],
        "approval_expires_at": "not-a-date",
        "task_model": "openai/gpt-oss-20b:free",
    }
    assert diagnose_approval(base) == "approval_expiry_invalid"
    for invalid_expiry in (float("inf"), float("-inf"), float("nan"), 10**1000):
        base["approval_expires_at"] = invalid_expiry
        assert diagnose_approval(base) == "approval_expiry_invalid"
    base["approval_expires_at"] = datetime.now(timezone.utc) + timedelta(hours=1)
    base["allowed_models_json"] = {"model": "not-a-list"}
    assert diagnose_approval(base) == "approval_allowlist_invalid"


def test_diagnostic_includes_queued_unapproved_tasks_without_failure_records():
    report = build_report([{
        "status": "queued", "task_type": "ai.task.research", "last_error": None,
    }])
    assert report["pending_task_approval_count"] == 1
    assert report["groups"][0]["error_code"] == "no_prior_failure"
    assert report["groups"][0]["approval_diagnosis"] == "approval_missing"


def test_report_exposes_safe_correlators_and_timestamps_for_each_task():
    created = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
    updated = datetime(2026, 12, 28, 12, 5, tzinfo=timezone.utc)
    task_id = "private-task-id-42"
    report = build_report([{
        "status": "failed",
        "task_type": "ai.task.approved.openrouter.research",
        "last_error": "ModelTaskExecutionError: model.provider_approval_unavailable",
        "task_id": task_id,
        "created_at": created,
        "updated_at": updated,
    }], task_ref_key="test-only-secret-key")
    record = report["records"][0]
    assert record["task_ref"] is not None
    assert record["task_ref"] != task_id
    assert len(record["task_ref"]) == 16
    assert record["route_class"] == "approved_openrouter_route"
    assert record["approval_diagnosis"] == "approval_missing"
    assert record["created_at"] == created.isoformat()
    assert record["updated_at"] == updated.isoformat()
    assert task_id not in str(report)
    other_key_report = build_report([{"status": "failed", "task_type": "ai.task.approved.openrouter.research", "task_id": task_id}], task_ref_key="different-test-key")
    assert other_key_report["records"][0]["task_ref"] != record["task_ref"]


def test_report_normalizes_postgres_epoch_timestamps():
    from scripts.report_worker_failure_codes import _safe_timestamp

    assert _safe_timestamp(1798466400.0) == "2026-12-28T14:00:00+00:00"
    assert _safe_timestamp(1798466400) == "2026-12-28T14:00:00+00:00"
    assert _safe_timestamp(True) is None
    assert _safe_timestamp(float("inf")) is None
    assert _safe_timestamp(10**1000) is None


def test_report_marks_generic_routes_and_missing_task_identity():
    report = build_report([{
        "status": "queued",
        "task_type": "ai.task.research",
        "task_id": None,
    }])
    record = report["records"][0]
    assert record["route_class"] == "generic_unapproved_route"
    assert record["task_ref"] is None
