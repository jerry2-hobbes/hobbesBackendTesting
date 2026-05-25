-- ============================================================================
-- ONBOARDING SYSTEM SCHEMA
-- ============================================================================
-- This migration creates tables for customer-managed onboarding flows
-- Supports: multiple flows, versioning, branching, questionnaires
-- ============================================================================

-- ============================================================================
-- 1. ONBOARDING FLOWS
-- ============================================================================
-- Main container for an onboarding experience
CREATE TABLE onboarding_flows (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,

    -- Identity
    name TEXT NOT NULL,
    description TEXT,
    slug TEXT NOT NULL, -- URL-friendly identifier (e.g., "new-user-tour")

    -- Configuration
    is_active BOOLEAN DEFAULT true,
    auto_start BOOLEAN DEFAULT false, -- Auto-start when widget loads?
    enable_highlight BOOLEAN DEFAULT false, -- Visual highlighting feature

    -- Appearance
    primary_color TEXT, -- Override widget color
    theme TEXT, -- 'light' | 'dark' | 'auto'

    -- Metadata
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    created_by UUID REFERENCES users(id),

    -- Constraints
    UNIQUE(organization_id, slug)
);

CREATE INDEX idx_onboarding_flows_org ON onboarding_flows(organization_id);
CREATE INDEX idx_onboarding_flows_active ON onboarding_flows(organization_id, is_active);

COMMENT ON TABLE onboarding_flows IS 'Container for onboarding experiences (e.g., "New User Tour", "Admin Setup")';


-- ============================================================================
-- 2. ONBOARDING FLOW VERSIONS
-- ============================================================================
-- Version history for flows (draft, published, archived)
CREATE TABLE onboarding_flow_versions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    flow_id UUID NOT NULL REFERENCES onboarding_flows(id) ON DELETE CASCADE,

    -- Version info
    version_number INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('draft', 'published', 'archived')),

    -- Configuration snapshot (denormalized for history)
    config JSONB NOT NULL, -- Full flow config at this version

    -- Publishing
    published_at TIMESTAMPTZ,
    published_by UUID REFERENCES users(id),

    -- Notes
    change_notes TEXT,

    -- Metadata
    created_at TIMESTAMPTZ DEFAULT NOW(),
    created_by UUID REFERENCES users(id),

    -- Constraints
    UNIQUE(flow_id, version_number)
);

CREATE INDEX idx_flow_versions_flow ON onboarding_flow_versions(flow_id);
CREATE INDEX idx_flow_versions_status ON onboarding_flow_versions(flow_id, status);

COMMENT ON TABLE onboarding_flow_versions IS 'Version history for flows with draft/published states';


-- ============================================================================
-- 3. ONBOARDING STEPS
-- ============================================================================
-- Individual steps within a flow
CREATE TABLE onboarding_steps (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    flow_id UUID NOT NULL REFERENCES onboarding_flows(id) ON DELETE CASCADE,

    -- Identity
    step_key TEXT NOT NULL, -- Unique within flow (e.g., "click-settings")
    title TEXT NOT NULL,
    description TEXT NOT NULL, -- Natural language instruction for LLM

    -- Ordering
    order_index INTEGER NOT NULL,
    parent_step_id UUID REFERENCES onboarding_steps(id), -- For nested/sub-steps

    -- Step Configuration
    text_hint TEXT, -- What text to look for (e.g., "Settings", "Add to Cart")
    success_event TEXT, -- Optional: Event name that marks completion

    -- Advanced Options
    enable_polling BOOLEAN DEFAULT false,
    polling_interval_ms INTEGER DEFAULT 500,
    polling_timeout_ms INTEGER DEFAULT 5000,

    -- Metadata (flexible for future step types)
    metadata JSONB DEFAULT '{}',

    -- Timestamps
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),

    -- Constraints
    UNIQUE(flow_id, step_key),
    UNIQUE(flow_id, order_index)
);

CREATE INDEX idx_onboarding_steps_flow ON onboarding_steps(flow_id, order_index);
CREATE INDEX idx_onboarding_steps_parent ON onboarding_steps(parent_step_id);

