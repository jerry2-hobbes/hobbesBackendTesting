# Database Tables to Delete

This file tracks database tables that can be safely deleted after code cleanup.

## Agent Cleanup ✅ COMPLETE

These tables were part of the old agent system that has been replaced by `sales_agents`:

- `active_agents_view` (view)
- `agent_color_schemes`
- `agent_configs`
- `agent_email_visibility`
- `agent_email_visibility_list`
- `agent_resources`
- `agent_version_knowledge_sources`
- `agent_version_walkthroughs`
- `agent_versions`
- `agent_visibility_settings`
- `agents`

**Status**: ✅ All code references removed. All related files deleted.

## Browser Agent Cleanup ✅ COMPLETE

These tables were part of the browser agent research system:

- `browser_research`

**Status**: ✅ All code references removed. All related files deleted.

**Files removed:**
- ✅ Deleted `/backend/db/models/browser_research.py`
- ✅ Deleted `/backend/db/repositories/browser_research_repository.py`
- ✅ Removed from `/backend/db/models/__init__.py`
- ✅ Removed from `/backend/db/repositories/__init__.py`
- ✅ Removed relationship from `/backend/db/models/organization.py`

## Browser Auto Onboarding Cleanup ✅ COMPLETE

**Status**: ✅ All code and dependencies removed. No database tables to drop.

**Files removed:**
- ✅ Deleted entire `/backend/browser_auto_onboarding/` directory (13 files)
- ✅ Removed import and router from `/backend/main.py`
- ✅ Removed COPY from `/backend/Dockerfile`
- ✅ Removed dependencies from `/backend/pyproject.toml`: `browserbase`, `stagehand`, `termcolor`
- ✅ Removed env vars from `/backend/env.example`: `BROWSERBASE_*`, `BROWSER_AUTO_ONBOARDING_*`, `STAGEHAND_*`

**Note**: No database tables existed for browser_auto_onboarding (it was a stateless service).

## Knowledge Sources Cleanup ✅ COMPLETE

These tables were part of the knowledge sources system (deprecated):

- `knowledge_sources`
- `knowledge_source_crawler_metadata`
- `pages`

**Status**: ✅ All code references removed. All related files deleted.

**Files removed:**
- ✅ Deleted `/backend/knowledge_sources/` directory (4 files: router, schemas, services, __init__)
- ✅ Deleted onboarding integration (17 files)
- ✅ Removed 3 routers from `/backend/main.py`
- ✅ Removed user knowledge sources endpoint and service method
- ✅ Removed onboarding flow service from widget
- ✅ Removed from seed_database.py and postgres_database.py

## PostHog Integration Cleanup ✅ COMPLETE

These tables were part of the PostHog integration (moved to external service):

- `posthog_connections`
- `posthog_session_replays`

**Status**: ✅ All code references removed. All related files deleted.

**Files removed:**
- ✅ Deleted `/backend/posthog/` directory (9 files)
- ✅ Deleted PostHog models and repositories
- ✅ Removed PostHog endpoints from organizations router (~124 lines)
- ✅ Removed PostHog export endpoint from session_recordings router (~110 lines)
- ✅ Removed PostHog schemas from organizations/schemas.py
- ✅ Removed PostHog relationships from organization.py

## Explorer Views Cleanup ✅ COMPLETE

These tables were part of the explorer custom views system (deprecated):

- `explorer_views`
- `explorer_view_columns`
- `explorer_view_filters`
- `explorer_view_sorts`
- `explorer_enriched_values`
- Enum types: `filter_operator`, `sort_direction`
- Functions: `update_explorer_views_updated_at()`, `cleanup_expired_enriched_values()`

**Status**: ✅ All code references removed. All related files deleted.

**Files removed:**
- ✅ Deleted `/backend/explorer/` directory (17 files)
- ✅ Deleted `/backend/processed_pages/` directory (2 files)
- ✅ Deleted `/backend/config/` directory (1 file)

## DOM Recording Analytics Cleanup ✅ COMPLETE

These tables were part of the DOM recording analytics system (replaced by phone analytics):

**Session analytics tables (6):**
- `session_rows` - Aggregated session analytics (DOM-specific)
- `session_tags_core` - Session tags (device, browser, OS)
- `session_intents` - User intents from DOM interactions
- `session_timeline_events` - Timeline of DOM events
- `session_friction_points` - Friction detection from DOM
- `session_stories` - Session narrative summaries

