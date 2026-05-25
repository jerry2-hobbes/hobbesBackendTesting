-- Knowledge gap classification refinement + training-session resolution wiring.
--
-- Two related schema changes shipped together:
--
-- 1. Adds 'config_change' to the knowledge_gap_resolution_type enum,
--    splitting the previous catch-all 'other' into two distinct buckets:
--      - other          — gap is fixed by adding/refreshing knowledge content
--                         (videos, decks, documentation).
--      - config_change  — gap is fixed by updating runtime configuration
--                         (integrations, toggles, credentials, settings).
--    The classifier prompt and frontend filter are updated to surface this
--    distinction; existing rows keep their current value and migrate naturally
--    on the next consolidation pass per the existing merge rule.
--
-- 2. Wires knowledge gap resolution to onboarding training sessions. When an
--    `unanswered_question` gap is opened in the platform-side training
--    modal, the new session records the gap id(s) it is resolving. On
--    session completion (review confirm or legacy /complete), the linked
--    gaps are marked resolved with training-session attribution.
--
-- Safe to combine in one migration on PG 12+: ALTER TYPE ADD VALUE is
-- allowed inside a transaction; the only restriction is that the new value
-- can't be USED in the same transaction. Nothing in this migration
-- references the new 'config_change' value, so the rule is not exercised.
-- All column additions are nullable / additive; existing rows remain valid.
-- ON DELETE SET NULL on the FK so historical resolved rows survive cleanup
-- rather than cascading — matches the pattern of existing resolved_by_*
-- columns on knowledge_gap_summaries.

ALTER TYPE knowledge_gap_resolution_type ADD VALUE IF NOT EXISTS 'config_change';

ALTER TABLE knowledge_gap_summaries
    ADD COLUMN IF NOT EXISTS resolved_by_training_session_id UUID
        REFERENCES onboarding_interviewer_sessions(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_kg_summaries_resolved_by_training_session
    ON knowledge_gap_summaries(resolved_by_training_session_id)
    WHERE resolved_by_training_session_id IS NOT NULL;

-- Tracks which knowledge gaps a focused training session is resolving.
-- JSONB array of UUID strings. Read in ReviewService.confirm_review and
-- public_complete_interview to mark gaps resolved on session completion.
ALTER TABLE onboarding_interviewer_sessions
    ADD COLUMN IF NOT EXISTS resolving_gap_summary_ids JSONB;
