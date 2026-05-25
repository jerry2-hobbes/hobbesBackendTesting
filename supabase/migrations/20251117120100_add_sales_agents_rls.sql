-- Migration: Add RLS policies for sales_agents table
-- Date: 2025-11-17
-- Description: Enable Row Level Security on sales_agents table with organization-scoped policies

-- Enable Row Level Security
ALTER TABLE sales_agents ENABLE ROW LEVEL SECURITY;

-- RLS Policies for sales_agents table

-- Policy: Users can view sales agents from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'sales_agents'
          AND policyname = 'Users can view sales agents from their organization'
    ) THEN
        CREATE POLICY "Users can view sales agents from their organization"
            ON sales_agents
            FOR SELECT
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can create sales agents for their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'sales_agents'
          AND policyname = 'Users can create sales agents for their organization'
    ) THEN
        CREATE POLICY "Users can create sales agents for their organization"
            ON sales_agents
            FOR INSERT
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can update sales agents from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'sales_agents'
          AND policyname = 'Users can update sales agents from their organization'
    ) THEN
        CREATE POLICY "Users can update sales agents from their organization"
            ON sales_agents
            FOR UPDATE
            USING (organization_id = public.get_user_organization_id())
            WITH CHECK (organization_id = public.get_user_organization_id());
    END IF;
END$$;

-- Policy: Users can delete sales agents from their organization
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'sales_agents'
          AND policyname = 'Users can delete sales agents from their organization'
    ) THEN
        CREATE POLICY "Users can delete sales agents from their organization"
            ON sales_agents
            FOR DELETE
            USING (organization_id = public.get_user_organization_id());
    END IF;
END$$;
