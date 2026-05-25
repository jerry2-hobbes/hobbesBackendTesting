-- Create sales_agents table for user-editable AI sales agent configuration
CREATE TABLE IF NOT EXISTS sales_agents (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    -- Foreign keys
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE UNIQUE,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,

    -- Basic info
    name TEXT NOT NULL,
    description TEXT,
    is_active BOOLEAN DEFAULT TRUE,

    -- Agent personality
    tone TEXT DEFAULT 'professional',
    response_style TEXT DEFAULT 'detailed',
    language TEXT DEFAULT 'en',
    custom_instructions TEXT,

    -- Conversation settings
    greeting_message TEXT,
    fallback_message TEXT,

    -- Content strategy (organization-based discovery)
    use_active_deck BOOLEAN DEFAULT TRUE,
    use_all_videos BOOLEAN DEFAULT TRUE,

    -- Timestamps
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Create indexes
CREATE UNIQUE INDEX idx_sales_agents_org_id ON sales_agents(organization_id);
CREATE INDEX idx_sales_agents_is_active ON sales_agents(is_active);
CREATE INDEX idx_sales_agents_created_by ON sales_agents(created_by_user_id);

-- Create updated_at trigger
CREATE OR REPLACE FUNCTION update_sales_agents_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER sales_agents_updated_at
    BEFORE UPDATE ON sales_agents
    FOR EACH ROW
    EXECUTE FUNCTION update_sales_agents_updated_at();

-- Add comment
COMMENT ON TABLE sales_agents IS 'User-editable AI sales agent configurations with one active agent per organization';
COMMENT ON COLUMN sales_agents.organization_id IS 'One agent per organization (enforced by UNIQUE constraint)';
COMMENT ON COLUMN sales_agents.tone IS 'Agent personality tone (e.g., professional, friendly, casual)';
COMMENT ON COLUMN sales_agents.response_style IS 'How the agent responds (e.g., detailed, concise, conversational)';
COMMENT ON COLUMN sales_agents.use_active_deck IS 'Whether to use the active presentation deck for this organization';
COMMENT ON COLUMN sales_agents.use_all_videos IS 'Whether to use all organization videos for context';
