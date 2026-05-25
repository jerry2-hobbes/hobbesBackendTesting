-- Migration: Create onboarding interviewer tables
-- Date: 2026-02-05
-- Description: Create tables for the onboarding interviewer agent system
-- Tables: onboarding_interviewer_sessions, onboarding_interviewer_assets,
--         onboarding_interviewer_entries, onboarding_agent_templates

-- ============================================================================
-- 1. ONBOARDING INTERVIEWER SESSIONS
-- ============================================================================
-- Main session tracking for onboarding interviews
CREATE TABLE IF NOT EXISTS onboarding_interviewer_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    created_by_user_id UUID REFERENCES users(id) ON DELETE SET NULL,

    -- Session phase tracking
    phase TEXT NOT NULL DEFAULT 'asset_upload' CHECK (phase IN (
        'asset_upload',
        'processing',
        'planning',
        'interviewing',
        'generating',
        'completed',
        'failed'
    )),

    -- Asset processing progress
    assets_processed_count INTEGER DEFAULT 0,
    assets_total_count INTEGER DEFAULT 0,

    -- Interview planning
    interview_rubric JSONB,  -- structured interview plan with topics, questions
    current_topic_index INTEGER DEFAULT 0,
    total_topics INTEGER DEFAULT 0,
    field_confidence JSONB DEFAULT '{}',  -- {"product_description": 0.85, ...}

    -- Generation output
    generated_config JSONB,  -- final template output
    applied_to_template_id UUID,  -- FK added after template table creation

    -- Error handling
    error_message TEXT,

    -- Timestamps
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- Create indexes
CREATE INDEX idx_onboarding_sessions_org ON onboarding_interviewer_sessions(organization_id);
CREATE INDEX idx_onboarding_sessions_phase ON onboarding_interviewer_sessions(phase);
CREATE INDEX idx_onboarding_sessions_created_by ON onboarding_interviewer_sessions(created_by_user_id);

-- Add updated_at trigger (reuse existing function)
CREATE TRIGGER onboarding_sessions_updated_at
    BEFORE UPDATE ON onboarding_interviewer_sessions
    FOR EACH ROW
    EXECUTE FUNCTION update_updated_at_column();

COMMENT ON TABLE onboarding_interviewer_sessions IS 'Main session tracking for onboarding interviewer agent';
COMMENT ON COLUMN onboarding_interviewer_sessions.phase IS 'Current phase: asset_upload | processing | planning | interviewing | generating | completed | failed';
COMMENT ON COLUMN onboarding_interviewer_sessions.interview_rubric IS 'Structured interview plan with topics and questions';
COMMENT ON COLUMN onboarding_interviewer_sessions.field_confidence IS 'Confidence scores per template field (0.0 - 1.0)';


-- ============================================================================
-- 2. ONBOARDING INTERVIEWER ASSETS
-- ============================================================================
-- Uploaded assets (PPTX, videos, URLs) for processing
CREATE TABLE IF NOT EXISTS onboarding_interviewer_assets (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES onboarding_interviewer_sessions(id) ON DELETE CASCADE,

    -- Asset type and source
    asset_type TEXT NOT NULL CHECK (asset_type IN ('sales_deck', 'video', 'url')),
    presentation_deck_id UUID REFERENCES presentation_decks(id) ON DELETE SET NULL,  -- For PPTX only
    filename TEXT,
    storage_path TEXT,  -- Nullable (NULL for videos - discarded after processing)
    url TEXT,  -- For URL assets AND video source URLs

    -- File metadata
    file_size_bytes INTEGER,

    -- Processing status
    processing_status TEXT DEFAULT 'pending' CHECK (processing_status IN (
        'pending',
        'processing',
        'completed',
        'failed'
    )),
    processing_error TEXT,

    -- Extracted data
    extracted_content JSONB,  -- raw extracted text/data
    facets JSONB,  -- structured facets (Clio-style)

    -- Timestamps
    created_at TIMESTAMPTZ DEFAULT NOW(),
    processed_at TIMESTAMPTZ
);

-- Create indexes
CREATE INDEX idx_onboarding_assets_session ON onboarding_interviewer_assets(session_id);
CREATE INDEX idx_onboarding_assets_type ON onboarding_interviewer_assets(asset_type);
CREATE INDEX idx_onboarding_assets_status ON onboarding_interviewer_assets(processing_status);
CREATE INDEX idx_onboarding_assets_deck ON onboarding_interviewer_assets(presentation_deck_id);

COMMENT ON TABLE onboarding_interviewer_assets IS 'Uploaded assets for onboarding processing (PPTX, videos, URLs)';
COMMENT ON COLUMN onboarding_interviewer_assets.asset_type IS 'Type: sales_deck (PPTX) | video | url';
COMMENT ON COLUMN onboarding_interviewer_assets.storage_path IS 'NULL for videos (deleted after processing)';
COMMENT ON COLUMN onboarding_interviewer_assets.facets IS 'Structured business/product information extracted from asset';


