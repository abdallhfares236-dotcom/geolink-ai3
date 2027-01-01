from pathlib import Path


def test_scheduled_free_model_worker_is_explicitly_opt_in_and_fail_closed():
    workflow = Path(".github/workflows/free-model-cloud-worker.yml").read_text(encoding="utf-8")
    assert "workflow_call:" in workflow
    assert "schedule:" not in workflow
    assert "if: github.ref == 'refs/heads/main'" in workflow
    assert 'vars.GEOLINK_ENABLE_FREE_MODEL_WORKER' in workflow
    assert 'secrets.GEOLINK_DATABASE_URL' in workflow
    assert 'secrets.OPENROUTER_API_KEY' in workflow
    assert 'GEOLINK_WORKER_PROVIDER: openrouter' in workflow
    assert 'GEOLINK_PROVIDER_APPROVAL_BACKEND: postgresql' in workflow
    assert 'GEOLINK_ALLOW_FREE_CALLS: "false"' in workflow
    assert 'GEOLINK_ALLOW_PAID_CALLS: "false"' in workflow
    assert 'GEOLINK_ALLOW_MOCK_CLOUD_TASKS: "false"' in workflow
    assert "steps.config.outputs.configured == 'true'" in workflow


def test_scheduled_free_model_worker_uses_bounded_sessions():
    workflow = Path(".github/workflows/free-model-cloud-worker.yml").read_text(encoding="utf-8")
    assert '--max-tasks "$MAX_TASKS"' in workflow
    assert '--max-runtime-seconds "$MAX_RUNTIME_SECONDS"' in workflow
    assert 'default: "5"' in workflow
    assert 'default: "300"' in workflow

def test_scheduled_worker_skips_idle_sessions_before_full_runtime_install():
    workflow = Path(".github/workflows/free-model-cloud-worker.yml").read_text(encoding="utf-8")
    assert "python -m scripts.check_approved_queue_work" in workflow
    assert "steps.queue.outputs.has_work == 'true'" in workflow
    assert workflow.index("Skip idle sessions when no approved task is ready") < workflow.index("Install runtime dependencies")
    assert "github.event_name == 'schedule' && '1' || inputs.max_tasks || '5'" in workflow
    assert "github.event_name == 'schedule' && '120' || inputs.max_runtime_seconds || '300'" in workflow


def test_scheduled_free_model_worker_requires_and_reports_durable_presence():
    workflow = Path(".github/workflows/free-model-cloud-worker.yml").read_text(encoding="utf-8")
    assert "Verify durable worker presence schema" in workflow
    assert "migrations/20261222_worker_presence.sql" in workflow
    assert 'GEOLINK_WORKER_PRESENCE_ENABLED: "true"' in workflow
    assert 'GEOLINK_WORKER_HEARTBEAT_INTERVAL_SECONDS: "30"' in workflow
    assert 'GEOLINK_WORKER_PRESENCE_LEASE_SECONDS: "90"' in workflow
    presence_step = workflow.split("- name: Verify durable worker presence schema", 1)[1].split("- name:", 1)[0]
    assert "if: steps.config.outputs.configured == 'true'" in presence_step
    assert "steps.queue.outputs.has_work" not in presence_step


def test_portable_skill_context_requires_explicit_opt_in_and_durable_schema():
    workflow = Path(".github/workflows/free-model-cloud-worker.yml").read_text(encoding="utf-8")
    assert "vars.GEOLINK_ENABLE_PORTABLE_SKILL_CONTEXT == 'true'" in workflow
    assert "GEOLINK_PORTABLE_SKILL_CONTEXT_ENABLED:" in workflow
    assert "GEOLINK_APPROVAL_BACKEND:" in workflow
    assert "geolink_tool_approvals" in workflow
    assert "geolink_portable_skills" in workflow
    assert "column_name='skill_content'" in workflow
    assert "Apply the reviewed PostgreSQL approval and portable-skill migrations first." in workflow
    portable_step = workflow.split("- name: Verify portable skill context schemas when explicitly enabled", 1)[1].split("- name:", 1)[0]
    assert "steps.config.outputs.configured == 'true'" in portable_step
    assert "steps.queue.outputs.has_work" not in portable_step



def test_agent_evaluation_telemetry_is_explicitly_opt_in_for_scheduled_worker():
    workflow = Path(".github/workflows/free-model-cloud-worker.yml").read_text(encoding="utf-8")
    assert "vars.GEOLINK_ENABLE_AGENT_EVALUATION == 'true'" in workflow
    assert "GEOLINK_AGENT_EVALUATION_ENABLED:" in workflow
    assert "GEOLINK_AGENT_EVALUATION_ENABLED" in Path("worker_service.py").read_text(encoding="utf-8")