COMMENT ON TABLE onboarding_steps IS 'Individual steps in an onboarding flow with natural language instructions';


-- ============================================================================
-- 4. ONBOARDING CONDITIONS
-- ============================================================================
-- Branching logic for conditional flows
CREATE TABLE onboarding_conditions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    flow_id UUID NOT NULL REFERENCES onboarding_flows(id) ON DELETE CASCADE,

    -- Target
    step_id UUID NOT NULL REFERENCES onboarding_steps(id) ON DELETE CASCADE,

    -- Condition Configuration
    condition_type TEXT NOT NULL CHECK (condition_type IN (
        'question_answer',      -- Based on questionnaire response
        'user_attribute',       -- Based on user property
        'previous_step',        -- Based on previous step outcome
        'custom_event',         -- Based on custom event
        'always',               -- Always show (default)
        'never'                 -- Never show (disabled)
    )),

    -- Condition Logic (flexible JSON)
    condition_config JSONB NOT NULL,
    -- Examples:
    -- { "question_id": "uuid", "operator": "equals", "value": "option1" }
    -- { "attribute": "role", "operator": "in", "values": ["admin", "owner"] }
    -- { "step_key": "previous-step", "outcome": "completed" }

    -- Action
    action TEXT NOT NULL CHECK (action IN ('show', 'hide', 'skip')),

    -- Priority (for multiple conditions)
    priority INTEGER DEFAULT 0,

    -- Metadata
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_onboarding_conditions_flow ON onboarding_conditions(flow_id);
CREATE INDEX idx_onboarding_conditions_step ON onboarding_conditions(step_id);

COMMENT ON TABLE onboarding_conditions IS 'Conditional branching logic for showing/hiding steps';


-- ============================================================================
-- 5. ONBOARDING QUESTIONS
-- ============================================================================
-- Reusable questionnaire questions
CREATE TABLE onboarding_questions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,

    -- Identity
    question_key TEXT NOT NULL, -- Unique within org (e.g., "user-role", "company-size")
    question_text TEXT NOT NULL,
    description TEXT, -- Helper text

    -- Question Type
    question_type TEXT NOT NULL CHECK (question_type IN (
        'single_choice',    -- Radio buttons
        'multiple_choice',  -- Checkboxes
        'text_input',       -- Text field
        'text_area',        -- Long text
        'rating',           -- 1-5 stars
        'boolean'           -- Yes/No
    )),

    -- Options (for choice types)
    options JSONB, -- Array of { "value": "...", "label": "..." }

    -- Validation
    is_required BOOLEAN DEFAULT false,
    validation_rules JSONB, -- { "min_length": 5, "max_length": 100, "pattern": "..." }

    -- Reusability
    is_shared BOOLEAN DEFAULT false, -- Can be used across multiple flows?

    -- Metadata
    metadata JSONB DEFAULT '{}',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),

    -- Constraints
    UNIQUE(organization_id, question_key)
);

CREATE INDEX idx_onboarding_questions_org ON onboarding_questions(organization_id);
CREATE INDEX idx_onboarding_questions_shared ON onboarding_questions(organization_id, is_shared);

COMMENT ON TABLE onboarding_questions IS 'Reusable questionnaire questions for pre-onboarding';


-- ============================================================================
-- 6. ONBOARDING FLOW QUESTIONS (Many-to-Many)
-- ============================================================================
-- Links questions to flows (questions can be reused across flows)
CREATE TABLE onboarding_flow_questions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    flow_id UUID NOT NULL REFERENCES onboarding_flows(id) ON DELETE CASCADE,
    question_id UUID NOT NULL REFERENCES onboarding_questions(id) ON DELETE CASCADE,

    -- Ordering
    order_index INTEGER NOT NULL,

    -- Override settings (optional)
    is_required BOOLEAN, -- Override question's default
    custom_label TEXT, -- Override question text for this flow

    -- Conditional Display
    show_condition JSONB, -- When to show this question

    -- Timestamps
    created_at TIMESTAMPTZ DEFAULT NOW(),

    -- Constraints
    UNIQUE(flow_id, question_id),
    UNIQUE(flow_id, order_index)
);

