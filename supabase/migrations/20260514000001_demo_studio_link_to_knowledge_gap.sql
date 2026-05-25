-- Demo Studio ↔ Knowledge Gap linkage.
--
-- Allows a managed Demo Studio recording session to be launched from a
-- knowledge gap and remembered as such. The knowledge-gap capture service
-- reads this column to surface in-flight / processing / ready states on the
-- gap detail panel, and the Demo Studio session list renders a
-- "From knowledge gap" badge when set.
--
-- ON DELETE SET NULL so a gap deletion does not cascade-delete the session
-- (which may have produced an OrganizationVideo and audit history).
-- Mirrors the ON DELETE SET NULL pattern of the existing organization_video_id
-- FK on the same table.
--
-- Additive: nullable, no default, no backfill. Every existing row remains
-- valid.
--
-- Indexes:
--   1. Partial index on linked_knowledge_gap_summary_id for the capture
--      service's lookup (most-recent session linked to a given gap).
--   2. Partial index on organization_video_id. The column has existed since
--      20260324000003_create_demo_studio_tables.sql but never had a covering
--      index (Postgres does not auto-create indexes on FKs). Needed for the
--      provenance lookup `SELECT session WHERE organization_video_id = ?`
--      that resolves a gap back to its capture. IF NOT EXISTS is kept as
--      defensive practice even though the index does not exist today.

ALTER TABLE demo_recording_sessions
    ADD COLUMN IF NOT EXISTS linked_knowledge_gap_summary_id UUID
        REFERENCES knowledge_gap_summaries(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_demo_recording_sessions_linked_kg_summary
    ON demo_recording_sessions(linked_knowledge_gap_summary_id)
    WHERE linked_knowledge_gap_summary_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_demo_recording_sessions_organization_video_id
    ON demo_recording_sessions(organization_video_id)
    WHERE organization_video_id IS NOT NULL;
