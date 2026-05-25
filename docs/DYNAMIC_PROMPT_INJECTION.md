# Dynamic Prompt Injection Architecture

> How company-specific data flows from the database into the sales agent's system prompt.

## Table of Contents

- [Overview](#overview)
- [Architecture Diagram](#architecture-diagram)
- [Two Prompt Paths](#two-prompt-paths)
- [Complete Field Reference](#complete-field-reference)
- [New Company-Specific Fields (Feb 2026)](#new-company-specific-fields-feb-2026)
- [Config Generation Pipeline](#config-generation-pipeline)
- [Langfuse Integration & Syncing](#langfuse-integration--syncing)
- [Files Modified / Created](#files-modified--created)
- [Migration](#migration)
- [Diagnostic Tools](#diagnostic-tools)

---

## Overview

Each white-label company gets its own **SalesAgent** row in the database. When a voice call starts, the system compiles a ~17-21k character system prompt by:

1. Loading the company's `SalesAgent` record from Supabase
2. Building a `PromptConfig` dataclass with the company's values (or Hobbes defaults)
3. Passing that config through 24 modular section-builder functions
4. Assembling the sections into a single system prompt

The key design principle is **fallback to Hobbes defaults**: any field left `NULL` in the database automatically uses the hardcoded Hobbes content. Custom values override only the specific sections they apply to.

---

## Architecture Diagram

```
┌─────────────────────────────────────────────────────────────────────┐
│                        SUPABASE DATABASE                           │
│                                                                    │
│  sales_agents table                                                │
│  ┌─────────────────────────────────────────────────────────────┐   │
│  │ agent_name, company_name, contact_email,                    │   │
│  │ product_description, faq_content, conversation_flow,        │   │
│  │ qualification_principles, guardrails_content,               │   │
│  │ example_interactions, booking_instructions,                  │   │
│  │ integrations_list, objection_responses, calendar_link,      │   │
│  │ slide_talk_tracks, pricing_summary,                         │   │
│  │ pricing_disclosure_status, competitor_positioning,           │   │
│  │ icp_criteria, tone, response_style, language,               │   │
│  │ custom_instructions, greeting_message, fallback_message     │   │
│  └─────────────────────────────────────────────────────────────┘   │
└───────────────────────────────┬─────────────────────────────────────┘
                                │
                                ▼
┌─────────────────────────────────────────────────────────────────────┐
│              sales_agent_service.py                                 │
│                                                                    │
│  build_prompt_config(sales_agent) → PromptConfig                   │
│    Maps DB fields → PromptConfig dataclass                         │
│    NULL fields → Hobbes defaults (in prompt functions)              │
│                                                                    │
│  build_prompt_from_langfuse_or_local(sales_agent)                  │
│    Chooses Langfuse path or local path                             │
└───────────┬───────────────────────────────┬─────────────────────────┘
            │                               │
     ┌──────┴──────┐                ┌───────┴───────┐
     │ LANGFUSE    │                │ LOCAL PATH    │
     │ PATH        │                │               │
     │             │                │               │
     │ Fetches 24  │                │ Calls 24      │
     │ templates   │                │ get_*()       │
     │ from        │                │ functions     │
     │ Langfuse,   │                │ with full     │
     │ compiles    │                │ PromptConfig  │
     │ with 6      │                │               │
     │ variables:  │                │ All fields    │
     │ {{agent_    │                │ injected      │
     │   name}}    │                │ directly      │
     │ {{company_  │                │               │
     │   name}}    │                │               │
     │ {{contact_  │                │               │
     │   email}}   │                │               │
     │ {{pricing_  │                │               │
     │   block}}   │                │               │
     │ {{competi   │                │               │
     │ tor_block}} │                │               │
     │ {{icp_      │                │               │
     │   block}}   │                │               │
     └──────┬──────┘                └───────┬───────┘
            │                               │
            ▼                               ▼
     ┌──────────────────────────────────────────────┐
     │          FINAL SYSTEM PROMPT                  │
     │          (~17,000 - 21,000 chars)             │
     └──────────────────────────────────────────────┘
```

---

## Two Prompt Paths

### Path A: Langfuse (Production)

Used when `LANGFUSE_ENABLED=true`. The `langfuse_service.get_sales_agent_full_prompt()` function:

1. Fetches all 24 section templates from Langfuse
2. Compiles each with **6 template variables**: `{{agent_name}}`, `{{company_name}}`, `{{contact_email}}`, `{{pricing_block}}`, `{{competitor_block}}`, `{{icp_block}}`
3. Returns the concatenated prompt

Then `build_prompt_from_langfuse_or_local()`:
4. Pre-renders the 3 company-specific blocks via `render_pricing_block()`, `render_competitor_block()`, `render_icp_block()` using data from the SalesAgent record
5. Passes those pre-rendered blocks to `get_sales_agent_full_prompt()` for Langfuse template compilation
6. Applies behavioral overrides (tone, response_style, language, custom_instructions)

**Note**: Content section fields (FAQ, conversation flow, objection responses, etc.) are still baked into template text as Hobbes defaults. Only the 3 identity fields and 3 company-specific blocks are dynamically injected per company.

### Path B: Local (Development / Fallback)

Used when Langfuse is disabled or unavailable. The `build_prompt_from_sections()` function:

1. Creates a `PromptConfig` with all DB values → every section function reads its fields directly
2. Calls `get_all_default_sections(config)` → returns all 8 logical sections
3. Applies personality customizations, custom instructions, greeting overrides
4. Appends fallback message and company overlay

**Advantage**: Full field injection — every custom field is woven into the exact section where it's relevant.

---

## Complete Field Reference

### Category 1: Identity Fields (Langfuse Template Variables)

These 3 identity fields are injected into every Langfuse template at compile time:

| Field | DB Column | Default | Used In |
|-------|-----------|---------|---------|
| `agent_name` | `sales_agents.agent_name` | `"Hobbes"` | `get_base_greeting`, `get_base_instruction`, `get_initial_greeting_text`, `get_structured_conversation_flow`, `get_complete_few_shot_examples`, `get_brand_personality`, `get_faq_instructions` |
| `company_name` | `sales_agents.company_name` | `"Hobbes"` | `get_base_greeting`, `get_base_instruction`, `get_guardrails_and_boundaries`, `get_structured_conversation_flow`, `get_discovery_framework`, `get_complete_few_shot_examples`, `get_discovery_driven_demo_selection`, `get_brand_personality`, `get_booking_instructions`, `get_example_interactions`, `get_pricing_competitors`, `get_faq_instructions`, `get_overview_tour_section`, `get_opening_with_custom_greeting` |
| `contact_email` | `sales_agents.contact_email` | `"team@hihobbes.com"` | `get_base_instruction` only |

### Category 2: Product Identity (Local Path Only)

| Field | DB Column | Default | Used In |
|-------|-----------|---------|---------|
| `product_description` | `sales_agents.product_description` | Hobbes product description | `get_base_instruction` only |

### Category 3: Content Sections (Full Text Blocks)

These replace entire subsections of the prompt when populated:

| Field | DB Column | Default | Used In |
|-------|-----------|---------|---------|
| `faq_content` | `sales_agents.faq_content` | Hobbes FAQ | `get_faq_instructions` |
| `conversation_flow` | `sales_agents.conversation_flow` | Hobbes Golden Path flow | `get_structured_conversation_flow` |
| `qualification_principles` | `sales_agents.qualification_principles` | Hobbes SPICED framework | `get_discovery_framework` |
| `guardrails_content` | `sales_agents.guardrails_content` | Hobbes guardrails | `get_guardrails_and_boundaries` |
| `example_interactions` | `sales_agents.example_interactions` | Hobbes examples | `get_example_interactions` |

### Category 4: Additional White-Label Fields

| Field | DB Column | Default | Used In | Notes |
|-------|-----------|---------|---------|-------|
| `booking_instructions` | `sales_agents.booking_instructions` | Hobbes booking text | `get_booking_instructions` | Also receives ICP criteria injection |
| `integrations_list` | `sales_agents.integrations_list` | Hobbes integrations | `get_integrations_deployment` | |
| `objection_responses` | `sales_agents.objection_responses` | Hobbes objections | `get_objection_handling_framework` | |
| `calendar_link` | `sales_agents.calendar_link` | `None` | **⚠ NEVER USED** | Stored in DB and PromptConfig but no function reads it. Dead field. |
| `slide_talk_tracks` | `sales_agents.slide_talk_tracks` | `None` | `get_slide_talk_tracks` | |
| `fallback_message` | `sales_agents.fallback_message` | `None` | `get_guardrails_and_boundaries` + appended at end of prompt | |

### Category 5: Company-Specific Dynamic Fields (NEW — Feb 2026)

These are auto-extracted via Gemini web research during config generation:

| Field | DB Column | Default | Used In | Behavior |
|-------|-----------|---------|---------|----------|
| `pricing_summary` | `sales_agents.pricing_summary` | `None` | `get_pricing_competitors` | 3-way fallback based on disclosure status |
| `pricing_disclosure_status` | `sales_agents.pricing_disclosure_status` | `None` | `get_pricing_competitors` | Enum: `publicly_available`, `contact_sales`, `not_disclosed` |
| `competitor_positioning` | `sales_agents.competitor_positioning` | `None` | `get_pricing_competitors` | Comma-separated competitor names |
| `icp_criteria` | `sales_agents.icp_criteria` | `None` | `get_booking_instructions` | Injected into qualification section via `{{icp_block}}` |

**Langfuse Template Variables**: These 4 fields are exposed to Langfuse via 3 pre-rendered block variables:

| Template Variable | Render Helper | Used In Template | Source Fields |
|-------------------|---------------|------------------|---------------|
| `{{pricing_block}}` | `render_pricing_block()` | `get_pricing_competitors` | `pricing_summary`, `pricing_disclosure_status` |
| `{{competitor_block}}` | `render_competitor_block()` | `get_pricing_competitors` | `competitor_positioning` |
| `{{icp_block}}` | `render_icp_block()` | `get_booking_instructions` | `icp_criteria` |

#### Pricing 3-Way Fallback Logic

In `get_pricing_competitors()`:

```python
if pricing_summary and status == "publicly_available":
    # Show actual pricing: "Starter $49/mo, Growth $149/mo..."
elif status == "contact_sales":
    # "Customized per customer. Do NOT speculate. Guide to team."
else:  # not_disclosed or unknown
    # "Not publicly available. Guide to team for details."
```

#### ICP Injection into Booking

In `get_booking_instructions()`, when `icp_criteria` is populated:

```
Before offering to schedule a meeting, check that the prospect matches:
{icp_criteria}
If uncertain, ask a gentle qualifying question first.
```

### Category 6: Behavioral Overrides (Direct SalesAgent Fields, NOT via PromptConfig)

These are read directly from the `SalesAgent` model in `build_prompt_from_sections()`, not through `PromptConfig`:

| Field | DB Column | Default | How Applied |
|-------|-----------|---------|-------------|
| `tone` | `sales_agents.tone` | `None` | Passed to `build_personality_customization()` → injected into personality section |
| `response_style` | `sales_agents.response_style` | `None` | Passed to `build_personality_customization()` |
| `language` | `sales_agents.language` | `None` | Passed to `build_personality_customization()` |
| `custom_instructions` | `sales_agents.custom_instructions` | `None` | Appended to "approach" section via `augment_section()` |
| `greeting_message` | `sales_agents.greeting_message` | `None` | Replaces entire opening section via `get_opening_with_custom_greeting()` |
| `use_active_deck` | `sales_agents.use_active_deck` | `False` | Content strategy note in prompt |
| `use_all_videos` | `sales_agents.use_all_videos` | `False` | Content strategy note in prompt |

---

## New Company-Specific Fields (Feb 2026)

### What Changed

Added 8 new fields that are automatically populated via Gemini web research when a new SalesAgent is generated:

**Pricing & Positioning (4 fields):**
1. **`pricing_summary`** — Pricing tiers/model from public info (e.g., "Starter $49/mo, Growth $149/mo, Enterprise custom")
2. **`pricing_disclosure_status`** — How openly the company shares pricing: `publicly_available` | `contact_sales` | `not_disclosed`
3. **`competitor_positioning`** — Comma-separated list of named competitors (e.g., "Clari, Gong, Chorus")
4. **`icp_criteria`** — Ideal Customer Profile criteria (e.g., "- B2B SaaS, 50-500 employees\n- VP Sales, RevOps")

**Company Context (4 fields):**
5. **`services_offered`** — List of main services/products offered by the company (comma-separated or bullet points)
6. **`partners`** — Partners, sponsors, or strategic alliances (comma-separated)
7. **`clients`** — Notable customers, clients, or case study references (comma-separated)
8. **`privacy_compliance`** — Specific certifications (SOC 2 Type II, ISO 27001) and compliance standards (GDPR, HIPAA, CCPA)

### Why These Fields

| Field | Problem Solved |
|-------|----------------|
| `pricing_summary` + `pricing_disclosure_status` | Agent previously had no pricing awareness. Would either hallucinate numbers or refuse to discuss pricing at all. Now it adapts behavior based on the company's actual pricing transparency. |
| `competitor_positioning` | Agent couldn't acknowledge competitors by name. Now it can say "I see you're comparing us to Clari" instead of generic responses. |
| `icp_criteria` | Agent would offer to book meetings with unqualified leads. Now it gently qualifies before offering a booking. |
| `services_offered` | Agent can now accurately describe what the company offers instead of using generic product descriptions. |
| `partners` | Agent can mention relevant partnerships when discussing integrations or ecosystem. |
| `clients` | Agent can reference notable customers to build credibility during demos. |
| `privacy_compliance` | Agent can address security/compliance questions with specific certifications instead of deflecting. |

### Default Handling

**All new fields follow a "no data, no section" principle:**
- When a field is NULL or empty in the database, its corresponding section is NOT added to the prompt
- This prevents the agent from having to deflect or provide generic responses
- The render functions (`render_services_block()`, `render_partners_block()`, `render_clients_block()`, `render_privacy_compliance_block()`) return empty strings when their data is missing
- Section functions like `get_pricing_competitors()` only append non-empty blocks

### How They're Populated

1. **During config generation** (`config_generation_service.py`):
   - Gemini crawls the company website using Google Search grounding
   - Extracts all 8 fields as part of the `GeneratedSalesAgentConfig` dataclass
   - Values are saved to the `sales_agents` table

2. **During prompt compilation** (`sales_agent_service.py`):
   - `build_prompt_config()` maps DB values into `PromptConfig`
   - For the **local path**: `get_pricing_competitors()`, `get_integrations_deployment()`, and `get_booking_instructions()` read the fields directly from `PromptConfig`
   - For the **Langfuse path**: Render helper functions pre-render the blocks:
     - `render_pricing_block(company_name, pricing_summary, pricing_disclosure_status)` → included in `{{pricing_competitors_block}}`
     - `render_competitor_block(company_name, competitor_positioning)` → included in `{{pricing_competitors_block}}`
     - `render_icp_block(company_name, icp_criteria)` → `{{icp_block}}`
     - `render_services_block(company_name, services_offered)` → included in `{{pricing_competitors_block}}`
     - `render_partners_block(company_name, partners)` → included in `{{integrations_block}}`
     - `render_clients_block(company_name, clients)` → included in `{{pricing_competitors_block}}`
     - `render_privacy_compliance_block(company_name, privacy_compliance)` → included in `{{pricing_competitors_block}}`
   - These pre-rendered blocks are passed to `langfuse_service.get_sales_agent_full_prompt()` and injected into the template at compile time

### Block Mapping Summary

| DB Column | Render Function | Included In Block |
|-----------|-----------------|-------------------|
| `pricing_summary` + `pricing_disclosure_status` | `render_pricing_block()` | `{{pricing_competitors_block}}` |
| `competitor_positioning` | `render_competitor_block()` | `{{pricing_competitors_block}}` |
| `services_offered` | `render_services_block()` | `{{pricing_competitors_block}}` |
| `clients` | `render_clients_block()` | `{{pricing_competitors_block}}` |
| `privacy_compliance` | `render_privacy_compliance_block()` | `{{pricing_competitors_block}}` |
| `icp_criteria` | `render_icp_block()` | `{{booking_block}}` |
| `partners` | `render_partners_block()` | `{{integrations_block}}` |

### Template Variable Example (Langfuse Path)

The `get_pricing_competitors` Langfuse template contains:
```
{{pricing_competitors_block}}
```

At compile time, `{{pricing_competitors_block}}` is pre-rendered by `get_pricing_competitors(config)` which internally calls all the render functions and concatenates only the non-empty blocks.

For example, if the company has pricing data and notable clients:
```
### PRICING AND COMPETITORS

Pricing:
- Starter ($49/mo), Growth ($149/mo), Enterprise (custom)
- For detailed quotes or custom plans, guide them to the team

Competitors:
- You may encounter questions about: Clari, Gong, Chorus
- Stay factual and respectful - acknowledge them but do not compare features

Notable Customers:
- Acme Corp works with: Microsoft, Google, Salesforce
- Reference these customer examples when building credibility
```

If the company has NO clients data, the "Notable Customers" section is simply omitted.

And `{{competitor_block}}` becomes:
```
## Competitive Landscape
Key competitors to Acme Corp: Clari, Gong, Chorus
Stay factual. Don't bash competitors.
```

If the fields are NULL, the blocks render as empty strings, so the template gracefully degrades.

---

## Config Generation Pipeline

When a new company is onboarded, the config generation service:

```
Company URL → Gemini crawls website → Extracts fields → Saves to DB
```

**File**: `backend/sales_agents/config_generation_service.py`

The `GeneratedSalesAgentConfig` Pydantic model includes all extractable fields. Gemini is given the `SALES_AGENT_FIELDS` list which describes each field and what to extract.

**Key limitation**: Gemini structured output and Google Search cannot be combined. The service uses a two-step approach:
1. Step 1: Use Google Search to research the company (unstructured)
2. Step 2: Use structured output to extract fields from the research

**Prompt**: `backend/sales_agents/config_generation_prompt.py` — contains instructions for Gemini on how to extract each field, including the 4 new ones.

---

## Langfuse Integration & Syncing

### Current State

The Langfuse deployment has 24 section prompts. Each is a text template compiled with template variables.

**Identity Variables (3):**
- `{{agent_name}}` — AI agent persona name
- `{{company_name}}` — Company name
- `{{contact_email}}` — Contact email

**Pre-rendered Content Block Variables (11):**
- `{{base_instruction_block}}` — Product description and agent role
- `{{guardrails_block}}` — Boundaries and truth requirements
- `{{conversation_flow_block}}` — Golden Path conversation structure
- `{{qualification_block}}` — Discovery/qualification framework
- `{{objection_block}}` — Objection handling framework
- `{{booking_block}}` — ICP criteria and booking instructions
- `{{example_interactions_block}}` — Example conversation interactions
- `{{integrations_block}}` — Integrations, deployment info, and partners
- `{{pricing_competitors_block}}` — Pricing, competitors, services, clients, privacy/compliance
- `{{faq_block}}` — FAQ responses
- `{{slide_talk_tracks_block}}` — Slide presentation talk tracks

**How Block Variables Include New Fields:**
- `{{pricing_competitors_block}}` includes: `services_offered`, `clients`, `privacy_compliance` (via render functions)
- `{{integrations_block}}` includes: `partners` (via `render_partners_block()`)
- `{{booking_block}}` includes: `icp_criteria` (via `render_icp_block()`)

Unused variables in a template are silently ignored by the Langfuse SDK, so all variables are passed to every `prompt.compile()` call.

### Syncing Mechanism

**Script**: `backend/scripts/sync_prompts_to_langfuse.py`

The `_templatize_prompt()` function does regex replacement:
- `"Hobbes"` → `{{agent_name}}` or `{{company_name}}` (context-dependent)
- `"team@hihobbes.com"` → `{{contact_email}}`

To sync:
```bash
# Dry run (shows what would change):
docker compose exec fastapi python -m scripts.sync_prompts_to_langfuse --sync --dry-run

# Actually sync:
docker compose exec fastapi python -m scripts.sync_prompts_to_langfuse --sync
```

### Sync Status (Feb 2026)

**✅ Synced** — All 24 prompts have been synced to Langfuse with the new template variables.

Key templates updated:
- `get_pricing_competitors` — uses `{{pricing_competitors_block}}` which is pre-rendered to include pricing, competitors, services, clients, and privacy/compliance
- `get_booking_instructions` — uses `{{booking_block}}` which is pre-rendered to include ICP criteria
- `get_integrations_deployment` — uses `{{integrations_block}}` which is pre-rendered to include partners

The pre-rendered block approach means:
- If a company has data → blocks render with company-specific content
- If a company has NULL fields → sub-sections within blocks are omitted (render functions return empty strings)
- The template gracefully degrades without showing empty sections

---

## Files Modified / Created

### Modified Files (Implementation)

| File | What Changed |
|------|-------------|
| `backend/phone/prompts/sales_agent_prompt.py` | Added 8 new fields to `PromptConfig` dataclass (`pricing_summary`, `pricing_disclosure_status`, `competitor_positioning`, `icp_criteria`, `services_offered`, `partners`, `clients`, `privacy_compliance`). Updated `get_pricing_competitors()` to include services, clients, and privacy/compliance. Updated `get_integrations_deployment()` to include partners. Updated `get_booking_instructions()` with ICP criteria injection. Added 7 render helper functions (`render_pricing_block`, `render_competitor_block`, `render_icp_block`, `render_services_block`, `render_partners_block`, `render_clients_block`, `render_privacy_compliance_block`). |
| `backend/phone/services/sales_agent_service.py` | Updated `build_prompt_config()` to map all 8 new DB fields. Updated `build_prompt_from_langfuse_or_local()` to pre-render blocks via render helpers and pass them to Langfuse. |
| `backend/db/models/sales_agent.py` | Added 8 new `Column` definitions + updated `to_dict()`. |
| `backend/sales_agents/config_generation_service.py` | Added 8 fields to `GeneratedSalesAgentConfig` + `SALES_AGENT_FIELDS` list. |
| `backend/sales_agents/config_generation_prompt.py` | Added extraction instructions for all 8 new fields. |
| `backend/sales_agents/schemas.py` | Added 8 `Optional[str]` fields to `SalesAgentBase` and `SalesAgentUpdate`. |
| `backend/services/langfuse_service.py` | Updated `get_sales_agent_full_prompt()` to accept and pass all block variables to `prompt.compile()`. |
| `backend/scripts/sync_prompts_to_langfuse.py` | Updated PromptDefinitions to use block template variables. |
| `backend/phone/prompts/__init__.py` | Added exports for all 7 render helper functions. |

### Created Files

| File | Purpose |
|------|--------|
| `supabase/migrations/20260203000000_add_company_specific_fields_to_sales_agents.sql` | Migration: 4 `ALTER TABLE ADD COLUMN` statements for pricing/competitor/ICP fields. **Applied.** |
| `supabase/migrations/20260209000000_add_services_offered_to_sales_agents.sql` | Migration: Adds `services_offered` column. **Applied.** |
| `supabase/migrations/20250209120000_add_partners_clients_security.sql` | Migration: Adds `partners`, `clients`, `privacy_compliance` columns. **Applied.** |
| `backend/scripts/run_migration.py` | One-time migration runner for new columns. |
| `backend/scripts/verify_migration.py` | Verification script confirming new columns exist. |
| `docs/company_prompts_dump.txt` | Latest prompt dump output (generated by the script). |
| `docs/DYNAMIC_PROMPT_INJECTION.md` | This documentation file. |

---

## Migration

The migrations add 8 nullable text columns across 3 migration files:

```sql
-- 20260203000000_add_company_specific_fields_to_sales_agents.sql
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS pricing_summary TEXT;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS pricing_disclosure_status TEXT;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS competitor_positioning TEXT;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS icp_criteria TEXT;

-- 20260209000000_add_services_offered_to_sales_agents.sql
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS services_offered TEXT;

-- 20250209120000_add_partners_clients_security.sql
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS partners TEXT;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS clients TEXT;
ALTER TABLE sales_agents ADD COLUMN IF NOT EXISTS privacy_compliance TEXT;
```

**Status**: ✅ All migrations applied (Feb 2026).

To re-apply if needed:
```bash
# Via Docker:
docker compose exec fastapi python -m scripts.run_migration

# Or manually:
psql $DATABASE_URL -f supabase/migrations/20260203000000_add_company_specific_fields_to_sales_agents.sql
psql $DATABASE_URL -f supabase/migrations/20260209000000_add_services_offered_to_sales_agents.sql
psql $DATABASE_URL -f supabase/migrations/20250209120000_add_partners_clients_security.sql
```

---

### Known Dead Fields

| Field | Status | Notes |
|-------|--------|-------|
| `calendar_link` | **DEAD** | Stored in DB and PromptConfig but NO prompt function ever reads it. Consider removing or wiring into `get_booking_instructions()`. |
