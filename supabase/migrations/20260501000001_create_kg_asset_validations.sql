-- Migration: Create knowledge_gap_asset_validations table
-- Date: 2026-05-01
-- Description: Cache table for LLM validation results of (knowledge gap, asset)
--   pairs. The cache is invalidated by JSONB equality on
--   ``asset_version_snapshot`` rather than time, so a re-processed video or
--   re-extracted deck triggers fresh validation while stable content reuses
--   prior results to avoid redundant Claude calls.
--
--   Polymorphic asset reference: exactly one of ``organization_video_id`` or
--   ``presentation_deck_id`` is non-null, enforced by a CHECK constraint and
--   keyed by ``asset_type``. Both FKs use ON DELETE CASCADE since cache rows
--   for a deleted asset are never useful.
--
--   ``validated_by_user_id`` is nullable with ON DELETE SET NULL so historical
--   validation rows survive user deletion, matching the existing
--   resolved_by_user_id convention on knowledge_gap_summaries.

CREATE TABLE IF NOT EXISTS knowledge_gap_asset_validations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL
        REFERENCES organizations(id) ON DELETE CASCADE,
    summary_id UUID NOT NULL
        REFERENCES knowledge_gap_summaries(id) ON DELETE CASCADE,
    asset_type TEXT NOT NULL
        CHECK (asset_type IN ('video', 'presentation_deck')),
    organization_video_id UUID NULL
        REFERENCES organization_videos(id) ON DELETE CASCADE,
    presentation_deck_id UUID NULL
        REFERENCES presentation_decks(id) ON DELETE CASCADE,
    verdict TEXT NOT NULL
        CHECK (verdict IN ('addresses', 'partial', 'not_relevant')),
    confidence FLOAT NOT NULL
        CHECK (confidence >= 0 AND confidence <= 1),
    snippets JSONB NOT NULL DEFAULT '[]'::jsonb,
    rationale TEXT NOT NULL DEFAULT '',
    asset_version_snapshot JSONB NOT NULL,
    validated_by_user_id UUID NULL
        REFERENCES users(id) ON DELETE SET NULL,
    validated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),

    CONSTRAINT exactly_one_asset_fk CHECK (
        (asset_type = 'video'
            AND organization_video_id IS NOT NULL
            AND presentation_deck_id IS NULL)
        OR
        (asset_type = 'presentation_deck'
            AND presentation_deck_id IS NOT NULL
            AND organization_video_id IS NULL)
    )
);

-- Unique by (summary, asset) so UPSERT on revalidation has a clean target.
-- Partial indexes scoped to the populated FK column.
CREATE UNIQUE INDEX IF NOT EXISTS uq_kgav_summary_video
    ON knowledge_gap_asset_validations(summary_id, organization_video_id)
    WHERE organization_video_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_kgav_summary_deck
    ON knowledge_gap_asset_validations(summary_id, presentation_deck_id)
    WHERE presentation_deck_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_kgav_org_id
    ON knowledge_gap_asset_validations(organization_id);

CREATE INDEX IF NOT EXISTS idx_kgav_summary_id
    ON knowledge_gap_asset_validations(summary_id);

-- updated_at trigger — reuses the helper from the original KG migration.
DROP TRIGGER IF EXISTS kg_asset_validations_updated_at ON knowledge_gap_asset_validations;
CREATE TRIGGER kg_asset_validations_updated_at
    BEFORE UPDATE ON knowledge_gap_asset_validations
    FOR EACH ROW
    EXECUTE FUNCTION update_knowledge_gap_updated_at();

-- ═══════════════════════════════════════════════════════════════
-- Row Level Security — mirrors knowledge_gap_summaries policies
-- ═══════════════════════════════════════════════════════════════

ALTER TABLE knowledge_gap_asset_validations ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_asset_validations'
          AND policyname = 'Users can view kg asset validations from their organization'
    ) THEN
        CREATE POLICY "Users can view kg asset validations from their organization"
            ON knowledge_gap_asset_validations
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_asset_validations'
          AND policyname = 'Users can create kg asset validations for their organization'
    ) THEN
        CREATE POLICY "Users can create kg asset validations for their organization"
            ON knowledge_gap_asset_validations
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_asset_validations'
          AND policyname = 'Users can update kg asset validations from their organization'
    ) THEN
        CREATE POLICY "Users can update kg asset validations from their organization"
            ON knowledge_gap_asset_validations
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'knowledge_gap_asset_validations'
          AND policyname = 'Users can delete kg asset validations from their organization'
    ) THEN
        CREATE POLICY "Users can delete kg asset validations from their organization"
            ON knowledge_gap_asset_validations
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

COMMENT ON TABLE knowledge_gap_asset_validations IS
    'Cache of LLM validation results for (knowledge gap, asset) pairs. Invalidated by asset_version_snapshot inequality.';
COMMENT ON COLUMN knowledge_gap_asset_validations.asset_version_snapshot IS
    'JSONB snapshot of asset version markers at validation time (timestamps + counts). Cache is hit only when current snapshot equals stored.';
COMMENT ON COLUMN knowledge_gap_asset_validations.verdict IS
    'addresses | partial | not_relevant. Only successful Claude responses are persisted; transient failures never write a row.';
COMMENT ON COLUMN knowledge_gap_asset_validations.snippets IS
    'List of {text, source_location} grounding snippets cited by the LLM. Capped at 5 server-side.';
