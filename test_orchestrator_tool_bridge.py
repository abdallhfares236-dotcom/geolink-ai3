from geolink_orchestrator import GeoLinkOrchestrator
from tool_runtime import ToolDefinition, ToolRegistry


def test_orchestrator_exposes_registered_tools_in_mock_mode():
    calls = []
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="demo.echo",
            description="A harmless test tool",
            input_schema={
                "type": "object",
                "properties": {"message": {"type": "string", "maxLength": 40}},
                "required": ["message"],
                "additionalProperties": False,
            },
        ),
        handler=lambda **kwargs: calls.append(kwargs) or kwargs,
    )

    orchestrator = GeoLinkOrchestrator(
        gateway=object(),
        memory=object(),
        evolver=object(),
        learning_engine=object(),
        search_helper=object(),
        tool_registry=registry,
    )

    listed = orchestrator.list_registered_tools()
    assert listed[0]["name"] == "demo.echo"

    result = orchestrator.execute_tool("demo.echo", {"message": "hello"})
    assert result["status"] == "simulated"
    assert calls == []


def test_orchestrator_denies_unregistered_tools():
    orchestrator = GeoLinkOrchestrator(
        gateway=object(),
        memory=object(),
        evolver=object(),
        learning_engine=object(),
        search_helper=object(),
    )

    result = orchestrator.execute_tool("system.shell", {})
    assert result["status"] == "denied"


def test_orchestrator_uses_explicitly_configured_persistent_queue(tmp_path):
    from task_queue import SQLiteTaskQueue

    queue = SQLiteTaskQueue(str(tmp_path / "orchestrator-jobs.sqlite3"))
    orchestrator = GeoLinkOrchestrator(
        gateway=object(),
        memory=object(),
        evolver=object(),
        learning_engine=object(),
        search_helper=object(),
        task_queue=queue,
    )

    created = orchestrator.enqueue_background_task(
        "research",
        {"goal": "study worker leases"},
        idempotency_key="research:leases:v1",
    )
    claimed = orchestrator.claim_background_task("worker-test")

    assert created["created"] is True
    assert claimed["id"] == created["job"]["id"]
    assert claimed["status"] == "running"


def test_orchestrator_does_not_create_queue_unless_configured():
    orchestrator = GeoLinkOrchestrator(
        gateway=object(),
        memory=object(),
        evolver=object(),
        learning_engine=object(),
        search_helper=object(),
    )

    import pytest
    with pytest.raises(RuntimeError, match="No persistent task queue"):
        orchestrator.enqueue_background_task("research", {"goal": "test"})
