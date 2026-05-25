-- Migration: Add RLS policies for organization_videos, video_segmentations, and video_segments tables
-- Date: 2026-01-06
-- Description: Enable Row Level Security with organization-scoped policies

-- ============================================================================
-- Enable Row Level Security
-- ============================================================================
ALTER TABLE organization_videos ENABLE ROW LEVEL SECURITY;
ALTER TABLE video_segmentations ENABLE ROW LEVEL SECURITY;
ALTER TABLE video_segments ENABLE ROW LEVEL SECURITY;

-- ============================================================================
-- RLS Policies for organization_videos table
-- ============================================================================

-- Policy: Users can view videos from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'organization_videos'
          AND policyname = 'Users can view videos from their organization'
    ) THEN
        CREATE POLICY "Users can view videos from their organization"
            ON organization_videos
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can create videos for their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'organization_videos'
          AND policyname = 'Users can create videos for their organization'
    ) THEN
        CREATE POLICY "Users can create videos for their organization"
            ON organization_videos
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can update videos from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'organization_videos'
          AND policyname = 'Users can update videos from their organization'
    ) THEN
        CREATE POLICY "Users can update videos from their organization"
            ON organization_videos
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can delete videos from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'organization_videos'
          AND policyname = 'Users can delete videos from their organization'
    ) THEN
        CREATE POLICY "Users can delete videos from their organization"
            ON organization_videos
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- ============================================================================
-- RLS Policies for video_segmentations table
-- Access is determined via the linked organization_videos.organization_id
-- ============================================================================

-- Policy: Users can view video segmentations from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'video_segmentations'
          AND policyname = 'Users can view video segmentations from their organization'
    ) THEN
        CREATE POLICY "Users can view video segmentations from their organization"
            ON video_segmentations
            FOR SELECT
            USING (
                EXISTS (
                    SELECT 1 FROM organization_videos ov
                    WHERE ov.id = video_segmentations.organization_video_id
                    AND ov.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can create video segmentations for their organization's videos
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'video_segmentations'
          AND policyname = 'Users can create video segmentations for their organization'
    ) THEN
        CREATE POLICY "Users can create video segmentations for their organization"
            ON video_segmentations
            FOR INSERT
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM organization_videos ov
                    WHERE ov.id = organization_video_id
                    AND ov.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can update video segmentations from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'video_segmentations'
          AND policyname = 'Users can update video segmentations from their organization'
    ) THEN
        CREATE POLICY "Users can update video segmentations from their organization"
            ON video_segmentations
            FOR UPDATE
            USING (
                EXISTS (
                    SELECT 1 FROM organization_videos ov
                    WHERE ov.id = video_segmentations.organization_video_id
                    AND ov.organization_id = public.get_user_organization_id()
                )
            )
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM organization_videos ov
                    WHERE ov.id = organization_video_id
                    AND ov.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can delete video segmentations from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'video_segmentations'
          AND policyname = 'Users can delete video segmentations from their organization'
    ) THEN
        CREATE POLICY "Users can delete video segmentations from their organization"
            ON video_segmentations
            FOR DELETE
            USING (
                EXISTS (
                    SELECT 1 FROM organization_videos ov
                    WHERE ov.id = video_segmentations.organization_video_id
                    AND ov.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- ============================================================================
-- RLS Policies for video_segments table
-- Access is determined via the linked organization_videos.organization_id
-- ============================================================================

-- Policy: Users can view video segments from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'video_segments'
          AND policyname = 'Users can view video segments from their organization'
    ) THEN
        CREATE POLICY "Users can view video segments from their organization"
            ON video_segments
            FOR SELECT
            USING (
                EXISTS (
                    SELECT 1 FROM organization_videos ov
                    WHERE ov.id = video_segments.organization_video_id
                    AND ov.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can create video segments for their organization's videos
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'video_segments'
          AND policyname = 'Users can create video segments for their organization'
    ) THEN
        CREATE POLICY "Users can create video segments for their organization"
            ON video_segments
            FOR INSERT
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM organization_videos ov
                    WHERE ov.id = organization_video_id
                    AND ov.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can update video segments from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'video_segments'
          AND policyname = 'Users can update video segments from their organization'
    ) THEN
        CREATE POLICY "Users can update video segments from their organization"
            ON video_segments
            FOR UPDATE
            USING (
                EXISTS (
                    SELECT 1 FROM organization_videos ov
                    WHERE ov.id = video_segments.organization_video_id
                    AND ov.organization_id = public.get_user_organization_id()
                )
            )
            WITH CHECK (
                EXISTS (
                    SELECT 1 FROM organization_videos ov
                    WHERE ov.id = organization_video_id
                    AND ov.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

-- Policy: Users can delete video segments from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'video_segments'
          AND policyname = 'Users can delete video segments from their organization'
    ) THEN
        CREATE POLICY "Users can delete video segments from their organization"
            ON video_segments
            FOR DELETE
            USING (
                EXISTS (
                    SELECT 1 FROM organization_videos ov
                    WHERE ov.id = video_segments.organization_video_id
                    AND ov.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;
