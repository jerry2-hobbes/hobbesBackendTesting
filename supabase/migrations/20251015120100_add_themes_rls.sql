-- Migration: Add RLS policies for themes table
-- Date: 2025-10-10
-- Description: Enable Row Level Security on themes table with organization-scoped policies

-- Enable Row Level Security
ALTER TABLE themes ENABLE ROW LEVEL SECURITY;

-- Helper function to get current user's organization
-- Note: Adjust this function based on your auth setup
CREATE OR REPLACE FUNCTION public.get_user_organization_id()
RETURNS UUID AS $$
BEGIN
    -- Assuming you have a users table with organization_id
    -- Adjust this query based on your actual schema
    RETURN (
        SELECT organization_id 
        FROM public.users 
        WHERE id = auth.uid()
    );
END;
$$ LANGUAGE plpgsql SECURITY DEFINER;

-- RLS Policies for themes table

-- Policy: Users can view themes from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies 
        WHERE schemaname = 'public' AND tablename = 'themes' 
          AND policyname = 'Users can view themes from their organization'
    ) THEN
        CREATE POLICY "Users can view themes from their organization"
            ON themes
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can insert themes for their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies 
        WHERE schemaname = 'public' AND tablename = 'themes' 
          AND policyname = 'Users can create themes for their organization'
    ) THEN
        CREATE POLICY "Users can create themes for their organization"
            ON themes
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can update themes from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies 
        WHERE schemaname = 'public' AND tablename = 'themes' 
          AND policyname = 'Users can update themes from their organization'
    ) THEN
        CREATE POLICY "Users can update themes from their organization"
            ON themes
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can delete themes from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies 
        WHERE schemaname = 'public' AND tablename = 'themes' 
          AND policyname = 'Users can delete themes from their organization'
    ) THEN
        CREATE POLICY "Users can delete themes from their organization"
            ON themes
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;
