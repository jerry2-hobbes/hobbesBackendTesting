-- Migration: Add RLS policies for presentation tables
-- Date: 2025-11-13
-- Description: Enable Row Level Security on presentation_decks and presentation_slides tables

-- Enable Row Level Security
ALTER TABLE presentation_decks ENABLE ROW LEVEL SECURITY;
ALTER TABLE presentation_slides ENABLE ROW LEVEL SECURITY;

-- RLS Policies for presentation_decks table

-- Policy: Users can view decks from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'presentation_decks'
          AND policyname = 'Users can view decks from their organization'
    ) THEN
        CREATE POLICY "Users can view decks from their organization"
            ON presentation_decks
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can insert decks for their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'presentation_decks'
          AND policyname = 'Users can create decks for their organization'
    ) THEN
        CREATE POLICY "Users can create decks for their organization"
            ON presentation_decks
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can update decks from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'presentation_decks'
          AND policyname = 'Users can update decks from their organization'
    ) THEN
        CREATE POLICY "Users can update decks from their organization"
            ON presentation_decks
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can delete decks from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'presentation_decks'
          AND policyname = 'Users can delete decks from their organization'
    ) THEN
        CREATE POLICY "Users can delete decks from their organization"
            ON presentation_decks
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- RLS Policies for presentation_slides table

-- Policy: Users can view slides from decks in their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'presentation_slides'
          AND policyname = 'Users can view slides from their organization decks'
    ) THEN
        CREATE POLICY "Users can view slides from their organization decks"
            ON presentation_slides
            FOR SELECT
            USING (
                deck_id IN (
                    SELECT id FROM presentation_decks
                    WHERE organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can insert slides for their organization's decks
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'presentation_slides'
          AND policyname = 'Users can create slides for their organization decks'
    ) THEN
        CREATE POLICY "Users can create slides for their organization decks"
            ON presentation_slides
            FOR INSERT
            WITH CHECK (
                deck_id IN (
                    SELECT id FROM presentation_decks
                    WHERE organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can update slides from their organization's decks
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'presentation_slides'
          AND policyname = 'Users can update slides from their organization decks'
    ) THEN
        CREATE POLICY "Users can update slides from their organization decks"
            ON presentation_slides
            FOR UPDATE
            USING (
                deck_id IN (
                    SELECT id FROM presentation_decks
                    WHERE organization_id = public.get_user_organization_id()
                )
            )
            WITH CHECK (
                deck_id IN (
                    SELECT id FROM presentation_decks
                    WHERE organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can delete slides from their organization's decks
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'presentation_slides'
          AND policyname = 'Users can delete slides from their organization decks'
    ) THEN
        CREATE POLICY "Users can delete slides from their organization decks"
            ON presentation_slides
            FOR DELETE
            USING (
                deck_id IN (
                    SELECT id FROM presentation_decks
                    WHERE organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;
