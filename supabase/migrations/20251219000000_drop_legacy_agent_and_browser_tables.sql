-- Migration: Drop legacy agent, browser, knowledge sources, PostHog, DOM recording, and onboarding tables
-- Created: 2025-12-19
-- Updated: 2025-12-22
-- Description: Removes old agent system tables (replaced by sales_agents), browser_research,
--              knowledge_sources (deprecated), PostHog tables (moved to external service),
--              DOM recording analytics tables (replaced by phone analytics), and onboarding tables

-- Drop agent-related tables
-- Order matters: drop tables with foreign keys first, then referenced tables

-- Drop agent version linking tables (reference agent_versions)
DROP TABLE IF EXISTS agent_version_knowledge_sources CASCADE;
DROP TABLE IF EXISTS agent_version_walkthroughs CASCADE;

-- Drop agent email visibility tables
DROP TABLE IF EXISTS agent_email_visibility_list CASCADE;
DROP TABLE IF EXISTS agent_email_visibility CASCADE;

-- Drop other agent configuration tables
DROP TABLE IF EXISTS agent_visibility_settings CASCADE;
DROP TABLE IF EXISTS agent_resources CASCADE;
DROP TABLE IF EXISTS agent_color_schemes CASCADE;

-- Drop agent versions table (references agents and agent_configs)
DROP TABLE IF EXISTS agent_versions CASCADE;

-- Drop agent configs table (references agents)
DROP TABLE IF EXISTS agent_configs CASCADE;

-- Drop main agents table
DROP TABLE IF EXISTS agents CASCADE;

-- Drop active_agents_view (view)
DROP VIEW IF EXISTS active_agents_view CASCADE;

-- Drop browser agent research table
DROP TABLE IF EXISTS browser_research CASCADE;

-- Drop knowledge source tables (deprecated - knowledge now managed externally)
DROP TABLE IF EXISTS pages CASCADE;
DROP TABLE IF EXISTS knowledge_source_crawler_metadata CASCADE;
DROP TABLE IF EXISTS knowledge_sources CASCADE;

-- Drop PostHog integration tables (moved to external service)
DROP TABLE IF EXISTS posthog_session_replays CASCADE;
DROP TABLE IF EXISTS posthog_connections CASCADE;

-- Drop explorer tables (deprecated - custom view system no longer needed)
DROP TABLE IF EXISTS explorer_enriched_values CASCADE;
DROP TABLE IF EXISTS explorer_view_sorts CASCADE;
DROP TABLE IF EXISTS explorer_view_filters CASCADE;
DROP TABLE IF EXISTS explorer_view_columns CASCADE;
DROP TABLE IF EXISTS explorer_views CASCADE;

-- Drop explorer enum types
DROP TYPE IF EXISTS sort_direction CASCADE;
DROP TYPE IF EXISTS filter_operator CASCADE;

-- Drop explorer functions
DROP FUNCTION IF EXISTS update_explorer_views_updated_at() CASCADE;
DROP FUNCTION IF EXISTS cleanup_expired_enriched_values() CASCADE;

-- Drop DOM recording session analytics tables (replaced by phone analytics)
DROP TABLE IF EXISTS session_stories CASCADE;
DROP TABLE IF EXISTS session_friction_points CASCADE;
DROP TABLE IF EXISTS session_intents CASCADE;
DROP TABLE IF EXISTS session_timeline_events CASCADE;
DROP TABLE IF EXISTS session_tags_core CASCADE;
DROP TABLE IF EXISTS session_rows CASCADE;

-- Drop DOM recording user analytics tables (not used by phone analytics)
DROP TABLE IF EXISTS user_next_best_actions CASCADE;
DROP TABLE IF EXISTS user_recent_sessions CASCADE;
DROP TABLE IF EXISTS user_rollups CASCADE;
DROP TABLE IF EXISTS user_tags_core CASCADE;
DROP TABLE IF EXISTS user_rows CASCADE;

-- Drop onboarding tables (onboarding code deleted)
DROP TABLE IF EXISTS onboarding_user_responses CASCADE;
DROP TABLE IF EXISTS onboarding_user_sessions CASCADE;
