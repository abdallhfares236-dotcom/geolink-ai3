-- Apply once with a migration/DDL role. Runtime workers need DML only.
CREATE TABLE IF NOT EXISTS geolink_memory_state (
    state_id SMALLINT PRIMARY KEY CHECK (state_id = 1),
    version BIGINT NOT NULL CHECK (version >= 0),
    payload_json TEXT NOT NULL,
    updated_at VARCHAR(64) NOT NULL
);
