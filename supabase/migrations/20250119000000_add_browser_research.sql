-- Create browser_research table
CREATE TABLE IF NOT EXISTS browser_research (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    status VARCHAR(20) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'completed', 'failed')),
    urls_researched JSON,
    storage_path TEXT,
    provider_used VARCHAR(20),
    model_used VARCHAR(100),
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    error_message TEXT,
    token_usage JSON,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- Create indexes for better query performance
CREATE INDEX IF NOT EXISTS idx_browser_research_organization_id ON browser_research(organization_id);
CREATE INDEX IF NOT EXISTS idx_browser_research_status ON browser_research(status);
CREATE INDEX IF NOT EXISTS idx_browser_research_completed_at ON browser_research(completed_at DESC);

-- Add RLS policies
ALTER TABLE browser_research ENABLE ROW LEVEL SECURITY;

-- Policy: Users can view browser research for organizations they belong to
CREATE POLICY "Users can view browser research for their organizations"
    ON browser_research FOR SELECT
    USING (
        organization_id IN (
            SELECT organization_id 
            FROM organization_members 
            WHERE user_id = auth.uid()
        )
    );

-- Policy: Only service role can insert/update/delete (for API operations)
CREATE POLICY "Service role can manage browser research"
    ON browser_research FOR ALL
    TO service_role
    USING (true)
    WITH CHECK (true);

-- Add trigger to update updated_at timestamp
CREATE OR REPLACE FUNCTION update_browser_research_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER browser_research_updated_at_trigger
    BEFORE UPDATE ON browser_research
    FOR EACH ROW
    EXECUTE FUNCTION update_browser_research_updated_at();
