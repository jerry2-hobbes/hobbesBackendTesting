"""
Prompt template for SalesAgent config generation using Gemini 3 Pro with search grounding.

This module builds the prompt that instructs Gemini to research a company
and generate a complete SalesAgent configuration in the new prompt-block
architecture.
"""

from voice_pipeline.prompts.sales_agent_prompt import PromptConfig
from voice_pipeline.services.sales_agent.prompt_blocks import build_tools_policy_prompt_block


def _strip_leading_block_heading(text: str, heading: str) -> str:
    cleaned = (text or "").strip()
    if cleaned.startswith(heading):
        return cleaned[len(heading):].lstrip("\n").strip()
    return cleaned


def get_prompt_block_contract() -> str:
    """Build a strict contract for block-native config generation."""
    return "\n".join(
        [
            "## PROMPT BLOCK CONTRACT (MUST FOLLOW)",
            "Generate the new prompt architecture directly.",
            "Prompt content should be returned in exactly these block-shaped fields:",
            "- `company_prompt_body`: the full editable company/coaching middle block",
            "- `tools_policy_prompt`: org-specific tool preferences only; return an empty string when the global tools contract is enough",
            "",
            "Rules for `company_prompt_body`:",
            "- Return BODY CONTENT ONLY, not `# COMPANY CONTEXT AND COACHING SECTION`",
            "- Use internal `##` headings to organize the block",
            "- Prefer 5-8 sections total",
            "- Recommended order: role/positioning/tone, opening, discovery/framework, demo/proof strategy, objections/competitors, pricing/booking/integrations, fallback/escalation",
            "- Keep company-specific sales flow, messaging, proofs, and objection handling here",
            "",
            "Rules for `tools_policy_prompt`:",
            "- Return BODY CONTENT ONLY, not `# TOOLS AND ACTION POLICY`",
            "- Keep only the org-specific delta from the global tool contract",
            "- Preserve preferences about when to favor video vs slides vs docs",
            "- Preserve slide/presentation preferences when they matter for this customer",
            "- Do not restate generic visibility rules, tool definitions, or generic execution pattern guidance",
        ]
    )


def get_prompt_block_templates() -> str:
    """Get prompt block templates that do not depend on legacy company defaults."""
    config = PromptConfig()
    tools_block = _strip_leading_block_heading(
        build_tools_policy_prompt_block(config, sales_agent=None),
        "# TOOLS AND ACTION POLICY",
    )

    return f"""## TEMPLATES TO ADAPT (Current Hobbes Block Defaults)

The global Hobbes proprietary section is handled separately and must NOT be regenerated here.

---

### TEMPLATE FOR: tools_policy_prompt
Adapt this only when the company needs org-specific tool preferences:

{tools_block}
"""


