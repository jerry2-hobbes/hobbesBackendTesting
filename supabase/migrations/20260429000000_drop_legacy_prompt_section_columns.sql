-- Drop legacy per-section prompt columns that have been superseded by the
-- block-based company_prompt_body / tools_policy_prompt architecture.
-- All content formerly stored in these individual columns now lives in the
-- two consolidated block columns.  No active code path reads or writes
-- these columns; they only held data from the pre-migration era.

-- ── sales_agent_prompt_configs ──────────────────────────────────────────

ALTER TABLE public.sales_agent_prompt_configs
    DROP COLUMN IF EXISTS greeting_message,
    DROP COLUMN IF EXISTS fallback_message,
    DROP COLUMN IF EXISTS product_description,
    DROP COLUMN IF EXISTS faq_content,
    DROP COLUMN IF EXISTS qualification_principles,
    DROP COLUMN IF EXISTS guardrails_content,
    DROP COLUMN IF EXISTS example_interactions,
    DROP COLUMN IF EXISTS booking_instructions,
    DROP COLUMN IF EXISTS integrations_list,
    DROP COLUMN IF EXISTS slide_talk_tracks,
    DROP COLUMN IF EXISTS demo_selection_guidance,
    DROP COLUMN IF EXISTS pricing_competitors_content,
    DROP COLUMN IF EXISTS brand_personality_content,
    DROP COLUMN IF EXISTS conversation_flow,
    DROP COLUMN IF EXISTS objection_responses;

-- ── onboarding_agent_templates ──────────────────────────────────────────

ALTER TABLE public.onboarding_agent_templates
    DROP COLUMN IF EXISTS greeting_message,
    DROP COLUMN IF EXISTS fallback_message,
    DROP COLUMN IF EXISTS product_description,
    DROP COLUMN IF EXISTS faq_content,
    DROP COLUMN IF EXISTS qualification_principles,
    DROP COLUMN IF EXISTS guardrails_content,
    DROP COLUMN IF EXISTS example_interactions,
    DROP COLUMN IF EXISTS booking_instructions,
    DROP COLUMN IF EXISTS integrations_list,
    DROP COLUMN IF EXISTS slide_talk_tracks,
    DROP COLUMN IF EXISTS conversation_flow,
    DROP COLUMN IF EXISTS objection_responses;
