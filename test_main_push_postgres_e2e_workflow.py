from pathlib import Path


def test_main_push_runs_the_real_postgres_chat_to_worker_acceptance():
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    smoke = workflow.split("      - name: Run bounded PostgreSQL phone-to-cloud smoke", 1)[1]
    assert "github.ref == 'refs/heads/main'" in smoke
    assert "GEOLINK_CI_RUN_ID: ${{ github.run_id }}" in smoke
    assert "ci-phone-cloud-smoke-" in smoke
    assert 'GEOLINK_WORKER_PROVIDER: mock' in smoke
    assert 'GEOLINK_ALLOW_MOCK_CLOUD_TASKS: "true"' in smoke
    assert 'GEOLINK_ALLOW_PAID_CALLS: "false"' in smoke
    assert 'GEOLINK_ALLOW_FREE_CALLS: "false"' in smoke
    assert "for step in 1 2 3;" in smoke
    assert 'goal.get("status") != "completed"' in smoke
    assert "Preserve end-to-end goal evidence" in smoke

def test_postgres_cloud_e2e_summary_prints_goal_id_without_shell_command_substitution():
    workflow = Path(".github/workflows/postgres-cloud-e2e-worker-loop.yml").read_text(encoding="utf-8")
    summary = workflow.split("      - name: Publish bounded execution summary", 1)[1]
    assert "printf -- '- Goal: `%s`\\n' \"$GOAL_ID\"" in summary
    assert 'echo "- Goal: `$GOAL_ID`"' not in summary

