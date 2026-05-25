-- Track the prompt version produced by the auto-regeneration that fires on
-- gap-resolution training sessions, so the resolved-banner UI can render a
-- prior→after diff modal exactly the way it does for prompt-update-resolved
-- gaps today.
--
-- The existing ``resolved_by_prompt_version_id`` column is reserved for the
-- optimizer-driven "Resolve via prompt update" flow (which has different
-- resolution semantics — admin reviewed the diff before applying). Mixing
-- both attributions in the same field would muddle the resolved-banner UX
-- where "View prompt changes" and "View training session" mean different
-- things, so this is a sibling column rather than overloading the existing
-- one.
--
-- Nullable + ON DELETE SET NULL mirrors every other resolved-by-* column on
-- this table so historical rows survive prompt-version cleanup rather than
-- cascading.

ALTER TABLE knowledge_gap_summaries
    ADD COLUMN IF NOT EXISTS auto_regen_prompt_version_id UUID
        REFERENCES prompt_version_metadata(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_kg_summaries_auto_regen_prompt_version
    ON knowledge_gap_summaries(auto_regen_prompt_version_id)
    WHERE auto_regen_prompt_version_id IS NOT NULL;
