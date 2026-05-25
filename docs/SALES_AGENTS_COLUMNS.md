# Sales Agents Table - Column Documentation

This document describes all columns in the `sales_agents` table, their purpose, and how they are populated.

---

## Table of Contents
1. [Primary & Foreign Keys](#primary--foreign-keys)
2. [Basic Info](#basic-info)
3. [Agent Personality & Behavior](#agent-personality--behavior)
4. [Conversation Settings](#conversation-settings)
5. [Content Strategy](#content-strategy)
6. [White-Label Identity Fields](#white-label-identity-fields)
7. [White-Label Content Blocks](#white-label-content-blocks)
8. [Additional White-Label Fields](#additional-white-label-fields)
9. [Company-Specific Dynamic Fields](#company-specific-dynamic-fields)
10. [Entry Modal Customization](#entry-modal-customization)
11. [Demo Configuration](#demo-configuration)
12. [Config Generation Tracking](#config-generation-tracking)
13. [Timestamps](#timestamps)

---

## Primary & Foreign Keys

| Column | Type | Description | Population Source | Code Location |
|--------|------|-------------|-------------------|---------------|
| `id` | UUID | Primary key, auto-generated | Database default (`gen_random_uuid()`) | N/A |
| `organization_id` | UUID | Foreign key to organizations, unique per org | Set during agent creation | [sales_agents/service.py](../backend/sales_agents/service.py#L108) `create_agent()` |
| `created_by_user_id` | UUID | Foreign key to users who created the agent | Set during agent creation | [sales_agents/service.py](../backend/sales_agents/service.py#L108) `create_agent()` |

---

## Basic Info

| Column | Type | Default | Description | Population Source | Code Location |
|--------|------|---------|-------------|-------------------|---------------|
| `name` | Text | Required | Display name for the agent | **Manual**: User input via API | [sales_agents/router.py](../backend/sales_agents/router.py#L143) `create_sales_agent()` |
| `description` | Text | null | Optional description of the agent | **Manual**: User input via API | [sales_agents/router.py](../backend/sales_agents/router.py#L186) `update_sales_agent()` |
| `is_active` | Boolean | true | Whether the agent is active | **Manual**: User toggle | [sales_agents/router.py](../backend/sales_agents/router.py#L186) `update_sales_agent()` |

---

## Agent Personality & Behavior

| Column | Type | Default | Description | Population Source | Code Location |
|--------|------|---------|-------------|-------------------|---------------|
| `tone` | Text | 'professional' | Agent's personality tone (professional, friendly, casual) | **Manual**: User selection | [sales_agents/schemas.py](../backend/sales_agents/schemas.py) `SalesAgentUpdate` |
| `response_style` | Text | 'detailed' | Response verbosity (detailed, concise) | **Manual**: User selection | [sales_agents/schemas.py](../backend/sales_agents/schemas.py) `SalesAgentUpdate` |
| `language` | Text | 'en' | Language code for agent responses | **Manual**: User selection | [sales_agents/schemas.py](../backend/sales_agents/schemas.py) `SalesAgentUpdate` |
| `custom_instructions` | Text | null | Additional instructions appended to prompts | **Manual**: User input | [sales_agents/schemas.py](../backend/sales_agents/schemas.py) `SalesAgentUpdate` |

**LLM Usage**: These fields are used in local prompt building, not directly in Langfuse templates. See [sales_agent_prompt.py](../backend/sales_agents/sales_agent_prompt.py).

---

## Conversation Settings

| Column | Type | Default | Description | Population Source | Code Location |
|--------|------|---------|-------------|-------------------|---------------|
| `greeting_message` | Text | null | Opening message when user connects | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `fallback_message` | Text | null | Message when agent can't answer | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |

---

## Content Strategy

| Column | Type | Default | Description | Population Source | Code Location |
|--------|------|---------|-------------|-------------------|---------------|
| `use_active_deck` | Boolean | true | Include active presentation deck as context | **Manual**: User toggle | [sales_agents/schemas.py](../backend/sales_agents/schemas.py) |
| `use_all_videos` | Boolean | true | Include all org videos as context | **Manual**: User toggle | [sales_agents/schemas.py](../backend/sales_agents/schemas.py) |
| `use_documentation` | Boolean | false | Include crawled documentation | **Manual**: User toggle | [sales_agents/schemas.py](../backend/sales_agents/schemas.py) |
| `documentation_instructions` | Text | null | Instructions for how to use docs | **Manual**: User input | [sales_agents/schemas.py](../backend/sales_agents/schemas.py) |

---

## White-Label Identity Fields

These fields control the agent's white-label identity. They map to Langfuse template variables.

| Column | Type | Default | Description | Langfuse Variable | Population Source | Code Location |
|--------|------|---------|-------------|--------------------|-------------------|---------------|
| `agent_name` | Text | "Hobbes" | AI agent's persona name | `{{agent_name}}` | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `company_name` | Text | org name | Company name | `{{company_name}}` | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `product_description` | Text | null | 2-3 sentence product overview | Used in `{{base_instruction_block}}` | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `contact_email` | Text | "team@hihobbes.com" | Support contact email | `{{contact_email}}` | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `recap_email` | Text | null | Email for session recaps (null = disabled) | N/A | **Manual**: User input | [sales_agents/schemas.py](../backend/sales_agents/schemas.py) |

---

## White-Label Content Blocks

These fields contain full content sections that map to Langfuse `{{*_block}}` template variables.

| Column | Type | Description | Langfuse Variable | Population Source | Code Location |
|--------|------|-------------|--------------------|-------------------|---------------|
| `faq_content` | Text | 10-15 Q&A pairs in markdown | `{{faq_block}}` via `get_faq_instructions()` | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `conversation_flow` | Text | Golden Path scripts with phases | `{{conversation_flow_block}}` via `get_structured_conversation_flow()` | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `qualification_principles` | Text | SPICED/BANT framework | `{{qualification_block}}` via `get_discovery_framework()` | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `guardrails_content` | Text | Boundaries, error phrases | `{{guardrails_block}}` via `get_guardrails_and_boundaries()` | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `example_interactions` | Text | 5 complete conversation examples | `{{example_interactions_block}}` via `get_example_interactions()` | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |

**Prompt Building**: Content is parsed and formatted by helper functions in [sales_agent_prompt.py](../backend/sales_agents/sales_agent_prompt.py).

---

## Additional White-Label Fields

| Column | Type | Description | Langfuse Variable | Population Source | Code Location |
|--------|------|-------------|--------------------|-------------------|---------------|
| `booking_instructions` | Text | ICP definition, qualification checklist, booking language | `{{booking_block}}` via `get_booking_instructions()` | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `integrations_list` | Text | CRM, APIs, deployment options | `{{integrations_block}}` via `get_integrations_deployment()` | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `objection_responses` | Text | 15+ objections with responses | `{{objection_block}}` via `get_objection_handling_framework()` | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `calendar_link` | Text | Cal.com or booking URL | Not in prompts (stored only) | **Manual**: User input | [sales_agents/schemas.py](../backend/sales_agents/schemas.py) |
| `slide_talk_tracks` | Text | Talk track per slide type | `{{slide_talk_tracks_block}}` via `get_slide_talk_tracks()` | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |

---

## Company-Specific Dynamic Fields

These fields are auto-populated by Gemini with search grounding during config generation. They enable the agent to be aware of pricing, competitors, and target customers.

| Column | Type | Description | Langfuse Variable | Population Source | Code Location |
|--------|------|-------------|--------------------|-------------------|---------------|
| `pricing_summary` | Text | Brief pricing model summary | Used in `{{pricing_competitors_block}}` via `get_pricing_competitors()` | **Auto-Generated**: Gemini with search grounding | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `pricing_disclosure_status` | Text | One of: `publicly_available`, `contact_sales`, `not_disclosed` | Used in `{{pricing_competitors_block}}` via `get_pricing_competitors()` | **Auto-Generated**: Gemini with search grounding | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `competitor_positioning` | Text | Comma-separated competitor names | Used in `{{pricing_competitors_block}}` via `get_pricing_competitors()` | **Auto-Generated**: Gemini with search grounding | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `icp_criteria` | Text | Ideal Customer Profile criteria | Used in `{{booking_block}}` via `get_booking_instructions()` | **Auto-Generated**: Gemini with search grounding | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `services_offered` | Text | List of services/products offered | Used in `{{pricing_competitors_block}}` via `get_pricing_competitors()` | **Auto-Generated**: Gemini with search grounding | [config_generation_service.py](../backend/sales_agents/config_generation_service.py), [scripts/populate_services_offered.py](../backend/scripts/populate_services_offered.py) (for backfill) |
| `partners` | Text | Partners, sponsors, or strategic alliances | Used in `{{integrations_block}}` via `get_integrations_deployment()` | **Auto-Generated**: Gemini with search grounding | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `clients` | Text | Notable customers or case study references | Used in `{{pricing_competitors_block}}` via `get_pricing_competitors()` | **Auto-Generated**: Gemini with search grounding | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `privacy_compliance` | Text | Specific certifications (SOC 2, ISO 27001) and compliance standards (GDPR, HIPAA, CCPA) | Used in `{{pricing_competitors_block}}` via `get_pricing_competitors()` | **Auto-Generated**: Gemini with search grounding | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |

### Backfill Scripts

For existing agents that predate new fields, use these scripts to populate:

| Script | Command | Description |
|--------|---------|-------------|
| [regenerate_configs.py](../backend/scripts/regenerate_configs.py) | `docker compose exec fastapi python -m scripts.regenerate_configs --all` | Re-runs full Gemini config generation |
| [populate_services_offered.py](../backend/scripts/populate_services_offered.py) | `docker compose exec fastapi python -m scripts.populate_services_offered --all` | Populates only `services_offered` field |

---

## Entry Modal Customization

These fields control the email capture modal shown before the demo experience.

| Column | Type | Description | Population Source | Code Location |
|--------|------|-------------|-------------------|---------------|
| `entry_modal_logo_url` | Text | URL to the wordmark overlaid on the entry modal cover image | **Manual**: User upload via dashboard | [sales_agents/schemas.py](../backend/sales_agents/schemas.py) |
| `header_logo_url` | Text | URL to the light wordmark shown in the launcher header (top-left). Widget falls back to `entry_modal_logo_url` when NULL. | **Manual**: User upload via dashboard | [sales_agents/schemas.py](../backend/sales_agents/schemas.py) |
| `entry_modal_title` | Text | Modal title (e.g., "Experience Acme Corp") | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `entry_modal_description` | Text | 1-2 sentence description | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `entry_modal_button_text` | Text | CTA button text (e.g., "Start Your Demo") | **Auto-Generated**: Gemini config generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `background_screenshot_url` | Text | URL to background screenshot in Supabase storage | **Manual**: User upload via dashboard | [sales_agents/schemas.py](../backend/sales_agents/schemas.py) |

---

## Demo Configuration

| Column | Type | Description | Population Source | Code Location |
|--------|------|-------------|-------------------|---------------|
| `demo_slug` | Text (unique) | Public demo URL path (e.g., `/demo/acme`) | **Auto-Generated**: Derived from org slug, or manual override | [sales_agents/service.py](../backend/sales_agents/service.py) `_build_default_demo_slug()` |

---

## Config Generation Tracking

These fields track the state of AI config generation jobs. Previously stored in a separate `config_generation_jobs` table, now consolidated on the agent.

| Column | Type | Description | Population Source | Code Location |
|--------|------|-------------|-------------------|---------------|
| `generation_status` | String(20) | Status: `pending`, `generating`, `applying`, `completed`, `failed` | **System**: Updated during generation workflow | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) `_run_generation_job()` |
| `generation_started_at` | DateTime | When generation started | **System**: Set when job starts | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `generation_completed_at` | DateTime | When generation completed | **System**: Set when job finishes | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `generation_error_message` | Text | Error details if generation failed | **System**: Set on failure | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) `fail_generation()` |
| `generation_input_url` | Text | Company website URL used for research | **Input**: Provided when triggering generation | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |
| `generation_token_usage` | JSONB | Token usage metadata from Gemini | **System**: Returned by Gemini API | [config_generation_service.py](../backend/sales_agents/config_generation_service.py) |

---

## Timestamps

| Column | Type | Description | Population Source |
|--------|------|-------------|-------------------|
| `created_at` | DateTime | When the agent was created | Database default (`NOW()`) |
| `updated_at` | DateTime | Last update timestamp | Database trigger on update |

---

## Population Sources Summary

| Source | Fields | Description |
|--------|--------|-------------|
| **Manual (User Input)** | name, description, is_active, tone, response_style, language, custom_instructions, calendar_link, entry_modal_logo_url, background_screenshot_url, recap_email, content strategy flags | User-provided via dashboard or API |
| **Auto-Generated (Gemini Config)** | agent_name, company_name, product_description, contact_email, greeting_message, fallback_message, faq_content, conversation_flow, qualification_principles, guardrails_content, example_interactions, booking_instructions, integrations_list, objection_responses, slide_talk_tracks, entry_modal_*, pricing_summary, pricing_disclosure_status, competitor_positioning, icp_criteria, services_offered, partners, clients, privacy_compliance | Generated by Gemini 3 Pro with search grounding |
| **System/Database** | id, created_at, updated_at, generation_* tracking fields | Managed by database triggers or generation workflow |
| **Derived** | demo_slug | Computed from organization slug or manually overridden |

---

## Related Files

| File | Purpose |
|------|---------|
| [db/models/sales_agent.py](../backend/db/models/sales_agent.py) | SQLAlchemy model definition |
| [sales_agents/schemas.py](../backend/sales_agents/schemas.py) | Pydantic request/response schemas |
| [sales_agents/service.py](../backend/sales_agents/service.py) | Business logic for CRUD operations |
| [sales_agents/router.py](../backend/sales_agents/router.py) | FastAPI endpoints |
| [sales_agents/config_generation_service.py](../backend/sales_agents/config_generation_service.py) | Gemini config generation service |
| [sales_agents/config_generation_prompt.py](../backend/sales_agents/config_generation_prompt.py) | Prompt template for config generation |
| [sales_agents/sales_agent_prompt.py](../backend/sales_agents/sales_agent_prompt.py) | Prompt building from config fields |
| [scripts/regenerate_configs.py](../backend/scripts/regenerate_configs.py) | Re-run config generation for existing agents |
| [scripts/populate_services_offered.py](../backend/scripts/populate_services_offered.py) | Backfill script for services_offered field |
