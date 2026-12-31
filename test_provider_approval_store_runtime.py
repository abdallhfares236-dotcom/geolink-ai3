from postgres_provider_approval_store import PostgreSQLProviderApprovalStore


class _NoDDLConnection:
    def execute(self, statement):
        raise AssertionError("runtime initialization must not execute schema DDL")


class _NoDDLEngine:
    def __init__(self):
        self.begin_calls = 0
        self.disposed = False

    def begin(self):
        self.begin_calls += 1
        raise AssertionError("runtime initialization must not open a DDL transaction")

    def dispose(self):
        self.disposed = True


def test_provider_approval_store_can_open_without_schema_ddl():
    engine = _NoDDLEngine()
    store = PostgreSQLProviderApprovalStore(
        "postgresql://unused/unused",
        engine=engine,
        initialize=False,
    )
    try:
        assert engine.begin_calls == 0
    finally:
        store.close()
    assert engine.disposed is False