def build_generation_prompt(
    company_website_url: str,
    presentation_text: str = "",
    crawled_content: str = "",
    interviewer_context: str = "",
) -> str:
    """
    Build prompt that leverages Gemini's search grounding for company research
    and the new prompt-block architecture.
    """
    presentation_section = ""
    if presentation_text:
        presentation_section = f"""

## Presentation Materials (Additional Context)
The following content is from the company's presentation deck. Use this to inform your research
and ensure consistency with their official messaging:

{presentation_text}
"""

    crawled_section = ""
    if crawled_content:
        crawled_section = f"""

## Pre-Crawled Page Content (HIGH PRIORITY - Use This Data First)
The following text was extracted directly from the company's website pages.
This is REAL, VERIFIED content — use it as your PRIMARY source of truth.
Only use Google Search to fill in gaps not covered by this pre-crawled data.

IMPORTANT: If pricing information appears in the pre-crawled content below,
you MUST extract it into pricing_summary. Do NOT mark pricing as "not_disclosed"
if it appears anywhere in this content.

{crawled_content}
"""

    interviewer_section = ""
    if interviewer_context:
        interviewer_section = f"""

## Onboarding Interview Context (HIGH PRIORITY)
The following context was captured directly during onboarding interviews for this company.
Treat this as first-party guidance about messaging, objections, use cases, and buyer context.
Use it to shape the editable company block and org-specific tool preferences, while still grounding facts against current website/docs data.

{interviewer_context}
"""

    block_templates = get_prompt_block_templates()
    structure_contract = get_prompt_block_contract()

    return f"""You are an expert B2B sales enablement consultant generating a Hobbes sales-agent configuration.

IMPORTANT:
- Generate prompt content directly in the new prompt-block architecture.
- Do NOT generate the Hobbes proprietary section. That is global and already managed separately.
- Do generate the editable company coaching block and any org-specific tool preferences.

{block_templates}

---
{structure_contract}
{crawled_section}
{interviewer_section}
## Your Task

### STEP 1: RESEARCH THE COMPANY
Use Google Search to deeply research the company at {company_website_url}

**Primary searches (product & pricing - BE THOROUGH):**
- Search for: "{company_website_url} product features pricing"
- Search for: "{company_website_url}/pricing" or "{company_website_url}/plans" or "{company_website_url}/pricing-page"
- Search for: "{company_website_url} pricing tiers cost"
- Search for: "{company_website_url} how much does it cost"
- Search for: "{company_website_url} integrations API documentation"

**Customer & case studies searches:**
- Search for: "{company_website_url} customer reviews case studies"
- Search for: "{company_website_url}/customers" or "{company_website_url}/case-studies"
- Search for: "{company_website_url} testimonials logos"

**FAQ & help content searches:**
- Search for: "{company_website_url}/faq" or "{company_website_url}/help"
- Search for: "{company_website_url} frequently asked questions"
- Search for: "{company_website_url}/support" or "{company_website_url}/docs"

**Partners & integrations searches:**
- Search for: "{company_website_url}/partners" or "{company_website_url}/integrations"
- Search for: "{company_website_url} partner program ecosystem"

**Security & compliance searches:**
- Search for: "{company_website_url}/security" or "{company_website_url}/trust"
- Search for: "{company_website_url} SOC2 GDPR compliance"
- Search for: "{company_website_url}/privacy" privacy policy

**Competitor research:**
- Search for: "{company_website_url} competitors comparison"
- Search for: "{company_website_url} vs" alternatives

Explore their website, documentation, blog posts, press releases
{presentation_section}
### STEP 2: GENERATE THE BLOCKS
Generate these prompt-related fields directly:

- **company_prompt_body**:
  - The full editable middle block for this company
  - Include positioning, opening, discovery style, proof/demo strategy, objections, pricing/booking/integrations, and fallback/escalation where relevant
  - Use concise `##` headings and keep the block clean enough for direct customer editing
  - Preserve only company-specific behavior; do not restate global Hobbes operating rules

- **tools_policy_prompt**:
  - Keep only org-specific tool preferences
  - Include preferences about video vs slides vs docs when they matter
  - Include slide-first or presentation-heavy preferences if the company clearly wants that
  - Include demo-routing preferences when useful
  - Return an empty string if there is no meaningful org-specific delta beyond the global tools block

### STEP 3: GENERATE THE NON-PROMPT FIELDS
Also generate these research-backed operational fields:

- **agent_name**: Choose a friendly name (like 'Alex' or 'Sophie') that fits the company's brand personality
- **contact_email**: Support email from website, or use team@[domain].com format
- **pricing_summary**: PRIORITY - If pricing is publicly available on the website, summarize tiers/model briefly. Set to null ONLY if truly not publicly listed anywhere on the site.
- **pricing_disclosure_status**: Must be one of exactly `publicly_available`, `contact_sales`, `not_disclosed`
- **competitor_positioning**: Comma-separated list of direct competitor company names found during research
- **icp_criteria**: 2-3 bullets describing target industries, company sizes, and buyer personas
- **features**: Key product features as a bullet-point list
- **use_cases**: Primary use cases and scenarios the product addresses
- **partners**: Comma-separated list of partners or ecosystem relationships
- **clients**: Comma-separated list of notable customers or case study references
- **privacy_compliance**: Specific certification and compliance names from security/trust/privacy pages
- **entry_modal_title**: Catchy title for email capture modal
- **entry_modal_description**: 1-2 sentence description for the email capture modal
- **entry_modal_button_text**: CTA button text

## Quality Guidelines
- Preserve the overall strength and clarity of the Hobbes templates, but make them company-specific
- Keep `company_prompt_body` materially cleaner than a legacy prompt dump
- Prefer concise bullets and short paragraphs over long scripted examples
- Do not include top-level wrapper headings for either prompt block
- Do not duplicate the global Hobbes or global tools contract inside the generated blocks
- Base all claims on research, presentation materials, and interviewer context
- Maintain consistent terminology with the target company's branding
- No trailing whitespace, no repeated double spaces, and no more than one blank line between paragraphs
"""


def format_presentation_slides(slides: list) -> str:
    """
    Format presentation slides into text context for the prompt.

    Args:
        slides: List of PresentationSlide objects with title, content_summary, key_points, topics

    Returns:
        Formatted text string
    """
    if not slides:
        return ""

    slide_texts = []
    for slide in slides:
        slide_text = f"## Slide {slide.slide_number}: {slide.title or 'Untitled'}\n"
        if hasattr(slide, 'content_summary') and slide.content_summary:
            slide_text += f"Summary: {slide.content_summary}\n"
        if hasattr(slide, 'key_points') and slide.key_points:
            key_points_str = ', '.join(slide.key_points) if isinstance(slide.key_points, list) else slide.key_points
            slide_text += f"Key Points: {key_points_str}\n"
        if hasattr(slide, 'topics') and slide.topics:
            topics_str = ', '.join(slide.topics) if isinstance(slide.topics, list) else slide.topics
            slide_text += f"Topics: {topics_str}\n"
        slide_texts.append(slide_text)

    return "\n".join(slide_texts)