-- ============================================================================
-- 3. ONBOARDING INTERVIEWER ENTRIES
-- ============================================================================
-- Interview conversation history
CREATE TABLE IF NOT EXISTS onboarding_interviewer_entries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES onboarding_interviewer_sessions(id) ON DELETE CASCADE,

    -- Message content
    speaker TEXT NOT NULL CHECK (speaker IN ('interviewer', 'user')),
    content TEXT NOT NULL,

    -- Topic tracking
    topic_id TEXT,  -- which topic this belongs to
    question_type TEXT CHECK (question_type IN (
        'initial',
        'follow_up',
        'clarification',
        'transition'
    )),

    -- Analysis
    extracted_insights JSONB,  -- key information extracted from response
    confidence_updates JSONB,  -- which fields got confidence boosts

    -- Ordering
    sequence_number INTEGER NOT NULL,

    -- Timestamps
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Create indexes
CREATE INDEX idx_onboarding_entries_session ON onboarding_interviewer_entries(session_id);
CREATE INDEX idx_onboarding_entries_sequence ON onboarding_interviewer_entries(session_id, sequence_number);
CREATE INDEX idx_onboarding_entries_topic ON onboarding_interviewer_entries(topic_id);

COMMENT ON TABLE onboarding_interviewer_entries IS 'Interview conversation history for onboarding sessions';
COMMENT ON COLUMN onboarding_interviewer_entries.speaker IS 'Who sent the message: interviewer | user';
COMMENT ON COLUMN onboarding_interviewer_entries.extracted_insights IS 'Key information extracted from user responses';
COMMENT ON COLUMN onboarding_interviewer_entries.confidence_updates IS 'Fields that received confidence boosts from this entry';


-- ============================================================================
-- 4. ONBOARDING AGENT TEMPLATES
-- ============================================================================
-- Generated agent templates (replica of SalesAgent structure)
CREATE TABLE IF NOT EXISTS onboarding_agent_templates (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    onboarding_session_id UUID NOT NULL REFERENCES onboarding_interviewer_sessions(id) ON DELETE CASCADE UNIQUE,

    -- ========================================
    -- REPLICA OF SALESAGENT FIELDS
    -- ========================================

    -- Basic info
    name TEXT NOT NULL,
    description TEXT,

    -- Agent personality
    tone TEXT DEFAULT 'professional',
    response_style TEXT DEFAULT 'detailed',
    language TEXT DEFAULT 'en',
    custom_instructions TEXT,

    -- Conversation settings
    greeting_message TEXT,
    fallback_message TEXT,

    -- White-label identity fields
    agent_name TEXT,
    company_name TEXT,
    product_description TEXT,
    contact_email TEXT,
    recap_email TEXT,

    -- White-label content section fields
    faq_content TEXT,
    conversation_flow TEXT,
    qualification_principles TEXT,
    guardrails_content TEXT,
    example_interactions TEXT,

    -- Additional white-label fields
    booking_instructions TEXT,
    integrations_list TEXT,
    objection_responses TEXT,
    calendar_link TEXT,
    slide_talk_tracks TEXT,

    -- Entry modal customization
    entry_modal_logo_url TEXT,
    entry_modal_title TEXT,
    entry_modal_description TEXT,
    entry_modal_button_text TEXT,
    background_screenshot_url TEXT,

    -- ========================================
    -- ONBOARDING-SPECIFIC FIELDS
    -- ========================================

    -- Confidence tracking
    field_confidence JSONB,  -- confidence per field (0.0 - 1.0)

    -- Status workflow
    status TEXT DEFAULT 'draft' CHECK (status IN (
        'draft',
        'ready_for_review',
        'approved',
        'applied'
    )),

    -- Application tracking
    applied_to_sales_agent_id UUID REFERENCES sales_agents(id) ON DELETE SET NULL,
    applied_at TIMESTAMPTZ,

    -- Timestamps
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- Create indexes
CREATE INDEX idx_onboarding_templates_session ON onboarding_agent_templates(onboarding_session_id);
CREATE INDEX idx_onboarding_templates_status ON onboarding_agent_templates(status);
CREATE INDEX idx_onboarding_templates_applied ON onboarding_agent_templates(applied_to_sales_agent_id);

-- Add updated_at trigger
CREATE TRIGGER onboarding_templates_updated_at
    BEFORE UPDATE ON onboarding_agent_templates
    FOR EACH ROW
    EXECUTE FUNCTION update_updated_at_column();

COMMENT ON TABLE onboarding_agent_templates IS 'Generated agent configuration templates from onboarding interview';
COMMENT ON COLUMN onboarding_agent_templates.field_confidence IS 'Confidence score per field (0.0 - 1.0)';
COMMENT ON COLUMN onboarding_agent_templates.status IS 'Workflow status: draft | ready_for_review | approved | applied';


-- ============================================================================
-- 5. ADD FK CONSTRAINT FOR SESSIONS -> TEMPLATES
-- ============================================================================
-- Now that both tables exist, add the FK constraint
ALTER TABLE onboarding_interviewer_sessions
    ADD CONSTRAINT fk_sessions_applied_template
    FOREIGN KEY (applied_to_template_id)
    REFERENCES onboarding_agent_templates(id)
    ON DELETE SET NULL;

CREATE INDEX idx_onboarding_sessions_template ON onboarding_interviewer_sessions(applied_to_template_id);
