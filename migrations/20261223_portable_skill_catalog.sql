-- Shared, digest-fenced catalog for portable Agent Skills.
-- Apply with a schema-owner role; runtime constructors do not execute DDL.
BEGIN;

CREATE TABLE IF NOT EXISTS geolink_portable_skills (
    skill_name VARCHAR(64) PRIMARY KEY,
    content_sha256 CHAR(64) NOT NULL
        CHECK (content_sha256 ~ '^[a-f0-9]{64}$'),
    manifest_json TEXT NOT NULL,
    skill_content TEXT,
    status VARCHAR(32) NOT NULL
        CHECK (status IN ('quarantined','approved_for_context')),
    approval_request_id VARCHAR(200),
    approval_actor_role VARCHAR(80),
    instruction_context_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    tool_permissions_json TEXT NOT NULL DEFAULT '[]'
        CHECK (tool_permissions_json = '[]'),
    network_access BOOLEAN NOT NULL DEFAULT FALSE
        CHECK (network_access = FALSE),
    code_execution BOOLEAN NOT NULL DEFAULT FALSE
        CHECK (code_execution = FALSE),
    version BIGINT NOT NULL DEFAULT 1 CHECK (version > 0),
    staged_by VARCHAR(80) NOT NULL,
    staged_at TIMESTAMPTZ NOT NULL,
    approved_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL,
    CHECK (
        (status = 'approved_for_context' AND instruction_context_enabled = TRUE)
        OR (status = 'quarantined' AND instruction_context_enabled = FALSE)
    )
);

-- Existing catalogs may predate durable content storage. NULL rows remain quarantined
-- until the source skill is re-staged and its exact digest-bound body is persisted.
ALTER TABLE geolink_portable_skills
    ADD COLUMN IF NOT EXISTS skill_content TEXT;

DO $geolink$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'ck_geolink_portable_skill_content_size'
          AND conrelid = 'geolink_portable_skills'::regclass
    ) THEN
        ALTER TABLE geolink_portable_skills
            ADD CONSTRAINT ck_geolink_portable_skill_content_size
            CHECK (skill_content IS NULL OR octet_length(skill_content) <= 131072);
    END IF;
END $geolink$;

CREATE INDEX IF NOT EXISTS idx_geolink_portable_skills_status_updated
    ON geolink_portable_skills(status, updated_at DESC);

COMMIT;
