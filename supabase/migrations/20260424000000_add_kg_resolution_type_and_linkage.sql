-- Classification + prompt-update-resolution linkage for knowledge gap summaries.
--
-- Covers:
--   §3 resolution_type classification  (resolution_type, resolution_type_confidence)
--   §6 State 5 signal                  (last_prompt_update_outcome)
--   §8 resolution linkage FKs          (resolved_by_user_id, resolved_by_prompt_version_id,
--                                       resolved_by_optimization_batch_id)
--
-- All new columns are nullable — existing rows and manually-resolved rows remain valid.
-- ON DELETE SET NULL on every FK so historical rows survive cleanup operations.
-- `status` column is VARCHAR(32) (see db/models/knowledge_gap.py), so the new
-- `resolving_via_prompt` transient value is a code-only change and needs no
-- migration clause here.

-- Resolution type enum. Start with two values; extend later via ALTER TYPE ADD VALUE
-- when knowledge_base / demo_recording / config_change flows ship.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'knowledge_gap_resolution_type') THEN
        CREATE TYPE knowledge_gap_resolution_type AS ENUM (
            'prompt_update',
            'other'
        );
    END IF;
END$$;

ALTER TABLE knowledge_gap_summaries
    ADD COLUMN IF NOT EXISTS resolution_type knowledge_gap_resolution_type,
    ADD COLUMN IF NOT EXISTS resolution_type_confidence REAL
        CHECK (resolution_type_confidence IS NULL
               OR (resolution_type_confidence >= 0 AND resolution_type_confidence <= 1)),
    ADD COLUMN IF NOT EXISTS resolved_by_user_id UUID
        REFERENCES users(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS resolved_by_prompt_version_id UUID
        REFERENCES prompt_version_metadata(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS resolved_by_optimization_batch_id UUID
        REFERENCES eval_simulation_batches(id) ON DELETE SET NULL,
    -- Outcome of the most recent prompt-update attempt for this gap. Populated
    -- by terminal-reconciliation on workflow_complete_no_changes / failed, and
    -- cleared on a new attempt start or a successful resolution. Drives State
    -- 5 on the Active Gaps detail panel.
    ADD COLUMN IF NOT EXISTS last_prompt_update_outcome JSONB;

-- Partial index: the KG "Active Gaps" tab is the only surface that filters by
-- resolution_type today. Drop the WHERE clause later if a historical filter UI
-- is added.
CREATE INDEX IF NOT EXISTS idx_kg_summaries_org_resolution_type
    ON knowledge_gap_summaries(organization_id, resolution_type)
    WHERE status = 'active';

CREATE INDEX IF NOT EXISTS idx_kg_summaries_resolved_by_prompt_version
    ON knowledge_gap_summaries(resolved_by_prompt_version_id)
    WHERE resolved_by_prompt_version_id IS NOT NULL;
