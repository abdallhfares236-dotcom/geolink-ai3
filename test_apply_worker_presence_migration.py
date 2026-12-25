from scripts.apply_worker_presence_migration import parse_migration_statements


def test_worker_presence_migration_is_exactly_two_idempotent_ddl_statements():
    sql = """
    -- reviewed migration
    BEGIN;
    CREATE TABLE IF NOT EXISTS geolink_worker_presence (instance_id VARCHAR(36) PRIMARY KEY);
    CREATE INDEX IF NOT EXISTS idx_geolink_worker_presence_lease
        ON geolink_worker_presence(status, lease_expires_at);
    COMMIT;
    """
    statements = parse_migration_statements(sql)
    assert len(statements) == 2
    assert statements[0].startswith("CREATE TABLE IF NOT EXISTS")
    assert statements[1].startswith("CREATE INDEX IF NOT EXISTS")


def test_worker_presence_migration_rejects_unexpected_ddl():
    sql = "CREATE TABLE unrelated (id INTEGER); CREATE INDEX unrelated_idx ON unrelated(id);"
    try:
        parse_migration_statements(sql)
    except ValueError as exc:
        assert "reviewed table/index contract" in str(exc)
    else:
        raise AssertionError("unexpected DDL must be rejected")