CREATE INDEX idx_flow_questions_flow ON onboarding_flow_questions(flow_id, order_index);
CREATE INDEX idx_flow_questions_question ON onboarding_flow_questions(question_id);

COMMENT ON TABLE onboarding_flow_questions IS 'Links questions to flows with ordering and overrides';


-- ============================================================================
-- 7. ONBOARDING USER SESSIONS
-- ============================================================================
-- Track user progress through onboarding
CREATE TABLE onboarding_user_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    flow_id UUID NOT NULL REFERENCES onboarding_flows(id) ON DELETE CASCADE,

    -- User identification
    user_id UUID REFERENCES users(id), -- If authenticated
    anonymous_id TEXT, -- If anonymous
    session_id TEXT NOT NULL, -- Frontend session ID

    -- Progress
    current_step_id UUID REFERENCES onboarding_steps(id),
    status TEXT NOT NULL DEFAULT 'in_progress' CHECK (status IN (
        'not_started',
        'in_progress',
        'completed',
        'abandoned',
        'skipped'
    )),

    -- Completion
    started_at TIMESTAMPTZ DEFAULT NOW(),
    completed_at TIMESTAMPTZ,
    last_activity_at TIMESTAMPTZ DEFAULT NOW(),

    -- Analytics
    total_steps INTEGER,
    completed_steps INTEGER DEFAULT 0,
    time_spent_seconds INTEGER DEFAULT 0,

    -- Context
    user_agent TEXT,
    browser_info JSONB,

    -- Metadata
    metadata JSONB DEFAULT '{}'
);

CREATE INDEX idx_user_sessions_org ON onboarding_user_sessions(organization_id);
CREATE INDEX idx_user_sessions_flow ON onboarding_user_sessions(flow_id);
CREATE INDEX idx_user_sessions_user ON onboarding_user_sessions(user_id);
CREATE INDEX idx_user_sessions_status ON onboarding_user_sessions(status);
CREATE INDEX idx_user_sessions_session ON onboarding_user_sessions(session_id);

COMMENT ON TABLE onboarding_user_sessions IS 'Tracks user progress through onboarding flows';


-- ============================================================================
-- 8. ONBOARDING USER RESPONSES
-- ============================================================================
-- Store user answers to questionnaire questions
CREATE TABLE onboarding_user_responses (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES onboarding_user_sessions(id) ON DELETE CASCADE,
    question_id UUID NOT NULL REFERENCES onboarding_questions(id) ON DELETE CASCADE,

    -- Response
    answer JSONB NOT NULL, -- Flexible: string, array, number, etc.
    answered_at TIMESTAMPTZ DEFAULT NOW(),

    -- Validation
    is_valid BOOLEAN DEFAULT true,

    -- Constraints
    UNIQUE(session_id, question_id)
);

CREATE INDEX idx_user_responses_session ON onboarding_user_responses(session_id);
CREATE INDEX idx_user_responses_question ON onboarding_user_responses(question_id);

COMMENT ON TABLE onboarding_user_responses IS 'User answers to questionnaire questions';


-- ============================================================================
-- 9. ONBOARDING STEP COMPLETIONS (Event Log)
-- ============================================================================
-- Detailed log of step completions for analytics
CREATE TABLE onboarding_step_completions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES onboarding_user_sessions(id) ON DELETE CASCADE,
    step_id UUID NOT NULL REFERENCES onboarding_steps(id) ON DELETE CASCADE,

    -- Timing
    started_at TIMESTAMPTZ DEFAULT NOW(),
    completed_at TIMESTAMPTZ,
    time_spent_seconds INTEGER,

    -- Outcome
    status TEXT NOT NULL DEFAULT 'completed' CHECK (status IN (
        'started',
        'completed',
        'skipped',
        'failed'
    )),

    -- Details
    action_count INTEGER DEFAULT 0, -- How many actions taken
    error_count INTEGER DEFAULT 0, -- How many errors

    -- Metadata
    metadata JSONB DEFAULT '{}'
);

CREATE INDEX idx_step_completions_session ON onboarding_step_completions(session_id);
CREATE INDEX idx_step_completions_step ON onboarding_step_completions(step_id);
CREATE INDEX idx_step_completions_status ON onboarding_step_completions(status);

