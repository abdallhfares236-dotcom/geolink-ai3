-- Shared append-only PostgreSQL tool-audit storage.
CREATE TABLE IF NOT EXISTS geolink_tool_audit_events (
    event_id VARCHAR(36) PRIMARY KEY,
    timestamp DOUBLE PRECISION NOT NULL,
    actor_role VARCHAR(64) NOT NULL,
    tool VARCHAR(64) NOT NULL,
    status VARCHAR(64) NOT NULL,
    details_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tool_audit_timestamp
    ON geolink_tool_audit_events(timestamp);
CREATE INDEX IF NOT EXISTS idx_tool_audit_tool
    ON geolink_tool_audit_events(tool, timestamp);

CREATE OR REPLACE FUNCTION geolink_reject_tool_audit_mutation()
RETURNS trigger LANGUAGE plpgsql AS $geolink$
BEGIN
    RAISE EXCEPTION 'tool audit events are append-only';
END;
$geolink$;

DROP TRIGGER IF EXISTS trg_geolink_tool_audit_immutable
    ON geolink_tool_audit_events;
CREATE TRIGGER trg_geolink_tool_audit_immutable
BEFORE UPDATE OR DELETE ON geolink_tool_audit_events
FOR EACH ROW EXECUTE FUNCTION geolink_reject_tool_audit_mutation();

DROP TRIGGER IF EXISTS trg_geolink_tool_audit_no_truncate
    ON geolink_tool_audit_events;
CREATE TRIGGER trg_geolink_tool_audit_no_truncate
BEFORE TRUNCATE ON geolink_tool_audit_events
FOR EACH STATEMENT EXECUTE FUNCTION geolink_reject_tool_audit_mutation();
