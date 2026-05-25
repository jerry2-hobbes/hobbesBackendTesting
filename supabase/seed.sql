-- Supabase seed file - automatically runs after migrations
-- Creates test data for development environment

-- Create test users
INSERT INTO public.users (firebase_uid, email, display_name, timezone) VALUES
    ('test_uid_admin', 'admin@hobbes.test', 'Admin User', 'America/New_York'),
    ('test_uid_user1', 'user1@hobbes.test', 'Test User 1', 'America/Los_Angeles'),
    ('test_uid_user2', 'user2@hobbes.test', 'Test User 2', 'Europe/London')
ON CONFLICT (email) DO NOTHING;

-- Get user IDs for foreign key references
WITH user_ids AS (
    SELECT id, email FROM public.users WHERE email IN ('admin@hobbes.test', 'user1@hobbes.test', 'user2@hobbes.test')
)
-- Create test organizations
INSERT INTO public.organizations (id, name, company_url, support_email, created_by_user_id, legacy_firestore_id, platform_resources, timezone)
SELECT
    gen_random_uuid(),
    org_data.name,
    org_data.company_url,
    org_data.support_email,
    u.id,
    org_data.legacy_firestore_id,
    org_data.platform_resources,
    'UTC'
FROM (VALUES
    ('Acme Corporation', 'https://acme.example.com', 'support@acme.example.com', 'admin@hobbes.test', 'org_acme_legacy', '{"slack": "acme.slack.com", "docs": "docs.acme.com"}'::jsonb),
    ('TechStart Inc', 'https://techstart.example.com', 'help@techstart.example.com', 'user1@hobbes.test', 'org_techstart_legacy', '{}'::jsonb),
    ('Demo Company', 'https://demo.example.com', 'demo@example.com', 'admin@hobbes.test', 'org_demo_legacy', '{}'::jsonb)
) AS org_data(name, company_url, support_email, creator_email, legacy_firestore_id, platform_resources)
JOIN user_ids u ON u.email = org_data.creator_email
ON CONFLICT (legacy_firestore_id) DO NOTHING;

-- Create specific Hobbes organizations with fixed UUIDs
INSERT INTO public.organizations (id, name, company_url, support_email, created_by_user_id, platform_resources, timezone)
SELECT
    'e8520687-c73b-4331-a6c1-e2fc534cdc20'::uuid,
    'Hobbes Default Organization',
    'https://hobbes.example.com',
    'support@hobbes.example.com',
    id,
    '{"slack": "hobbes.slack.com", "docs": "docs.hobbes.com", "help": "help.hobbes.com"}'::jsonb,
    'UTC'
FROM public.users WHERE email = 'admin@hobbes.test'
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.organizations (id, name, company_url, support_email, created_by_user_id, platform_resources, timezone)
SELECT
    'b599ad81-6d0a-4abd-b1bb-eb41559a309f'::uuid,
    'Hobbes Test Organization',
    'https://test.hobbes.example.com',
    'test@hobbes.example.com',
    id,
    '{"slack": "test.hobbes.slack.com", "docs": "test.docs.hobbes.com"}'::jsonb,
    'UTC'
FROM public.users WHERE email = 'admin@hobbes.test'
ON CONFLICT (id) DO NOTHING;

-- Create organization memberships
WITH user_org_pairs AS (
    SELECT u.id as user_id, o.id as org_id, role_data.role
    FROM public.users u
    CROSS JOIN public.organizations o
    CROSS JOIN LATERAL (
        VALUES
            ('admin@hobbes.test', 'Acme Corporation', 'admin'),
            ('admin@hobbes.test', 'TechStart Inc', 'admin'),
            ('admin@hobbes.test', 'Demo Company', 'admin'),
            ('admin@hobbes.test', 'Hobbes Default Organization', 'admin'),
            ('admin@hobbes.test', 'Hobbes Test Organization', 'admin'),
            ('user1@hobbes.test', 'Acme Corporation', 'member'),
            ('user1@hobbes.test', 'TechStart Inc', 'admin'),
            ('user2@hobbes.test', 'Acme Corporation', 'member')
    ) AS role_data(user_email, org_name, role)
    WHERE u.email = role_data.user_email
    AND o.name = role_data.org_name
)
INSERT INTO public.organization_members (user_id, organization_id, role)
SELECT user_id, org_id, role FROM user_org_pairs
ON CONFLICT (user_id, organization_id) DO NOTHING;