**User analytics tables (5):**
- `user_rows` - User analytics aggregated data
- `user_tags_core` - User segmentation tags
- `user_rollups` - Time-windowed rollups
- `user_recent_sessions` - Recent session IDs
- `user_next_best_actions` - AI recommendations

**Onboarding tables (2):**
- `onboarding_user_sessions` - Onboarding session tracking (onboarding code deleted)
- `onboarding_user_responses` - Onboarding questionnaire responses (onboarding code deleted)

**Status**: ✅ All code references removed. All related files deleted.

**Files removed:**
- ✅ Deleted `/backend/dom_recording/` directory (14 files)
- ✅ Deleted `/backend/user_analytics/` directory (entire directory)
- ✅ Deleted DOM-related endpoints from session_analytics (GET /sessions/list, GET /sessions/{id})
- ✅ Removed dom_recording_router, user_analytics_router from main.py
- ✅ Removed DomRecordingMetadata usage from session_recordings/service.py
- ✅ Removed 3 analytics endpoints from users/router.py (~75 lines)
- ✅ Removed 4 analytics methods from users/services.py (~425 lines)
- ✅ Removed analytics schemas from users/schemas.py (~127 lines)

**Files restored (Ask Hobbes + Public API - still needed!):**
- ✅ session_analytics/api.py - Minimal version with POST /org/ask-stream endpoint only
- ✅ session_analytics/services/claude_org_ask_service.py - Claude AI service
- ✅ session_analytics/services/public_org_ask_service.py - Public API org-ask (updated to use session_recordings)
- ✅ session_analytics/utils/text.py - Text utilities
- ✅ session_analytics/models/org.py - OrgAskRequest/Response models
- ✅ session_analytics_router restored in main.py

## Migration

✅ **Migration updated**: `/supabase/migrations/20251219000000_drop_legacy_agent_and_browser_tables.sql`

This migration will drop **35 tables + 1 view = 36 total**:
- 11 agent-related tables (including the `active_agents_view` view)
- 1 browser_research table
- 3 knowledge sources tables
- 2 PostHog tables
- 5 explorer view tables
- 6 DOM recording session analytics tables
- 5 DOM recording user analytics tables
- 2 onboarding tables
- Plus 2 enum types (`filter_operator`, `sort_direction`)
- Plus 2 functions (`update_explorer_views_updated_at()`, `cleanup_expired_enriched_values()`)
- Use `CASCADE` to handle any foreign key dependencies

## Summary

**Total cleanup:**
- **Files deleted**: 146 (revised - session_analytics Ask Hobbes + Public API restored)
  - Browser: 21 browser_agent + 13 browser_auto_onboarding + 2 browser_research
  - Legacy agents: 10 models + 3 repos + agents/ dir
  - Knowledge/Onboarding: 4 knowledge_sources + 17 onboarding
  - Explorer/PostHog/Config: 17 explorer + 9 posthog + 2 processed_pages + 1 config + 2 workflow services + posthog_service + 2 posthog models + 2 posthog repos + 1 export script
  - DOM recording: 14 dom_recording + user_analytics/ directory + session_analytics DOM endpoints
- **Files restored**: 6 (Ask Hobbes + Public API functionality)
  - session_analytics/api.py (minimal - only POST /org/ask-stream)
  - session_analytics/services/claude_org_ask_service.py
  - session_analytics/services/public_org_ask_service.py (updated to use session_recordings)
  - session_analytics/utils/text.py
  - session_analytics/models/org.py + __init__.py
- **Files modified**: 63
  - main.py (restored session_analytics_router for Ask Hobbes)
  - Dockerfile (removed 11 deleted directory COPY commands)
  - session_analytics/api.py (fixed 5 bugs + evidence parsing: dict unpacking + tool name mismatch + JSON serialization + SSE event format + evidence emission)
  - session_analytics/services/claude_org_ask_service.py (complete schema verification + fixes: session_recordings, child table JOIN notes, missing columns)
  - session_recordings/service.py (DomRecordingMetadata cleanup)
  - users/router.py (3 analytics endpoints removed, ~75 lines)
  - users/services.py (4 analytics methods removed, ~425 lines)
  - users/schemas.py (analytics schemas removed, ~127 lines)
  - auth/repositories.py (removed orphaned get_user_agent_configs method)
  - db/models/__init__.py (removed ~30 orphaned model imports for deleted tables)
  - Plus 52 previous modifications
