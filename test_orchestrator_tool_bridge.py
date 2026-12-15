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



def test_orchestrator_dispatches_only_with_explicit_trusted_worker(tmp_path):
    from task_queue import SQLiteTaskQueue
    from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry

    queue = SQLiteTaskQueue(str(tmp_path / "dispatch-bridge.sqlite3"))
    registry = WorkerRegistry()
    calls = []
    registry.register(
        WorkerDefinition("planner-1", "Planner", "planner", ("plan",)),
        lambda payload, context: calls.append(payload) or {"plan": ["inspect", "test"]},
    )
    dispatcher = WorkerDispatcher(queue, registry)
    orchestrator = GeoLinkOrchestrator(
        gateway=object(),
        memory=object(),
        evolver=object(),
        learning_engine=object(),
        search_helper=object(),
        task_queue=queue,
        worker_dispatcher=dispatcher,
    )
    created = orchestrator.enqueue_background_task("plan", {"goal": "build safely"})
    result = orchestrator.dispatch_background_task("runtime-worker")

    assert result["status"] == "completed"
    assert result["job"]["id"] == created["job"]["id"]
    assert result["job"]["result"] == {"plan": ["inspect", "test"]}
    assert calls == [{"goal": "build safely"}]


def test_orchestrator_refuses_dispatch_without_worker_runtime(tmp_path):
    from task_queue import SQLiteTaskQueue
    import pytest

    queue = SQLiteTaskQueue(str(tmp_path / "no-dispatcher.sqlite3"))
    orchestrator = GeoLinkOrchestrator(
        gateway=object(),
        memory=object(),
        evolver=object(),
        learning_engine=object(),
        search_helper=object(),
        task_queue=queue,
    )
    with pytest.raises(RuntimeError, match="No trusted worker dispatcher"):
        orchestrator.dispatch_background_task("runtime-worker")


def test_orchestrator_rejects_dispatcher_with_different_queue(tmp_path):
    from task_queue import SQLiteTaskQueue
    from worker_runtime import WorkerDispatcher, WorkerRegistry
    import pytest

    queue = SQLiteTaskQueue(str(tmp_path / "queue-a.sqlite3"))
    other_queue = SQLiteTaskQueue(str(tmp_path / "queue-b.sqlite3"))
    dispatcher = WorkerDispatcher(other_queue, WorkerRegistry())

    with pytest.raises(ValueError, match="must use the orchestrator task_queue"):
        GeoLinkOrchestrator(
            gateway=object(),
            memory=object(),
            evolver=object(),
            learning_engine=object(),
            search_helper=object(),
            task_queue=queue,
            worker_dispatcher=dispatcher,
        )
