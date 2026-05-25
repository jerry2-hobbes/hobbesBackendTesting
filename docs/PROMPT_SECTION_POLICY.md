# Sales Agent Prompt Section Policy

This document defines the global section policy model for voice-agent prompts:

- `LOCKED`: shared behavior that organizations cannot override
- `HYBRID`: locked base behavior + organization-specific additions
- `COMPANY`: organization-specific content block
- `DEPRECATED`: legacy prompts kept only for cleanup/audit visibility

Source of truth: `backend/services/prompt_section_policy.py`

## Core Rules

1. The section policy model is global and identical for all organizations.
2. Organizations can vary section content, but not the section schema/order.
3. Langfuse runtime assembly uses the active section list from `get_langfuse_section_names()`.
4. Company-editable fields are mapped from DB fields using `get_company_section_field_map()`.

## Active Sections

| Section Prompt | Type | Company Field (if editable) |
| --- | --- | --- |
| `get_voice_conversation_rules` | `LOCKED` |  |
| `get_base_instruction` | `HYBRID` | `product_description` |
| `get_guardrails_and_boundaries` | `HYBRID` | `guardrails_content` |
| `get_structured_conversation_flow` | `COMPANY` | `conversation_flow` |
| `get_qualification_principles` | `COMPANY` | `qualification_principles` |
| `get_transition_phrases` | `LOCKED` |  |
| `get_tool_disambiguation_rules` | `LOCKED` |  |
| `get_tool_trigger_conditions` | `LOCKED` |  |
| `get_tool_usage_instructions` | `LOCKED` |  |
| `get_complete_few_shot_examples` | `LOCKED` |  |
| `get_discovery_driven_demo_selection` | `HYBRID` | `demo_selection_guidance` |
| `get_brand_personality` | `HYBRID` | `brand_personality_content` |
| `get_objection_handling_framework` | `COMPANY` | `objection_responses` |
| `get_booking_instructions` | `COMPANY` | `booking_instructions` |
| `get_example_interactions` | `COMPANY` | `example_interactions` |
| `get_integrations_deployment` | `COMPANY` | `integrations_list` |
| `get_pricing_competitors` | `COMPANY` | `pricing_competitors_content` |
| `get_faq_instructions` | `COMPANY` | `faq_content` |
| `get_voice_edge_cases` | `LOCKED` |  |
| `get_error_recovery` | `LOCKED` |  |
| `get_slide_usage_instructions` | `LOCKED` |  |
| `get_slide_talk_tracks` | `COMPANY` | `slide_talk_tracks` |
| `get_slide_vs_video_guidance` | `LOCKED` |  |

## Deprecated Sections

The following are intentionally excluded from active Langfuse assembly:

- `get_base_greeting`
- `get_accuracy_guardrails`
- `get_anti_hallucination_examples`
- `get_graceful_closing`
- `get_communication_style`
- `get_conversation_excellence_standards`
- `get_presentation_slide_examples`
- `get_schedule_meeting_examples`

## Runtime Composition Behavior

### `LOCKED`
Used exactly as defined in prompt templates/Langfuse sections.

### `HYBRID`
Composed as:

1. Locked section base
2. `### COMPANY-SPECIFIC INSTRUCTIONS`
3. Company content from the mapped DB field

### `COMPANY`
Stored in DB as company content and injected into the matching section slot during Langfuse prompt assembly.

## Related Implementation

- Policy model: `backend/services/prompt_section_policy.py`
- Langfuse prompt assembly: `backend/services/langfuse_service.py`
- Sales-agent section overrides: `backend/phone/services/sales_agent_service.py`
- Config generation prompt contract: `backend/sales_agents/config_generation_prompt.py`
- Config generation sanitization: `backend/sales_agents/config_generation_service.py`
