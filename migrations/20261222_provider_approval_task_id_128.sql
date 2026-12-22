-- GeoLink provider-approval task identity expansion.
-- Operator-applied migration: never execute DDL implicitly from a worker or admin CLI.
-- Run during a controlled maintenance window with a PostgreSQL schema-owner role.
BEGIN;
ALTER TABLE geolink_provider_approvals
    ALTER COLUMN task_id TYPE VARCHAR(128);
COMMIT;
