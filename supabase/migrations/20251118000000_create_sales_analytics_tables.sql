-- Migration: Create Sales Analytics Tables
-- Description: Unified sales analytics system using session_recordings as source of truth
-- Date: 2025-11-18

-- 1. Session Sales Summary - Core sales data for each session
CREATE TABLE IF NOT EXISTS session_sales_summary (
    session_recording_id UUID PRIMARY KEY REFERENCES session_recordings(id) ON DELETE CASCADE,
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,

    -- Core fields
    primary_intent TEXT,
    summary_markdown TEXT,
    summary_plaintext TEXT,

    -- Outcome
    outcome VARCHAR(50), -- qualified | unqualified | nurture | demo_scheduled | closed_won | closed_lost
    outcome_reason TEXT,

    -- Qualification (BANT/MEDDIC)
    qualification_stage VARCHAR(50), -- lead | mql | sql | opportunity | customer
    budget_range VARCHAR(200), -- "$10k-25k annually" | "enterprise" | "not_discussed" | null
    timeline VARCHAR(200), -- "Q1 2025" | "immediate" | "3-6 months" | "evaluating" | null
    decision_maker_role VARCHAR(200), -- "VP Sales" | "CTO" | "Director Marketing" | null
    is_decision_maker BOOLEAN,

    -- Additional context
    buying_intent VARCHAR(20), -- high | medium | low | none
    engagement_level VARCHAR(30), -- very_engaged | engaged | passive | disengaged
    sentiment VARCHAR(20), -- positive | neutral | negative | mixed

    -- AI confidence & next steps
    confidence_score FLOAT, -- 0.0-1.0
    next_steps TEXT[], -- Array of recommended actions

    -- Timestamps
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- Index for faster queries
CREATE INDEX idx_sales_summary_org_id ON session_sales_summary(organization_id);
CREATE INDEX idx_sales_summary_qualification ON session_sales_summary(qualification_stage);
CREATE INDEX idx_sales_summary_outcome ON session_sales_summary(outcome);
CREATE INDEX idx_sales_summary_created_at ON session_sales_summary(created_at DESC);

-- 2. Session Conversation Timeline - Key moments in the conversation
CREATE TABLE IF NOT EXISTS session_conversation_timeline (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_recording_id UUID NOT NULL REFERENCES session_recordings(id) ON DELETE CASCADE,
    sequence_order INT NOT NULL,

    milestone_type VARCHAR(50), -- introduction | discovery | demo | objection | pricing | close
    description TEXT NOT NULL,
    timestamp_offset_s INT, -- Seconds from session start
    features_mentioned TEXT[], -- Array of features discussed at this point

    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Index for timeline ordering
CREATE INDEX idx_timeline_session_seq ON session_conversation_timeline(session_recording_id, sequence_order);

-- 3. Session Topics - What was discussed
CREATE TABLE IF NOT EXISTS session_topics (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_recording_id UUID NOT NULL REFERENCES session_recordings(id) ON DELETE CASCADE,

    topic VARCHAR(200) NOT NULL, -- "Email Marketing" | "CRM" | "Reporting Dashboard"
    interest_level VARCHAR(20), -- high | medium | low
    time_discussed_s INT, -- How long discussed
    outcome VARCHAR(50), -- needs_shown | shown | resolved | blocker

    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Index for topic queries
CREATE INDEX idx_topics_session ON session_topics(session_recording_id);
CREATE INDEX idx_topics_interest ON session_topics(interest_level);

-- 4. Session Objections - Concerns/blockers raised
CREATE TABLE IF NOT EXISTS session_objections (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_recording_id UUID NOT NULL REFERENCES session_recordings(id) ON DELETE CASCADE,

    objection_type VARCHAR(50), -- price | features | competition | timing | integration | trust
    description TEXT NOT NULL,
    severity VARCHAR(20), -- blocker | concern | question
    handled BOOLEAN DEFAULT false,
    resolution_notes TEXT,

    timestamp_offset_s INT, -- Seconds from session start
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Index for objection analysis
CREATE INDEX idx_objections_session ON session_objections(session_recording_id);
CREATE INDEX idx_objections_type ON session_objections(objection_type);
CREATE INDEX idx_objections_severity ON session_objections(severity);

-- Add RLS policies (Row Level Security)
ALTER TABLE session_sales_summary ENABLE ROW LEVEL SECURITY;
ALTER TABLE session_conversation_timeline ENABLE ROW LEVEL SECURITY;
ALTER TABLE session_topics ENABLE ROW LEVEL SECURITY;
ALTER TABLE session_objections ENABLE ROW LEVEL SECURITY;

-- Sales summary policies
CREATE POLICY "Users can view sales summary for their org" ON session_sales_summary
    FOR SELECT USING (organization_id IN (
        SELECT organization_id FROM organization_members WHERE user_id = auth.uid()
    ));

CREATE POLICY "Service role can manage sales summary" ON session_sales_summary
    FOR ALL USING (true);

-- Timeline policies
CREATE POLICY "Users can view timeline for their org sessions" ON session_conversation_timeline
    FOR SELECT USING (
        session_recording_id IN (
            SELECT id FROM session_recordings WHERE organization_id IN (
                SELECT organization_id FROM organization_members WHERE user_id = auth.uid()
            )
        )
    );

CREATE POLICY "Service role can manage timeline" ON session_conversation_timeline
    FOR ALL USING (true);

-- Topics policies
CREATE POLICY "Users can view topics for their org sessions" ON session_topics
    FOR SELECT USING (
        session_recording_id IN (
            SELECT id FROM session_recordings WHERE organization_id IN (
                SELECT organization_id FROM organization_members WHERE user_id = auth.uid()
            )
        )
    );

CREATE POLICY "Service role can manage topics" ON session_topics
    FOR ALL USING (true);

-- Objections policies
CREATE POLICY "Users can view objections for their org sessions" ON session_objections
    FOR SELECT USING (
        session_recording_id IN (
            SELECT id FROM session_recordings WHERE organization_id IN (
                SELECT organization_id FROM organization_members WHERE user_id = auth.uid()
            )
        )
    );

CREATE POLICY "Service role can manage objections" ON session_objections
    FOR ALL USING (true);

-- Create updated_at trigger for sales summary
CREATE OR REPLACE FUNCTION update_sales_summary_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER update_sales_summary_updated_at
    BEFORE UPDATE ON session_sales_summary
    FOR EACH ROW
    EXECUTE FUNCTION update_sales_summary_updated_at();