-- Create company profiles
WITH org_ids AS (
    SELECT id, name FROM public.organizations WHERE name IN ('Acme Corporation', 'TechStart Inc')
)
INSERT INTO public.company_profiles (organization_id, company_name, product, summary, tone_guide, help_center_url)
SELECT
    o.id,
    profile_data.company_name,
    profile_data.product,
    profile_data.summary,
    profile_data.tone_guide,
    profile_data.help_center_url
FROM (VALUES
    ('Acme Corporation', 'Acme Corporation', 'Acme CRM, Acme Analytics, Acme Workflow',
     'Leading provider of enterprise software solutions for businesses looking for scalable, reliable tools with 99.99% uptime and 24/7 support.',
     'Professional, knowledgeable, helpful. Focus on enterprise-grade reliability and customer success.',
     'https://help.acme.com'),
    ('TechStart Inc', 'TechStart Inc', 'TechStart Assistant, TechStart Analytics',
     'AI-powered productivity tools for modern teams. Easy integration with existing workflows and affordable pricing for SMBs.',
     'Friendly, innovative, approachable. Emphasize ease of use and AI capabilities.',
     'https://docs.techstart.com')
) AS profile_data(org_name, company_name, product, summary, tone_guide, help_center_url)
JOIN org_ids o ON o.name = profile_data.org_name
ON CONFLICT (organization_id) DO NOTHING;

-- Create key features for Acme Corporation
INSERT INTO public.company_key_features (company_profile_id, feature_text, display_order)
SELECT
    cp.id,
    feature_data.feature_text,
    feature_data.display_order
FROM public.company_profiles cp
CROSS JOIN (VALUES
    ('Enterprise SSO - Single sign-on for enterprise security', 1),
    ('Advanced Analytics - Real-time insights and reporting', 2),
    ('API Access - Full REST API for integrations', 3)
) AS feature_data(feature_text, display_order)
WHERE cp.company_name = 'Acme Corporation'
ON CONFLICT DO NOTHING;

-- Create agents
WITH org_user_data AS (
    SELECT o.id as org_id, u.id as user_id, o.name as org_name
    FROM public.organizations o
    CROSS JOIN public.users u
    WHERE u.email = 'admin@hobbes.test'
)
INSERT INTO public.agents (organization_id, created_by_user_id, name, legacy_firestore_id)
SELECT
    oud.org_id,
    oud.user_id,
    agent_data.name,
    agent_data.legacy_firestore_id
FROM org_user_data oud
JOIN (VALUES
    ('Acme Corporation', 'Acme Support Agent', 'agent_acme_support'),
    ('Acme Corporation', 'Acme Sales Agent', 'agent_acme_sales'),
    ('TechStart Inc', 'TechStart Assistant', 'agent_techstart'),
    ('Hobbes Default Organization', 'Hobbes CX Agent', 'agent_hobbes_default'),
    ('Hobbes Test Organization', 'Hobbes Test Agent', 'agent_hobbes_test')
) AS agent_data(org_name, name, legacy_firestore_id) ON oud.org_name = agent_data.org_name
ON CONFLICT (legacy_firestore_id) DO NOTHING;

-- Create agent versions with unique display_ids
DO $$
DECLARE
    agent_record RECORD;
    config_json jsonb;
    display_id_val text;
