from pathlib import Path


def test_scheduled_cloud_planner_is_opt_in_and_main_only():
    workflow = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    assert "workflow_call:" in workflow
    assert "schedule:" not in workflow
    assert "vars.GEOLINK_ENABLE_CLOUD_PLANNER" in workflow
    assert "secrets.GEOLINK_DATABASE_URL" in workflow
    assert "if: github.ref == 'refs/heads/main'" in workflow
    assert 'GEOLINK_ALLOW_PAID_CALLS: "false"' in workflow
    assert "python -m cloud_planner_service run --max-cycles 1" in workflow
    assert "concurrency:" in workflow
    assert "cancel-in-progress: false" in workflow
    assert "      - cloud_planner_service.py" in workflow
    assert "      - .github/workflows/cloud-planner-session.yml" in workflow


def test_scheduled_cloud_planner_allows_only_explicit_free_openrouter_model():
    workflow = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    assert "vars.GEOLINK_PLANNER_MODEL" in workflow
    assert "secrets.OPENROUTER_API_KEY" in workflow
    assert '[[ "$model" != *:free || "$model" == "explicit-model:free" ]]' in workflow
    assert 'echo "selection=openrouter/$model"' in workflow
    assert 'echo "free_enabled=false"' in workflow
    assert 'GEOLINK_PLANNER_MODEL: ${{ steps.config.outputs.selection }}' in workflow
    assert 'GEOLINK_ALLOW_PAID_CALLS: "false"' in workflow


def test_scheduled_cloud_planner_publishes_bounded_cycle_metrics():
    workflow = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    assert 'tee "$RUNNER_TEMP/geolink-planner-cycle.json"' in workflow
    assert "GITHUB_STEP_SUMMARY" in workflow
    assert "processed_goals" in workflow
    assert "completed_goals" in workflow
    assert "blocked_goals" in workflow
    assert "result.get('errors', 0)" in workflow


def test_cloud_planner_keeps_executive_schema_failure_out_of_planner_path():
    workflow = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    supervisor = Path(".github/workflows/executive-supervisor.yml").read_text(encoding="utf-8")
    assert "GEOLINK_PROVIDER_APPROVAL_BACKEND" in workflow
    assert "GEOLINK_ENABLE_FREE_MODEL_WORKER" in workflow
    assert "GEOLINK_ENABLE_EXECUTIVE_SUPERVISOR" not in workflow
    assert "Verify executive management schema migration" not in workflow
    assert "migrations/20261223_executive_management.sql" not in workflow
    planner_service = Path("cloud_planner_service.py").read_text(encoding="utf-8")
    assert "GEOLINK_ENABLE_EXECUTIVE_GOAL_INTAKE" in planner_service
    assert "GEOLINK_ENABLE_EXECUTIVE_SUPERVISOR" not in planner_service
    assert "Verify executive and enabled runtime schemas" in supervisor
    assert "python -m scripts.postgres_schema_preflight" in supervisor
    assert supervisor.index("python -m scripts.postgres_schema_preflight") < supervisor.index(
        "python -m executive_supervisor"
    )


def test_cloud_planner_does_not_block_durable_planning_on_worker_presence_migration():
    workflow = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    worker = Path(".github/workflows/free-model-cloud-worker.yml").read_text(encoding="utf-8")
    assert "Free-model worker is enabled but OPENROUTER_API_KEY is missing" in workflow
    assert "Verify worker presence schema for enabled free worker" not in workflow
    assert "migrations/20261222_worker_presence.sql" not in workflow
    assert "Verify durable worker presence schema" in worker
    assert "migrations/20261222_worker_presence.sql" in worker


def test_free_model_worker_backend_does_not_auto_approve_planner_tasks():
    workflow = Path(".github/workflows/cloud-planner-session.yml").read_text(encoding="utf-8")
    assert (
        "GEOLINK_PROVIDER_APPROVAL_BACKEND: ${{ vars.GEOLINK_PROVIDER_APPROVAL_BACKEND || "
        "(vars.GEOLINK_ENABLE_FREE_MODEL_WORKER == 'true' && 'postgresql' || 'none') }}"
    ) in workflow

    from cloud_planner_service import resolve_specialist_task_type

    # Selecting PostgreSQL enables the approval lookup path; it is not a grant.
    assert resolve_specialist_task_type(
        "ai.task.research",
        environ={"GEOLINK_PROVIDER_APPROVAL_BACKEND": "postgresql"},
    ) == "ai.task.research"
    assert resolve_specialist_task_type(
        "ai.task.approved.openrouter.research",
        environ={"GEOLINK_PROVIDER_APPROVAL_BACKEND": "postgresql"},
    ) == "ai.task.research"


def test_executive_docs_do_not_claim_backend_configuration_promotes_tasks():
    for path in (
        "docs/continuous-executive-supervision.md",
        "docs/executive-management-kernel.md",
    ):
        content = Path(path).read_text(encoding="utf-8")
        assert "mapping tasks into the `ai.task.approved.openrouter.*` namespace" not in content
        assert "Alignment is not approval." in content
        assert "The planner always emits generic, unapproved" in content


def test_executive_supervisor_preflights_schema_before_recording_cycles():
    workflow = Path(".github/workflows/executive-supervisor.yml").read_text(encoding="utf-8")
    assert 'GEOLINK_ENABLE_EXECUTIVE_SUPERVISOR: ${{ vars.GEOLINK_ENABLE_EXECUTIVE_SUPERVISOR }}' in workflow
    assert "Verify executive and enabled runtime schemas" in workflow
    assert "python -m scripts.postgres_schema_preflight" in workflow
    assert workflow.index("python -m scripts.postgres_schema_preflight") < workflow.index(
        "python -m executive_supervisor"
    )
    assert "migrations/20261223_executive_management.sql" in Path(
        "scripts/postgres_schema_preflight.py"
    ).read_text(encoding="utf-8")
    for path in (
        "executive_supervisor.py",
        "executive_management.py",
        "executive_management_store.py",
        "scripts/postgres_schema_preflight.py",
        "migrations/20261223_executive_management.sql",
        ".github/workflows/executive-supervisor.yml",
    ):
        assert f"      - {path}" in workflow
