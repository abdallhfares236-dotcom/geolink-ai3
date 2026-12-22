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

