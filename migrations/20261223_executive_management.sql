-- Explicit operator-applied schema for executive cycles and workforce review.
-- Runtime constructors do not execute DDL. Apply with a schema-owner role.
BEGIN;

CREATE TABLE IF NOT EXISTS geolink_executive_cycles (
    cycle_id VARCHAR(160) PRIMARY KEY,
    content_hash VARCHAR(64) NOT NULL,
    cycle_json TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_geolink_executive_cycles_created
    ON geolink_executive_cycles(created_at DESC);

CREATE TABLE IF NOT EXISTS geolink_workforce_proposals (
    proposal_id VARCHAR(160) PRIMARY KEY,
    content_hash VARCHAR(64) NOT NULL,
    proposal_json TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_geolink_workforce_proposals_created
    ON geolink_workforce_proposals(created_at DESC, proposal_id ASC);

CREATE TABLE IF NOT EXISTS geolink_executive_dispatches (
    cycle_id VARCHAR(160) PRIMARY KEY
        REFERENCES geolink_executive_cycles(cycle_id) ON DELETE RESTRICT,
    content_hash VARCHAR(64) NOT NULL,
    dispatch_json TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_geolink_executive_dispatches_created
    ON geolink_executive_dispatches(created_at DESC);

CREATE TABLE IF NOT EXISTS geolink_workforce_lifecycle_heads (
    proposal_id VARCHAR(160) PRIMARY KEY
        REFERENCES geolink_workforce_proposals(proposal_id) ON DELETE RESTRICT,
    status VARCHAR(32) NOT NULL CHECK (
        status IN ('proposed','changes_requested','rejected','staging_approved','retraining','retired')
    ),
    last_sequence INTEGER NOT NULL CHECK (last_sequence >= 0),
    last_hash VARCHAR(64) NOT NULL
);

CREATE TABLE IF NOT EXISTS geolink_workforce_lifecycle_events (
    event_id VARCHAR(160) PRIMARY KEY,
    proposal_id VARCHAR(160) NOT NULL
        REFERENCES geolink_workforce_proposals(proposal_id) ON DELETE RESTRICT,
    sequence INTEGER NOT NULL CHECK (sequence > 0),
    action VARCHAR(40) NOT NULL CHECK (
        action IN ('request_changes','reject','approve_staging','start_retraining','retire')
    ),
    resulting_status VARCHAR(32) NOT NULL CHECK (
        resulting_status IN ('changes_requested','rejected','staging_approved','retraining','retired')
    ),
    actor_id VARCHAR(200) NOT NULL,
    receipt_id VARCHAR(200) NOT NULL,
    receipt_hash VARCHAR(64) NOT NULL,
    previous_hash VARCHAR(64) NOT NULL,
    event_hash VARCHAR(64) NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(proposal_id, sequence)
);
CREATE INDEX IF NOT EXISTS idx_geolink_workforce_lifecycle_events_proposal
    ON geolink_workforce_lifecycle_events(proposal_id, sequence);

COMMIT;
