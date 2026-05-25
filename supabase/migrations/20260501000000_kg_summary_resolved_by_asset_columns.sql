-- Migration: Add asset-attribution columns to knowledge_gap_summaries
-- Date: 2026-05-01
-- Description: When a gap is resolved by attaching a knowledge source
--   (organization video or presentation deck), record which asset closed it.
--   Both columns are nullable so existing summaries and prompt-update /
--   manual resolutions stay valid. ON DELETE SET NULL mirrors the existing
--   resolved_by_user_id / resolved_by_prompt_version_id convention so
--   historical resolved rows survive asset deletion rather than cascading.

ALTER TABLE knowledge_gap_summaries
    ADD COLUMN IF NOT EXISTS resolved_by_organization_video_id UUID NULL
        REFERENCES organization_videos(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS resolved_by_presentation_deck_id UUID NULL
        REFERENCES presentation_decks(id) ON DELETE SET NULL;

-- Partial indexes — only index rows that were actually resolved by an
-- asset, so the indexes stay small relative to the summaries table.
CREATE INDEX IF NOT EXISTS idx_kgs_resolved_by_video
    ON knowledge_gap_summaries(resolved_by_organization_video_id)
    WHERE resolved_by_organization_video_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_kgs_resolved_by_deck
    ON knowledge_gap_summaries(resolved_by_presentation_deck_id)
    WHERE resolved_by_presentation_deck_id IS NOT NULL;

COMMENT ON COLUMN knowledge_gap_summaries.resolved_by_organization_video_id IS
    'Set when a gap was resolved by attaching an organization video. Nullable.';
COMMENT ON COLUMN knowledge_gap_summaries.resolved_by_presentation_deck_id IS
    'Set when a gap was resolved by attaching a presentation deck. Nullable.';