BEGIN
    FOR agent_record IN SELECT * FROM public.agents LOOP
        -- Generate unique display_id
        display_id_val := agent_record.legacy_firestore_id || '-v1-' || substring(agent_record.id::text, 1, 8);

        -- Set config based on agent type
        IF agent_record.name IN ('Hobbes CX Agent', 'Hobbes Test Agent') THEN
            config_json := jsonb_build_object(
                'welcomeMessage', 'Hello! How can I help you today?',
                'suggestedQuestions', jsonb_build_array(
                    'How do I get started?',
                    'What features are available?',
                    'How do I contact support?'
                ),
                'temperature', 0.7,
                'maxTokens', 2048,
                'model', 'gemini-2.5-flash',
                'customInstructions', 'Always be helpful and professional. Provide accurate information about our products.',
                'language', 'en',
                'display_id', display_id_val,
                'initialWelcomeMessage', 'Hi! I''m your Hobbes assistant. How can I help you today?',
                'header_message', 'Welcome to Hobbes Support',
                'confirmationMessage', 'I''m here to help with any questions!',
                'enable_highlight', true,
                'enable_voice', true,
                'enableHighlight', true,
                'enableVoice', true,
                'colorScheme', jsonb_build_object('primary_color', '#4F46E5', 'primary_button_color', '#4F46E5'),
                'primaryColor', '#4F46E5',
                'theme', 'light',
                'font_family', 'Inter',
                'default_layout_mode', 'splitscreen',
                'selected_voice', 'orus',
                'issues_enabled', true,
                'resources_enabled', true,
                'supportEmail', 'support@hobbes.example.com',
                'platformResources', jsonb_build_object('slack', 'hobbes.slack.com', 'docs', 'docs.hobbes.com', 'help', 'help.hobbes.com'),
                'resources', jsonb_build_object('platform', jsonb_build_object('slack', 'hobbes.slack.com', 'docs', 'docs.hobbes.com', 'help', 'help.hobbes.com')),
                'keyboard_shortcut', jsonb_build_object('key', 'k', 'modifier', 'cmd'),
                'visibility_conditions', jsonb_build_object('show_on_paths', jsonb_build_array('/*'), 'hide_on_paths', jsonb_build_array()),
                'advanced_visibility', jsonb_build_object('enabled', true, 'rules', jsonb_build_array())
            );
        ELSE
            config_json := jsonb_build_object(
                'welcomeMessage', 'Hello! How can I help you today?',
                'suggestedQuestions', jsonb_build_array(
                    'How do I get started?',
                    'What features are available?',
                    'How do I contact support?'
                ),
                'temperature', 0.7,
                'maxTokens', 2048,
                'model', 'gemini-2.5-flash',
                'customInstructions', 'Always be helpful and professional. Provide accurate information about our products.',
                'language', 'en'
            );
        END IF;

        -- Check if version already exists
        IF NOT EXISTS (SELECT 1 FROM public.agent_versions WHERE agent_id = agent_record.id) THEN
            INSERT INTO public.agent_versions (agent_id, version, name, display_id, config)
            VALUES (
                agent_record.id,
                'v1.0.0',
                agent_record.name || ' - Production',
                display_id_val,
                config_json
            );
        END IF;
    END LOOP;
END $$;

-- Update agents with current version
UPDATE public.agents a
SET
    current_prod_version_id = av.id,
    latest_prod_version = av.version
FROM public.agent_versions av
WHERE av.agent_id = a.id
AND a.current_prod_version_id IS NULL;

-- Create knowledge sources
WITH org_user_data AS (
    SELECT o.id as org_id, u.id as user_id, o.name as org_name
    FROM public.organizations o
    CROSS JOIN public.users u
    WHERE (o.name = 'Acme Corporation' AND u.email = 'admin@hobbes.test')
       OR (o.name = 'TechStart Inc' AND u.email = 'user1@hobbes.test')
)
INSERT INTO public.knowledge_sources (organization_id, created_by_user_id, name, source_url, type, status, ui_status, weight, legacy_firestore_id)
SELECT
    oud.org_id,
    oud.user_id,
    ks_data.name,
    ks_data.source_url,
    ks_data.type,
    ks_data.status,
    ks_data.ui_status,
    ks_data.weight,
    ks_data.legacy_firestore_id
FROM org_user_data oud
JOIN (VALUES
    ('Acme Corporation', 'Acme Documentation', 'https://docs.acme.com', 'website', 'ready', 'synced', 1.5, 'ks_acme_docs'),
    ('Acme Corporation', 'Acme FAQ', 'https://acme.com/faq', 'website', 'ready', 'synced', 2.0, 'ks_acme_faq'),
    ('TechStart Inc', 'TechStart Knowledge Base', 'https://kb.techstart.com', 'website', 'processing', 'processing', 1.0, 'ks_techstart_kb')
) AS ks_data(org_name, name, source_url, type, status, ui_status, weight, legacy_firestore_id)
ON oud.org_name = ks_data.org_name
ON CONFLICT (legacy_firestore_id) DO NOTHING;

-- Create pages for ready knowledge sources
INSERT INTO public.pages (knowledge_source_id, url, title, content)
SELECT
    ks.id,
    ks.source_url || page_data.url_suffix,
    ks.name || page_data.title_suffix,
    page_data.content_prefix || ks.name || page_data.content_suffix
FROM public.knowledge_sources ks
CROSS JOIN (VALUES
    ('/page1', ' - Getting Started', 'This is the getting started guide for ', '. Learn how to use our products effectively.'),
    ('/page2', ' - API Reference', 'Complete API reference for ', '. All endpoints and parameters documented.')
) AS page_data(url_suffix, title_suffix, content_prefix, content_suffix)
WHERE ks.status = 'ready'
ON CONFLICT DO NOTHING;

