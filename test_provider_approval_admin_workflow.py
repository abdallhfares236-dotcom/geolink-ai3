from pathlib import Path


def test_provider_approval_admin_is_manual_main_only_and_free_only():
    workflow = Path(".github/workflows/provider-approval-admin.yml").read_text(encoding="utf-8")
    cli = Path("provider_approval_admin.py").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert "if: github.ref == 'refs/heads/main'" in workflow
    assert "contents: read" in workflow
    assert "GEOLINK_DATABASE_URL: ${{ secrets.GEOLINK_DATABASE_URL }}" in workflow
    assert "OPENROUTER_API_KEY" not in workflow
    assert 'allowed_providers=("openrouter",)' in cli
    assert "allow_paid_calls=False" in cli
    assert "allow_free_calls=True" in cli


def test_authenticated_github_actor_is_passed_to_the_admin_cli():
    workflow = Path(".github/workflows/provider-approval-admin.yml").read_text(encoding="utf-8")
    cli = Path("provider_approval_admin.py").read_text(encoding="utf-8")
    cli_step = workflow.split("      - name: Grant or revoke task-scoped approval", 1)[1]
    cli_step_env = cli_step.split("        run: |", 1)[0]
    assert "GITHUB_ACTOR: ${{ github.actor }}" in cli_step_env
    assert 'actor = os.getenv("GITHUB_ACTOR", "").strip()' in cli


def test_provider_approval_runtime_does_not_expand_schema_implicitly():
    store = Path("postgres_provider_approval_store.py").read_text(encoding="utf-8")
    assert "ALTER COLUMN task_id TYPE VARCHAR(128)" not in store
    workflow = Path(".github/workflows/provider-approval-admin.yml").read_text(encoding="utf-8")
    assert "Verify approval schema migration is applied" in workflow
    assert "if: inputs.operation != 'list'" in workflow
    assert "20261222_provider_approval_task_id_128.sql" in workflow
    queue = Path("postgres_task_queue.py").read_text(encoding="utf-8")
    assert "initialize: bool = False" in queue\n    assert "if initialize:" in queue\n    assert "PostgreSQLTaskQueue(database_url, initialize=False)" in Path("queue_backend_factory.py").read_text(encoding="utf-8")\n    assert "PostgreSQLTaskQueue(url, initialize=False)" in Path("cloud_planner_service.py").read_text(encoding="utf-8")\n    assert "PostgreSQLTaskQueue(normalized, initialize=True)" in Path("postgres_planning_migration.py").read_text(encoding="utf-8")
    assert "if initialize:" in queue
    cli = Path("provider_approval_admin.py").read_text(encoding="utf-8")
    assert 'PostgreSQLTaskQueue(database_url, initialize=args.operation != "list")' in cli


def test_provider_approval_admin_exposes_read_only_pending_task_inbox():
    workflow = Path(".github/workflows/provider-approval-admin.yml").read_text(encoding="utf-8")
    cli = Path("provider_approval_admin.py").read_text(encoding="utf-8")
    assert "- list" in workflow
    assert "provider_approval_admin list --limit" in workflow
    assert "LIMIT: ${{ inputs.limit || '10' }}" in workflow
    assert "def list_pending_approvals(" in cli
    assert "queue.list_jobs(limit=500)" in cli
    assert "Listing is read-only." in workflow

    assert "reason (required for grant)" in workflow
    assert "grant requires task_id, model_name, and reason." in workflow


def test_provider_approval_mutations_require_admin_allowlist_but_listing_is_read_only():
    workflow = Path(".github/workflows/provider-approval-admin.yml").read_text(encoding="utf-8")
    cli = Path("provider_approval_admin.py").read_text(encoding="utf-8")
    assert "APPROVER_ALLOWLIST: ${{ vars.GEOLINK_PROVIDER_APPROVER_ALLOWLIST }}" in workflow
    assert 'if [[ "$OPERATION" != "list" ]]' in workflow
    assert "Provider approver allowlist is not configured" in workflow
    assert "GEOLINK_PROVIDER_APPROVER_ALLOWLIST: ${{ vars.GEOLINK_PROVIDER_APPROVER_ALLOWLIST }}" in workflow
    assert 'os.getenv("GEOLINK_PROVIDER_APPROVER_ALLOWLIST", "")' in cli
    assert "not an approved provider approver" in cli
