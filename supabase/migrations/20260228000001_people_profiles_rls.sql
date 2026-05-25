-- Migration: People Profiles RLS Policies
-- Description: Row Level Security for people_profiles table
-- Date: 2026-02-28

BEGIN;

ALTER TABLE people_profiles ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Users can view people profiles for their org" ON people_profiles
    FOR SELECT USING (organization_id IN (
        SELECT organization_id FROM organization_members WHERE user_id = auth.uid()
    ));

CREATE POLICY "Service role can manage people profiles" ON people_profiles
    FOR ALL USING (true);

COMMIT;