-- Create walkthroughs
WITH org_user_data AS (
    SELECT o.id as org_id, u.id as user_id, o.name as org_name
    FROM public.organizations o
    CROSS JOIN public.users u
    WHERE (o.name = 'Acme Corporation' AND u.email = 'admin@hobbes.test')
       OR (o.name = 'TechStart Inc' AND u.email = 'user1@hobbes.test')
)
INSERT INTO public.walkthroughs (legacy_firestore_id, organization_id, created_by_user_id, title, description, context, status, video_url)
SELECT
    wt_data.legacy_firestore_id,
    oud.org_id,
    oud.user_id,
    wt_data.title,
    wt_data.description,
    wt_data.context,
    wt_data.status,
    wt_data.video_url
FROM org_user_data oud
JOIN (VALUES
    ('wt_acme_onboarding', 'Acme Corporation', 'Acme CRM Onboarding', 'Complete onboarding walkthrough for new Acme CRM users',
     'This walkthrough covers: 1. Account setup, 2. Dashboard overview, 3. Creating first project', 'completed', 'https://storage.example.com/walkthroughs/acme_onboarding.mp4'),
    ('wt_acme_advanced', 'Acme Corporation', 'Advanced Features Tutorial', 'Learn about advanced features in Acme Analytics',
     'Advanced reporting, custom dashboards, API integration', 'completed', 'https://storage.example.com/walkthroughs/acme_advanced.mp4'),
    ('wt_techstart_demo', 'TechStart Inc', 'TechStart Product Demo', 'Quick demo of TechStart Assistant features',
     NULL, 'processing', NULL)
) AS wt_data(legacy_firestore_id, org_name, title, description, context, status, video_url)
ON oud.org_name = wt_data.org_name
ON CONFLICT (legacy_firestore_id) DO NOTHING;

-- Link knowledge sources to agent versions
INSERT INTO public.agent_version_knowledge_sources (agent_version_id, knowledge_source_id)
SELECT av.id, ks.id
FROM public.agent_versions av
CROSS JOIN public.knowledge_sources ks
JOIN public.agents a ON av.agent_id = a.id
WHERE a.organization_id = ks.organization_id
AND ks.status = 'ready'
ON CONFLICT DO NOTHING;

-- Link walkthroughs to agent versions
INSERT INTO public.agent_version_walkthroughs (agent_version_id, walkthrough_id, display_order)
SELECT av.id, w.id, ROW_NUMBER() OVER (PARTITION BY av.id ORDER BY w.created_at)
FROM public.agent_versions av
CROSS JOIN public.walkthroughs w
JOIN public.agents a ON av.agent_id = a.id
WHERE a.organization_id = w.organization_id
AND w.status = 'completed'
ON CONFLICT DO NOTHING;


-- Create Hyperspell credentials
INSERT INTO public.hyperspell_credentials (organization_id, user_token, weights)
SELECT
    o.id,
    'test_hyperspell_token_' || lower(replace(o.name, ' ', '_')),
    '{"default": 1.0, "faq": 2.0}'::jsonb
FROM public.organizations o
WHERE o.name IN ('Acme Corporation', 'TechStart Inc')
ON CONFLICT (organization_id) DO NOTHING;

-- Summary output
DO $$
DECLARE
    user_count integer;
    org_count integer;
    agent_count integer;
    ks_count integer;
    wt_count integer;
BEGIN
    SELECT COUNT(*) INTO user_count FROM public.users;
    SELECT COUNT(*) INTO org_count FROM public.organizations;
    SELECT COUNT(*) INTO agent_count FROM public.agents;
    SELECT COUNT(*) INTO ks_count FROM public.knowledge_sources;
    SELECT COUNT(*) INTO wt_count FROM public.walkthroughs;

    RAISE NOTICE '🎉 Database seeding completed!';
    RAISE NOTICE '📊 Summary:';
    RAISE NOTICE '   - Users: %', user_count;
    RAISE NOTICE '   - Organizations: %', org_count;
    RAISE NOTICE '   - Agents: %', agent_count;
    RAISE NOTICE '   - Knowledge Sources: %', ks_count;
    RAISE NOTICE '   - Walkthroughs: %', wt_count;
    RAISE NOTICE '';
    RAISE NOTICE '🔐 Test Accounts:';
    RAISE NOTICE '   - admin@hobbes.test (Admin User)';
    RAISE NOTICE '   - user1@hobbes.test (Test User 1)';
    RAISE NOTICE '   - user2@hobbes.test (Test User 2)';
END $$;
