"""Unit tests for PostgreSQL task-queue SQLAlchemy engine ownership."""
from postgres_task_queue import PostgreSQLTaskQueue


class RecordingEngine:
    def __init__(self):
        self.dispose_calls = 0

    def dispose(self):
        self.dispose_calls += 1


def test_close_does_not_dispose_injected_shared_engine():
    engine = RecordingEngine()
    queue = object.__new__(PostgreSQLTaskQueue)
    queue.engine = engine
    queue._owns_engine = False

    queue.close()

    assert engine.dispose_calls == 0


def test_close_disposes_engine_created_by_queue():
    engine = RecordingEngine()
    queue = object.__new__(PostgreSQLTaskQueue)
    queue.engine = engine
    queue._owns_engine = True

    queue.close()

    assert engine.dispose_calls == 1