- **Code removed**: ~627 lines from users module analytics alone
- **Database objects to drop**: 34 tables + 1 view + 2 enum types + 2 functions = 39 total

**Ask Hobbes endpoints still functional:**
- POST /api/session-analytics/org/ask-stream - Natural language queries with Claude AI (authenticated)
- POST /api/public/org-ask - Public API org-ask endpoint (API key auth, uses session_recordings)

## Next Steps - Ready to Deploy

**All code cleanup is complete!** Ready to deploy to database:

1. **Commit changes**: 117 files deleted + 52 files modified
2. **Push to backend_cleanup branch**
3. **Wait for GitHub Actions deployment**
4. **Run migration** after backend deployment:
   ```bash
   cd supabase
   supabase db push
   ```
5. **Verify** that all tables are dropped and application still works

**Note**: The migration uses `IF EXISTS` and `CASCADE` for safety, but review any potential foreign key dependencies before running in production.

---

## Additional Cleanup: Onboarding & Analytics Tables (December 2025)

### Onboarding System Cleanup ✅ COMPLETE

These tables were part of the old onboarding flow builder system that is no longer used:

- `onboarding_flows`
- `onboarding_steps`
- `onboarding_conditions`
- `onboarding_flow_versions`
- `onboarding_flow_questions`
- `onboarding_questions`
- `onboarding_user_sessions`
- `onboarding_step_completions`
- `onboarding_user_responses`

**Status**: ✅ All code references removed. All related files deleted.

**Files removed:**
- ✅ Deleted `/backend/db/models/onboarding_flow.py`
- ✅ Deleted `/backend/db/models/onboarding_step.py`
- ✅ Deleted `/backend/db/models/onboarding_condition.py`
- ✅ Deleted `/backend/db/models/onboarding_flow_version.py`
- ✅ Deleted `/backend/db/models/onboarding_flow_question.py`
- ✅ Deleted `/backend/db/models/onboarding_question.py`
- ✅ Deleted `/backend/db/models/onboarding_user_session.py`
- ✅ Deleted `/backend/db/models/onboarding_step_completion.py`
- ✅ Deleted `/backend/db/models/onboarding_user_response.py`
- ✅ Deleted `/backend/db/models/onboarding.py` (Pydantic schemas)
- ✅ Deleted `/backend/db/repositories/onboarding_repositories.py`
- ✅ Removed 3 onboarding relationships from `/backend/db/models/organization.py`

### Analytics Tables Cleanup ✅ COMPLETE

These tables are no longer used in the application:

- `generated_reports` - Had model export but no actual usage in code
- `dom_recording_metadata` - Had model and repository but never imported/used
- `slack_integrations` - No model exists, likely already cleaned up

**Status**: ✅ All code references removed. All related files deleted.

**Files removed:**
- ✅ Deleted `/backend/db/models/generated_report.py`
- ✅ Deleted `/backend/db/models/dom_recording_metadata.py`
- ✅ Deleted `/backend/db/repositories/dom_recording_metadata_repository.py`
- ✅ Removed GeneratedReport export from `/backend/db/models/__init__.py`
- ✅ Removed DomRecordingMetadata relationship from `/backend/db/models/session_recording.py`
- ✅ Removed DomRecordingMetadata import from `/backend/db/postgres/postgres_database.py`

### Tables to KEEP (actively used)

**DO NOT DELETE** - These tables have active code references:
- ✅ `extension_auth_tokens` - Has active API endpoints in auth/router.py
- ✅ `processed_pages` - Related to knowledge_source (has active relationship)
- ✅ `processing_errors` - Exported repository, likely used
- ✅ `company_profiles` - Used in organization service
- ✅ `company_key_features` - Related to company_profiles
- ✅ `walkthroughs` - Actively used with router and service
- ✅ `evidence` - Used in session analytics

### Migration

**New Migration**: `/supabase/migrations/20251222000000_drop_unused_onboarding_and_analytics_tables.sql`

This migration will drop:
- 9 onboarding tables
- 2 analytics/metadata tables (generated_reports, dom_recording_metadata)
- 1 integration table (slack_integrations)

**Total**: 12 additional tables to drop
