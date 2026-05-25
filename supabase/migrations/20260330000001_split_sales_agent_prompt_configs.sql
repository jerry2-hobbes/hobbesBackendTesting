CREATE TABLE IF NOT EXISTS public.sales_agent_prompt_configs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    sales_agent_id UUID NOT NULL UNIQUE REFERENCES public.sales_agents(id) ON DELETE CASCADE,
    tone TEXT NOT NULL DEFAULT 'professional',
    response_style TEXT NOT NULL DEFAULT 'detailed',
    language TEXT NOT NULL DEFAULT 'en',
    custom_instructions TEXT,
    greeting_message TEXT,
    fallback_message TEXT,
    use_active_deck BOOLEAN NOT NULL DEFAULT TRUE,
    use_all_videos BOOLEAN NOT NULL DEFAULT TRUE,
    use_documentation BOOLEAN NOT NULL DEFAULT FALSE,
    documentation_instructions TEXT,
    agent_name TEXT,
    company_name TEXT,
    product_description TEXT,
    contact_email TEXT,
    faq_content TEXT,
    qualification_principles TEXT,
    guardrails_content TEXT,
    example_interactions TEXT,
    booking_instructions TEXT,
    integrations_list TEXT,
    calendar_link TEXT,
    slide_talk_tracks TEXT,
    demo_selection_guidance TEXT,
    pricing_competitors_content TEXT,
    brand_personality_content TEXT,
    conversation_flow TEXT,
    objection_responses TEXT,
    pricing_summary TEXT,
    pricing_disclosure_status TEXT,
    competitor_positioning TEXT,
    icp_criteria TEXT,
    features TEXT,
    use_cases TEXT,
    partners TEXT,
    clients TEXT,
    privacy_compliance TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.sales_agent_prompt_configs ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'sales_agent_prompt_configs'
          AND policyname = 'Users can view sales agent prompt configs from their organization'
    ) THEN
        CREATE POLICY "Users can view sales agent prompt configs from their organization"
            ON public.sales_agent_prompt_configs
            FOR SELECT
            USING (
                EXISTS (
                    SELECT 1
                    FROM public.sales_agents sa
                    WHERE sa.id = sales_agent_prompt_configs.sales_agent_id
                      AND sa.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'sales_agent_prompt_configs'
          AND policyname = 'Users can create sales agent prompt configs for their organization'
    ) THEN
        CREATE POLICY "Users can create sales agent prompt configs for their organization"
            ON public.sales_agent_prompt_configs
            FOR INSERT
            WITH CHECK (
                EXISTS (
                    SELECT 1
                    FROM public.sales_agents sa
                    WHERE sa.id = sales_agent_prompt_configs.sales_agent_id
                      AND sa.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'sales_agent_prompt_configs'
          AND policyname = 'Users can update sales agent prompt configs from their organization'
    ) THEN
        CREATE POLICY "Users can update sales agent prompt configs from their organization"
            ON public.sales_agent_prompt_configs
            FOR UPDATE
            USING (
                EXISTS (
                    SELECT 1
                    FROM public.sales_agents sa
                    WHERE sa.id = sales_agent_prompt_configs.sales_agent_id
                      AND sa.organization_id = public.get_user_organization_id()
                )
            )
            WITH CHECK (
                EXISTS (
                    SELECT 1
                    FROM public.sales_agents sa
                    WHERE sa.id = sales_agent_prompt_configs.sales_agent_id
                      AND sa.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_policies
        WHERE schemaname = 'public'
          AND tablename = 'sales_agent_prompt_configs'
          AND policyname = 'Users can delete sales agent prompt configs from their organization'
    ) THEN
        CREATE POLICY "Users can delete sales agent prompt configs from their organization"
            ON public.sales_agent_prompt_configs
            FOR DELETE
            USING (
                EXISTS (
                    SELECT 1
                    FROM public.sales_agents sa
                    WHERE sa.id = sales_agent_prompt_configs.sales_agent_id
                      AND sa.organization_id = public.get_user_organization_id()
                )
            );
    END IF;
END$$;

INSERT INTO public.sales_agent_prompt_configs (
    sales_agent_id,
    tone,
    response_style,
    language,
    custom_instructions,
    greeting_message,
    fallback_message,
    use_active_deck,
    use_all_videos,
    use_documentation,
    documentation_instructions,
    agent_name,
    company_name,
    product_description,
    contact_email,
    faq_content,
    qualification_principles,
    guardrails_content,
    example_interactions,
    booking_instructions,
    integrations_list,
    calendar_link,
    slide_talk_tracks,
    demo_selection_guidance,
    pricing_competitors_content,
    brand_personality_content,
    conversation_flow,
    objection_responses,
    pricing_summary,
    pricing_disclosure_status,
    competitor_positioning,
    icp_criteria,
    features,
    use_cases,
    partners,
    clients,
    privacy_compliance
)
SELECT
    sa.id,
    sa.tone,
    sa.response_style,
    sa.language,
    sa.custom_instructions,
    sa.greeting_message,
    sa.fallback_message,
    sa.use_active_deck,
    sa.use_all_videos,
    sa.use_documentation,
    sa.documentation_instructions,
    sa.agent_name,
    sa.company_name,
    sa.product_description,
    sa.contact_email,
    sa.faq_content,
    sa.qualification_principles,
    sa.guardrails_content,
    sa.example_interactions,
    sa.booking_instructions,
    sa.integrations_list,
    sa.calendar_link,
    sa.slide_talk_tracks,
    sa.demo_selection_guidance,
    sa.pricing_competitors_content,
    sa.brand_personality_content,
    sa.conversation_flow,
    sa.objection_responses,
    sa.pricing_summary,
    sa.pricing_disclosure_status,
    sa.competitor_positioning,
    sa.icp_criteria,
    sa.features,
    sa.use_cases,
    sa.partners,
    sa.clients,
    sa.privacy_compliance
FROM public.sales_agents sa
ON CONFLICT (sales_agent_id) DO UPDATE
SET tone = EXCLUDED.tone,
    response_style = EXCLUDED.response_style,
    language = EXCLUDED.language,
    custom_instructions = EXCLUDED.custom_instructions,
    greeting_message = EXCLUDED.greeting_message,
    fallback_message = EXCLUDED.fallback_message,
    use_active_deck = EXCLUDED.use_active_deck,
    use_all_videos = EXCLUDED.use_all_videos,
    use_documentation = EXCLUDED.use_documentation,
    documentation_instructions = EXCLUDED.documentation_instructions,
    agent_name = EXCLUDED.agent_name,
    company_name = EXCLUDED.company_name,
    product_description = EXCLUDED.product_description,
    contact_email = EXCLUDED.contact_email,
    faq_content = EXCLUDED.faq_content,
    qualification_principles = EXCLUDED.qualification_principles,
    guardrails_content = EXCLUDED.guardrails_content,
    example_interactions = EXCLUDED.example_interactions,
    booking_instructions = EXCLUDED.booking_instructions,
    integrations_list = EXCLUDED.integrations_list,
    calendar_link = EXCLUDED.calendar_link,
    slide_talk_tracks = EXCLUDED.slide_talk_tracks,
    demo_selection_guidance = EXCLUDED.demo_selection_guidance,
    pricing_competitors_content = EXCLUDED.pricing_competitors_content,
    brand_personality_content = EXCLUDED.brand_personality_content,
    conversation_flow = EXCLUDED.conversation_flow,
    objection_responses = EXCLUDED.objection_responses,
    pricing_summary = EXCLUDED.pricing_summary,
    pricing_disclosure_status = EXCLUDED.pricing_disclosure_status,
    competitor_positioning = EXCLUDED.competitor_positioning,
    icp_criteria = EXCLUDED.icp_criteria,
    features = EXCLUDED.features,
    use_cases = EXCLUDED.use_cases,
    partners = EXCLUDED.partners,
    clients = EXCLUDED.clients,
    privacy_compliance = EXCLUDED.privacy_compliance,
    updated_at = NOW();

ALTER TABLE public.sales_agents
    DROP COLUMN IF EXISTS tone,
    DROP COLUMN IF EXISTS response_style,
    DROP COLUMN IF EXISTS language,
    DROP COLUMN IF EXISTS custom_instructions,
    DROP COLUMN IF EXISTS greeting_message,
    DROP COLUMN IF EXISTS fallback_message,
    DROP COLUMN IF EXISTS use_active_deck,
    DROP COLUMN IF EXISTS use_all_videos,
    DROP COLUMN IF EXISTS use_documentation,
    DROP COLUMN IF EXISTS documentation_instructions,
    DROP COLUMN IF EXISTS agent_name,
    DROP COLUMN IF EXISTS company_name,
    DROP COLUMN IF EXISTS product_description,
    DROP COLUMN IF EXISTS contact_email,
    DROP COLUMN IF EXISTS faq_content,
    DROP COLUMN IF EXISTS qualification_principles,
    DROP COLUMN IF EXISTS guardrails_content,
    DROP COLUMN IF EXISTS example_interactions,
    DROP COLUMN IF EXISTS booking_instructions,
    DROP COLUMN IF EXISTS integrations_list,
    DROP COLUMN IF EXISTS calendar_link,
    DROP COLUMN IF EXISTS slide_talk_tracks,
    DROP COLUMN IF EXISTS demo_selection_guidance,
    DROP COLUMN IF EXISTS pricing_competitors_content,
    DROP COLUMN IF EXISTS brand_personality_content,
    DROP COLUMN IF EXISTS conversation_flow,
    DROP COLUMN IF EXISTS objection_responses,
    DROP COLUMN IF EXISTS pricing_summary,
    DROP COLUMN IF EXISTS pricing_disclosure_status,
    DROP COLUMN IF EXISTS competitor_positioning,
    DROP COLUMN IF EXISTS icp_criteria,
    DROP COLUMN IF EXISTS features,
    DROP COLUMN IF EXISTS use_cases,
    DROP COLUMN IF EXISTS partners,
    DROP COLUMN IF EXISTS clients,
    DROP COLUMN IF EXISTS privacy_compliance;