COMMENT ON TABLE onboarding_step_completions IS 'Event log of step completions for analytics';


-- ============================================================================
-- HELPER FUNCTIONS
-- ============================================================================

-- Function to get the published version of a flow
CREATE OR REPLACE FUNCTION get_published_flow_version(p_flow_id UUID)
RETURNS UUID AS $$
    SELECT id
    FROM onboarding_flow_versions
    WHERE flow_id = p_flow_id
      AND status = 'published'
    ORDER BY published_at DESC
    LIMIT 1;
$$ LANGUAGE SQL STABLE;

COMMENT ON FUNCTION get_published_flow_version IS 'Returns the latest published version ID for a flow';


-- Function to get active flow for an organization by slug
CREATE OR REPLACE FUNCTION get_active_flow(p_org_id UUID, p_slug TEXT)
RETURNS TABLE (
    flow_id UUID,
    flow_name TEXT,
    flow_config JSONB,
    steps JSONB,
    questions JSONB
) AS $$
BEGIN
    RETURN QUERY
    SELECT
        f.id as flow_id,
        f.name as flow_name,
        fv.config as flow_config,
        -- Aggregate steps
        (SELECT jsonb_agg(
            jsonb_build_object(
                'id', s.id,
                'step_key', s.step_key,
                'title', s.title,
                'description', s.description,
                'text_hint', s.text_hint,
                'order_index', s.order_index,
                'success_event', s.success_event,
                'enable_polling', s.enable_polling,
                'polling_interval_ms', s.polling_interval_ms,
                'polling_timeout_ms', s.polling_timeout_ms,
                'metadata', s.metadata
            ) ORDER BY s.order_index
        ) FROM onboarding_steps s WHERE s.flow_id = f.id) as steps,
        -- Aggregate questions
        (SELECT jsonb_agg(
            jsonb_build_object(
                'id', q.id,
                'question_key', q.question_key,
                'question_text', COALESCE(fq.custom_label, q.question_text),
                'question_type', q.question_type,
                'options', q.options,
                'is_required', COALESCE(fq.is_required, q.is_required),
                'order_index', fq.order_index
            ) ORDER BY fq.order_index
        ) FROM onboarding_flow_questions fq
        JOIN onboarding_questions q ON fq.question_id = q.id
        WHERE fq.flow_id = f.id) as questions
    FROM onboarding_flows f
    LEFT JOIN onboarding_flow_versions fv ON fv.id = get_published_flow_version(f.id)
    WHERE f.organization_id = p_org_id
      AND f.slug = p_slug
      AND f.is_active = true;
END;
$$ LANGUAGE plpgsql STABLE;

COMMENT ON FUNCTION get_active_flow IS 'Returns complete flow configuration with steps and questions';


-- ============================================================================
-- TRIGGERS
-- ============================================================================

-- Auto-update updated_at timestamps
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER update_onboarding_flows_updated_at BEFORE UPDATE ON onboarding_flows
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER update_onboarding_steps_updated_at BEFORE UPDATE ON onboarding_steps
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER update_onboarding_questions_updated_at BEFORE UPDATE ON onboarding_questions
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER update_onboarding_conditions_updated_at BEFORE UPDATE ON onboarding_conditions
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();


-- ============================================================================
-- SEED DATA (Example)
-- ============================================================================

-- Insert a sample flow (commented out - uncomment for testing)
/*
INSERT INTO onboarding_flows (organization_id, name, description, slug, auto_start, enable_highlight)
VALUES (
    'org-uuid-here',
    'New User Tour',
    'Welcome tour for new users',
    'new-user-tour',
    true,
    false
);
*/


-- ============================================================================
-- ROW LEVEL SECURITY
-- ============================================================================

-- Enable RLS on all onboarding tables
ALTER TABLE public.onboarding_flows ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.onboarding_steps ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.onboarding_questions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.onboarding_flow_questions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.onboarding_conditions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.onboarding_flow_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.onboarding_user_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.onboarding_user_responses ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.onboarding_step_completions ENABLE ROW LEVEL SECURITY;
