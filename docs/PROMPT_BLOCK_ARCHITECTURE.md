# Prompt Block Architecture

This document captures the new runtime direction for sales-agent prompts.

## Goal

Stop treating the runtime prompt as a list of many Langfuse sections.

Keep the same coaching and prompt-optimization flow against the compiled org
prompt snapshot, but make generic runtime assembly cheaper and simpler:

1. Locked Hobbes block at the top
2. Company-editable middle block
3. Tools and action-policy block
4. Hidden runtime asset blocks appended last

## Runtime Model

### 1. Hobbes Proprietary Section

Owned by Hobbes and not customer-editable.

Current contents:
- Voice conversation rules
- Hard guardrails and truthfulness rules
- Transition phrases
- Voice edge cases
- Error recovery

Langfuse source:
- `get_hobbes_proprietary_section`

### 2. Company Context And Coaching Section

Generated at runtime from org configuration and intended to become the primary
customer-editable prompt body in the UI.

Current contents are still derived from existing DB fields:
- Base instruction / company context
- Custom instructions
- Conversation flow
- Discovery framework
- Demo selection guidance
- Brand personality additions
- Objection handling
- Booking guidance
- Example interactions
- Integrations / deployment
- Pricing / competitors
- FAQ
- Slide talk tracks

This block preserves the existing internal headings so the optimizer and prompt
review flows can continue to parse the compiled prompt snapshot without a new
policy system.

### 3. Tools And Action Policy

Served from a global Langfuse block for default-capability orgs, with local
capability-aware fallback when an org disables videos, slides, or enables
documentation-only flows.

Current contents:
- Tool disambiguation rules
- Tool trigger conditions
- Few-shot examples
- Tool usage instructions
- Optional org-level documentation usage preferences

This keeps hard tool semantics centralized while still allowing org-specific
tool preferences to be layered in from DB when needed.

### 4. Hidden Runtime Asset Blocks

Still appended after prompt assembly and not exposed as editable text:
- Presentation section
- Documentation catalog section
- Video segment catalog section

## Langfuse Plan

### Keep

- Org-specific full prompt snapshots
- `get_hobbes_proprietary_section`
- `get_tools_action_policy_section`

### Draft Workflow

Before replacing `get_hobbes_proprietary_section`, generate a reviewable draft
from the current live Langfuse sections:

`python -m scripts.synthesize_hobbes_proprietary_section --label production`

That draft should be reviewed, then synced into Langfuse as the canonical
Hobbes block, and only then used as the validation anchor for prompt-block
migration.

### Legacy Fallback Only

These are no longer the preferred generic runtime path and can be retired after
backfill + rollout confidence:

- `get_voice_conversation_rules`
- `get_base_instruction`
- `get_guardrails_and_boundaries`
- `get_structured_conversation_flow`
- `get_qualification_principles`
- `get_transition_phrases`
- `get_tool_disambiguation_rules`
- `get_tool_trigger_conditions`
- `get_complete_few_shot_examples`
- `get_tool_usage_instructions`
- `get_discovery_driven_demo_selection`
- `get_brand_personality`
- `get_objection_handling_framework`
- `get_booking_instructions`
- `get_example_interactions`
- `get_integrations_deployment`
- `get_pricing_competitors`
- `get_faq_instructions`
- `get_slide_talk_tracks`
- `get_voice_edge_cases`
- `get_error_recovery`
- `get_slide_usage_instructions`
- `get_slide_vs_video_guidance`

## Performance Impact

Generic runtime prompt assembly now has a fast path:

- first try org snapshot
- otherwise fetch global Hobbes and tools blocks from Langfuse for
  default-capability orgs
- fall back to local block builders for capability-restricted orgs
- assemble the company block from DB and append runtime asset sections

That avoids the previous multi-prompt generic fetch path in the common case
while keeping org snapshots in Langfuse as the served runtime artifact.
