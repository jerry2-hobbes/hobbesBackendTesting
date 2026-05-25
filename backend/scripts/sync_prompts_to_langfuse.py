#!/usr/bin/env python3
"""
Langfuse Prompt Sync Script

This script manages the synchronization of sales agent prompts to Langfuse.
It can be run as a one-time migration or periodically to update prompts.

Usage:
    # List existing prompts in Langfuse
    python -m scripts.sync_prompts_to_langfuse --list
    
    # Sync all prompts (create new or update existing)
    python -m scripts.sync_prompts_to_langfuse --sync
    
    # Dry run (show what would be synced without making changes)
    python -m scripts.sync_prompts_to_langfuse --sync --dry-run
    
    # Verify prompts exist and can be fetched
    python -m scripts.sync_prompts_to_langfuse --verify

Environment variables required:
    LANGFUSE_SECRET_KEY: Your Langfuse secret key
    LANGFUSE_PUBLIC_KEY: Your Langfuse public key
    LANGFUSE_BASE_URL: Langfuse base URL (optional, defaults to cloud.langfuse.com)
"""

import os
import sys
import argparse
import logging
from typing import Optional, Dict, Any, List, Tuple
from dataclasses import dataclass
from pathlib import Path

# Add backend to path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services.prompt_section_policy import get_langfuse_section_names

# Configure logging first
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Load environment variables from .env file
try:
    from dotenv import load_dotenv
    
    # Try to find .env file in parent directory (project root)
    script_dir = Path(__file__).resolve().parent
    backend_dir = script_dir.parent
    project_root = backend_dir.parent
    env_file = project_root / ".env"
    
    if env_file.exists():
        load_dotenv(env_file)
        logger.info(f"Loaded environment variables from {env_file}")
    else:
        logger.warning(f".env file not found at {env_file}")
except ImportError:
    logger.warning("python-dotenv not installed. Install with: pip install python-dotenv")


@dataclass
class PromptDefinition:
    """Definition of a prompt to sync to Langfuse."""
    name: str
    content: str
    description: str
    labels: List[str]
    config: Optional[Dict[str, Any]] = None


# =============================================================================
# PROMPT DEFINITIONS
# =============================================================================

def _normalize_prompt_content(content: str) -> str:
    """
    Normalize prompt spacing so synced sections remain readable and consistent.
    """
    import re

    lines = [line.rstrip() for line in content.splitlines()]
    normalized = "\n".join(lines)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized)
    return normalized.strip()


def get_prompt_definitions(label: str = "production") -> List[PromptDefinition]:
    """
    Get all prompt definitions to sync to Langfuse.
    
    Each prompt corresponds to a function in sales_agent_prompt.py.
    The combined prompt (sales_agent_full) references these using Langfuse
    prompt composability syntax: {{>prompt_name}}
    
    Returns:
        List of PromptDefinition objects
    """
    # Import the prompt functions directly to avoid triggering phone package __init__
    import importlib.util
    
    # Load the module directly by file path
    backend_root = os.path.dirname(os.path.dirname(__file__))
    candidate_paths = [
        os.path.join(backend_root, "voice_pipeline", "prompts", "sales_agent_prompt.py"),
        os.path.join(backend_root, "phone", "prompts", "sales_agent_prompt.py"),
    ]
    prompt_module_path = next((path for path in candidate_paths if os.path.exists(path)), None)
    if not prompt_module_path:
        raise FileNotFoundError(
            "Could not locate sales_agent_prompt.py in expected backend prompt module paths"
        )

    spec = importlib.util.spec_from_file_location(
        "sales_agent_prompt",
        prompt_module_path,
    )
    sales_agent_prompt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sales_agent_prompt)
    
    # Extract the functions we need
    PromptConfig = sales_agent_prompt.PromptConfig
    get_voice_conversation_rules = sales_agent_prompt.get_voice_conversation_rules
    get_base_instruction = sales_agent_prompt.get_base_instruction
    get_guardrails_and_boundaries = sales_agent_prompt.get_guardrails_and_boundaries
    get_structured_conversation_flow = sales_agent_prompt.get_structured_conversation_flow
    get_discovery_framework = sales_agent_prompt.get_discovery_framework
    get_transition_phrases = sales_agent_prompt.get_transition_phrases
    get_tool_disambiguation_rules = sales_agent_prompt.get_tool_disambiguation_rules
    get_tool_trigger_conditions = sales_agent_prompt.get_tool_trigger_conditions
    get_complete_few_shot_examples = sales_agent_prompt.get_complete_few_shot_examples
    get_tool_usage_instructions = sales_agent_prompt.get_tool_usage_instructions
    get_discovery_driven_demo_selection = sales_agent_prompt.get_discovery_driven_demo_selection
    get_brand_personality = sales_agent_prompt.get_brand_personality
    get_objection_handling_framework = sales_agent_prompt.get_objection_handling_framework
    get_booking_instructions = sales_agent_prompt.get_booking_instructions
    get_example_interactions = sales_agent_prompt.get_example_interactions
    get_integrations_deployment = sales_agent_prompt.get_integrations_deployment
    get_pricing_competitors = sales_agent_prompt.get_pricing_competitors
    get_faq_instructions = sales_agent_prompt.get_faq_instructions
    get_slide_usage_instructions = sales_agent_prompt.get_slide_usage_instructions
    get_slide_talk_tracks = sales_agent_prompt.get_slide_talk_tracks
    get_slide_vs_video_guidance = sales_agent_prompt.get_slide_vs_video_guidance
    get_voice_edge_cases = sales_agent_prompt.get_voice_edge_cases
    get_error_recovery = sales_agent_prompt.get_error_recovery
    from voice_pipeline.services.sales_agent.prompt_blocks import (
        build_hobbes_proprietary_prompt_block,
        build_tools_policy_prompt_block,
    )
    
    # Create a default config for template generation
    # We use template variables that will be compiled at runtime
    config = PromptConfig()
    
    # Define all prompts with their content
    # NOTE: Names match existing prompts in Langfuse (using get_* convention)
    # We use {{variable}} syntax for Langfuse template variables
    prompts = [
        PromptDefinition(
            name="get_hobbes_proprietary_section",
            content=_normalize_prompt_content(
                build_hobbes_proprietary_prompt_block(config=config, sales_agent=None)
            ),
            description="Locked Hobbes-owned runtime core used for generic prompt assembly",
            labels=[label, "voice-agent"],
        ),
        PromptDefinition(
            name="get_tools_action_policy_section",
            content=_normalize_prompt_content(
                build_tools_policy_prompt_block(config=config, sales_agent=None)
            ),
            description="Locked tools and action policy block used for block-based prompt assembly",
            labels=[label, "voice-agent"],
        ),
        # Section 1: Voice Fundamentals
        PromptDefinition(
            name="get_voice_conversation_rules",
            content=get_voice_conversation_rules(),
            description="Voice-first conversation rules - brevity, natural speech, no markdown",
            labels=[label, "voice-agent"],
        ),
        
        # Section 2: Identity & Role
        PromptDefinition(
            name="get_base_instruction",
            content=_templatize_prompt(get_base_instruction(config=config)),
            description="Agent identity and product description (company-specific from DB or Hobbes default)",
            labels=[label, "voice-agent"],
        ),
        
        # Section 3: Hard Boundaries
        PromptDefinition(
            name="get_guardrails_and_boundaries",
            content=_templatize_prompt(get_guardrails_and_boundaries(config=config)),
            description="Guardrails and boundaries (company-specific from DB or Hobbes default)",
            labels=[label, "voice-agent"],
        ),

        PromptDefinition(
            name="get_custom_instructions",
            content="## CUSTOM INSTRUCTIONS\n\n<!-- intentionally blank: prompt-managed custom instructions -->",
            description="Optional organization-specific freeform instructions",
            labels=[label, "voice-agent"],
        ),

        # Section 4: Conversation Flow
        PromptDefinition(
            name="get_structured_conversation_flow",
            content=_templatize_prompt(get_structured_conversation_flow(config=config)),
            description="Conversation flow framework (company-specific from DB or Hobbes default)",
            labels=[label, "voice-agent"],
        ),
        PromptDefinition(
            name="get_qualification_principles",
            content=_templatize_prompt(get_discovery_framework(config=config)),
            description="Discovery/qualification framework (company-specific from DB or Hobbes default)",
            labels=[label, "voice-agent"],
        ),
        PromptDefinition(
            name="get_transition_phrases",
            content=get_transition_phrases(),
            description="Natural transition phrases for state changes",
            labels=[label, "voice-agent"],
        ),
        
        # Section 5: Tool System
        PromptDefinition(
            name="get_tool_disambiguation_rules",
            content=get_tool_disambiguation_rules(include_schedule_meeting=True),
            description="Tool definitions and visibility rules",
            labels=[label, "voice-agent"],
        ),
        PromptDefinition(
            name="get_tool_trigger_conditions",
            content=get_tool_trigger_conditions(),
            description="When to use each tool",
            labels=[label, "voice-agent"],
        ),
        PromptDefinition(
            name="get_tool_usage_instructions",
            content=_templatize_prompt(get_tool_usage_instructions(include_schedule_meeting=True, config=config)),
            description="Detailed tool guidance",
            labels=[label, "voice-agent"],
        ),
        PromptDefinition(
            name="get_complete_few_shot_examples",
            content=_templatize_prompt(get_complete_few_shot_examples(config)),
            description="All few-shot examples for tool usage",
            labels=[label, "voice-agent"],
        ),
        PromptDefinition(
            name="get_discovery_driven_demo_selection",
            content=_templatize_prompt(get_discovery_driven_demo_selection(config)),
            description="Personalizing demos based on discovery",
            labels=[label, "voice-agent"],
        ),
        
        # Section 6: Personality & Style
        PromptDefinition(
            name="get_brand_personality",
            content=_templatize_prompt(get_brand_personality(config=config)),
            description="Voice, tone, rhythm, authenticity, language",
            labels=[label, "voice-agent"],
        ),
        
        # Section 7: Objection Handling
        PromptDefinition(
            name="get_objection_handling_framework",
            content=_templatize_prompt(get_objection_handling_framework(config=config)),
            description="Objection handling framework (company-specific from DB or Hobbes default)",
            labels=[label, "voice-agent"],
        ),
        
        # Section 8: Supporting Content
        PromptDefinition(
            name="get_booking_instructions",
            content=_templatize_prompt(get_booking_instructions(config=config)),
            description="Booking and qualification rules (company-specific from DB or Hobbes default, includes ICP)",
            labels=[label, "voice-agent"],
        ),
        PromptDefinition(
            name="get_example_interactions",
            content=_templatize_prompt(get_example_interactions(config=config)),
            description="Example interactions (company-specific from DB or Hobbes default)",
            labels=[label, "voice-agent"],
        ),
        PromptDefinition(
            name="get_integrations_deployment",
            content=_templatize_prompt(get_integrations_deployment(config=config)),
            description="Integrations and deployment info (company-specific from DB or Hobbes default)",
            labels=[label, "voice-agent"],
        ),
        PromptDefinition(
            name="get_pricing_competitors",
            content=_templatize_prompt(get_pricing_competitors(config=config)),
            description="Pricing and competitor handling (company-specific from DB or Hobbes default)",
            labels=[label, "voice-agent"],
        ),
        
        # Section 9: FAQ
        PromptDefinition(
            name="get_faq_instructions",
            content=_templatize_prompt(get_faq_instructions(config=config)),
            description="FAQ responses (company-specific from DB or Hobbes default)",
            labels=[label, "voice-agent"],
        ),
        
        # Section 10: Voice Edge Cases
        PromptDefinition(
            name="get_voice_edge_cases",
            content=get_voice_edge_cases(),
            description="Handling silence, interruptions, audio issues, crosstalk",
            labels=[label, "voice-agent"],
        ),
        
        # Section 11: Error Recovery
        PromptDefinition(
            name="get_error_recovery",
            content=get_error_recovery(),
            description="Tool failures, misunderstood input, wrong path recovery",
            labels=[label, "voice-agent"],
        ),
        
        # Slide-related prompts
        PromptDefinition(
            name="get_slide_usage_instructions",
            content=get_slide_usage_instructions(),
            description="How to use presentation slides",
            labels=[label, "voice-agent"],
        ),
        PromptDefinition(
            name="get_slide_talk_tracks",
            content=_templatize_prompt(get_slide_talk_tracks(config=config)),
            description="Slide talk tracks (company-specific from DB or Hobbes default)",
            labels=[label, "voice-agent"],
        ),
        PromptDefinition(
            name="get_slide_vs_video_guidance",
            content=get_slide_vs_video_guidance(),
            description="Demo-first visual strategy",
            labels=[label, "voice-agent"],
        ),
    ]
    
    # Add the combined prompt that references all section prompts
    policy_order = get_langfuse_section_names()
    prompt_by_name = {p.name: p for p in prompts}

    ordered_prompts: List[PromptDefinition] = []
    for section_name in policy_order:
        prompt = prompt_by_name.pop(section_name, None)
        if prompt:
            ordered_prompts.append(prompt)
        else:
            logger.warning(f"Policy section '{section_name}' has no sync definition")

    if prompt_by_name:
        logger.warning(
            "Found prompts not in global section policy: %s",
            ", ".join(sorted(prompt_by_name.keys()))
        )
        ordered_prompts.extend(prompt_by_name.values())

    prompts = ordered_prompts
    prompts.append(_build_combined_prompt(label=label))

    for prompt in prompts:
        prompt.content = _normalize_prompt_content(prompt.content)
    
    return prompts


def _templatize_prompt(content: str) -> str:
    """
    Convert hardcoded values to Langfuse template variables.
    
    Replaces:
    - "Hobbes" -> "{{agent_name}}"
    - "team@hihobbes.com" -> "{{contact_email}}"
    
    This allows the prompt to be compiled with org-specific values at runtime.
    """
    # Replace Hobbes-specific values with template variables
    replacements = [
        # Order matters - replace more specific strings first
        ("team@hihobbes.com", "{{contact_email}}"),
        # Be careful with company name - only replace when it's clearly the company
        # We use a simple heuristic: replace "Hobbes" when it's surrounded by spaces or punctuation
    ]
    
    result = content
    for old, new in replacements:
        result = result.replace(old, new)
    
    # More careful replacement for Hobbes as company/agent name
    # Replace patterns like "the Hobbes platform" but not generic uses
    import re
    
    # Replace "Hobbes" when used as the agent name (I'm Hobbes, Hi I'm Hobbes, etc.)
    result = re.sub(r"\bI'm Hobbes\b", "I'm {{agent_name}}", result)
    result = re.sub(r"\bI am Hobbes\b", "I am {{agent_name}}", result)
    result = re.sub(
        r"\bYou are Hobbes,\s+the AI agent for\b",
        "You are {{agent_name}}, the AI agent for",
        result,
    )
    
    # Replace "the Hobbes platform/website/team" patterns
    result = re.sub(r"\bthe Hobbes (platform|website|team)\b", r"the {{company_name}} \1", result)
    
    # Replace "Hobbes's" patterns
    result = re.sub(r"\bHobbes's\b", "{{company_name}}'s", result)
    
    # Replace standalone Hobbes when it's clearly the company name
    # (between spaces, after "for ", "about ", "with ", "at ")
    result = re.sub(r"(for |about |with |at |to )Hobbes\b", r"\1{{company_name}}", result)
    
    # Replace "check out Hobbes" pattern
    result = re.sub(r"check out Hobbes\b", "check out {{company_name}}", result)

    # Replace any remaining standalone company-name references.
    result = re.sub(r"\bHobbes\b", "{{company_name}}", result)

    return result


def _build_combined_prompt(label: str = "production") -> PromptDefinition:
    """
    Build the combined sales_agent_full prompt that references section prompts.
    
    Uses Langfuse prompt composability to reference other prompts.
    Langfuse syntax: @@@langfusePrompt:name=PromptName|label=production@@@
    
    Note: Prompt names use get_* convention to match existing Langfuse prompts.
    """
    combined_content = """# SALES AGENT SYSTEM PROMPT

This prompt configures the {{agent_name}} voice agent for {{company_name}}.

## SECTION PROMPTS

@@@langfusePrompt:name=get_voice_conversation_rules|label=production@@@

@@@langfusePrompt:name=get_base_instruction|label=production@@@

@@@langfusePrompt:name=get_guardrails_and_boundaries|label=production@@@

@@@langfusePrompt:name=get_custom_instructions|label=production@@@

@@@langfusePrompt:name=get_structured_conversation_flow|label=production@@@

@@@langfusePrompt:name=get_qualification_principles|label=production@@@

@@@langfusePrompt:name=get_transition_phrases|label=production@@@

@@@langfusePrompt:name=get_tool_disambiguation_rules|label=production@@@

@@@langfusePrompt:name=get_tool_trigger_conditions|label=production@@@

@@@langfusePrompt:name=get_tool_usage_instructions|label=production@@@

@@@langfusePrompt:name=get_complete_few_shot_examples|label=production@@@

@@@langfusePrompt:name=get_discovery_driven_demo_selection|label=production@@@

@@@langfusePrompt:name=get_brand_personality|label=production@@@

@@@langfusePrompt:name=get_objection_handling_framework|label=production@@@

@@@langfusePrompt:name=get_booking_instructions|label=production@@@

@@@langfusePrompt:name=get_example_interactions|label=production@@@

@@@langfusePrompt:name=get_integrations_deployment|label=production@@@

@@@langfusePrompt:name=get_pricing_competitors|label=production@@@

@@@langfusePrompt:name=get_faq_instructions|label=production@@@

@@@langfusePrompt:name=get_voice_edge_cases|label=production@@@

@@@langfusePrompt:name=get_error_recovery|label=production@@@

@@@langfusePrompt:name=get_slide_usage_instructions|label=production@@@

@@@langfusePrompt:name=get_slide_talk_tracks|label=production@@@

@@@langfusePrompt:name=get_slide_vs_video_guidance|label=production@@@

"""
    
    if label != "production":
        combined_content = combined_content.replace("|label=production", f"|label={label}")

    return PromptDefinition(
        name="sales_agent_full",
        content=combined_content,
        description="Combined sales agent prompt - references all section prompts via composability",
        labels=[label, "voice-agent"],
        config={
            "model": "gemini-2.5-flash",
            "temperature": 0.7,
        },
    )


# =============================================================================
# LANGFUSE CLIENT
# =============================================================================

def get_langfuse_client():
    """Get the Langfuse client."""
    from langfuse import Langfuse
    
    secret_key = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
    public_key = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
    base_url = os.getenv("LANGFUSE_BASE_URL", "https://cloud.langfuse.com").strip()
    
    if not secret_key or not public_key:
        raise ValueError(
            "Missing Langfuse credentials. Set LANGFUSE_SECRET_KEY and LANGFUSE_PUBLIC_KEY."
        )
    
    return Langfuse(
        secret_key=secret_key,
        public_key=public_key,
        host=base_url,
    )


# =============================================================================
# SYNC OPERATIONS
# =============================================================================

def list_existing_prompts(client) -> Dict[str, Any]:
    """
    List all existing prompts in Langfuse using the API.
    
    Returns:
        Dict mapping prompt names to their metadata
    """
    logger.info("Fetching ALL existing prompts from Langfuse...")
    
    existing = {}
    
    try:
        # Use the API to list all prompts (with pagination)
        result = client.api.prompts.list(limit=100)
        
        for prompt in result.data:
            name = prompt.name
            existing[name] = {
                "name": name,
                "type": getattr(prompt, "type", "text"),
                "labels": getattr(prompt, "labels", []),
                "exists": True,
            }
        
        # Log all found prompts
        logger.info(f"\nFound {len(existing)} prompts in Langfuse:")
        for name, info in sorted(existing.items()):
            labels = ", ".join(info.get("labels", []))
            logger.info(f"  ✓ {name} (labels: {labels})")
        
    except Exception as e:
        logger.error(f"Failed to list prompts: {e}")
        # Fallback to checking specific prompts if API fails
        logger.info("Falling back to checking individual prompts...")
        definitions = get_prompt_definitions()
        for defn in definitions:
            try:
                prompt = client.get_prompt(defn.name, cache_ttl_seconds=0)
                if prompt:
                    existing[defn.name] = {
                        "name": defn.name,
                        "labels": getattr(prompt, "labels", []),
                        "exists": True,
                    }
            except Exception:
                pass
    
    return existing


def sync_prompts(client, label: str = "production", dry_run: bool = False) -> Tuple[int, int, int]:
    """
    Sync all prompt definitions to Langfuse.
    
    Args:
        client: Langfuse client
        dry_run: If True, don't actually create/update prompts
        
    Returns:
        Tuple of (created, updated, skipped) counts
    """
    definitions = get_prompt_definitions(label=label)
    existing = list_existing_prompts(client)
    
    created = 0
    updated = 0
    skipped = 0
    
    logger.info(f"\n{'DRY RUN - ' if dry_run else ''}Syncing {len(definitions)} prompts to Langfuse...")
    
    for defn in definitions:
        # Skip sales_agent - explicitly told not to touch it
        if defn.name == "sales_agent":
            logger.info(f"  ⊘ Skipping: {defn.name} (protected)")
            skipped += 1
            continue
        
        if defn.name in existing:
            # Prompt exists - create new version
            action = "UPDATE"
        else:
            # New prompt
            action = "CREATE"
        
        if dry_run:
            logger.info(f"  [{action}] {defn.name}: {defn.description[:50]}...")
            if action == "CREATE":
                created += 1
            else:
                updated += 1
            continue
        
        try:
            # Use create_prompt which creates a new version if prompt exists
            client.create_prompt(
                name=defn.name,
                type="text",
                prompt=defn.content,
                labels=defn.labels,
                config=defn.config,
            )
            
            if action == "CREATE":
                logger.info(f"  ✓ Created: {defn.name}")
                created += 1
            else:
                logger.info(f"  ✓ Updated: {defn.name}")
                updated += 1
                
        except Exception as e:
            logger.error(f"  ✗ Failed {defn.name}: {e}")
            skipped += 1
    
    return created, updated, skipped


def verify_prompts(client, label: str = "production") -> bool:
    """
    Verify all prompts exist and can be fetched/compiled.
    
    Returns:
        True if all prompts verified successfully
    """
    definitions = get_prompt_definitions(label=label)
    
    logger.info(f"Verifying {len(definitions)} prompts...")
    
    all_ok = True
    
    for defn in definitions:
        try:
            prompt = client.get_prompt(defn.name, label=label, cache_ttl_seconds=0)
            
            if not prompt:
                logger.error(f"  ✗ {defn.name}: Not found")
                all_ok = False
                continue
            
            # Try to compile with sample variables
            try:
                compiled = prompt.compile(
                    agent_name="TestAgent",
                    company_name="TestCompany",
                    contact_email="test@example.com",
                )
                logger.info(f"  ✓ {defn.name}: OK (compiled length: {len(compiled)})")
            except Exception as e:
                # Some prompts may not have variables, that's OK
                logger.info(f"  ✓ {defn.name}: OK (no variables)")
                
        except Exception as e:
            logger.error(f"  ✗ {defn.name}: {e}")
            all_ok = False
    
    return all_ok


# =============================================================================
# MAIN
# =============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Sync sales agent prompts to Langfuse",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    
    parser.add_argument(
        "--list", "-l",
        action="store_true",
        help="List existing prompts in Langfuse",
    )
    parser.add_argument(
        "--sync", "-s",
        action="store_true",
        help="Sync all prompts to Langfuse (create new or update existing)",
    )
    parser.add_argument(
        "--verify", "-v",
        action="store_true",
        help="Verify prompts exist and can be fetched",
    )
    parser.add_argument(
        "--dry-run", "-n",
        action="store_true",
        help="Show what would be done without making changes",
    )
    parser.add_argument(
        "--label",
        default="production",
        help="Prompt label to sync/verify (default: production)",
    )
    
    args = parser.parse_args()
    
    if not any([args.list, args.sync, args.verify]):
        parser.print_help()
        sys.exit(1)
    
    try:
        client = get_langfuse_client()
        logger.info(f"Connected to Langfuse at {os.getenv('LANGFUSE_BASE_URL', 'cloud.langfuse.com')}")
    except Exception as e:
        logger.error(f"Failed to connect to Langfuse: {e}")
        sys.exit(1)
    
    try:
        if args.list:
            existing = list_existing_prompts(client)
            print(f"\nFound {len(existing)} existing prompts")
            
        if args.sync:
            created, updated, skipped = sync_prompts(
                client,
                label=args.label,
                dry_run=args.dry_run,
            )
            print(f"\n{'DRY RUN - ' if args.dry_run else ''}Sync complete:")
            print(f"  Created: {created}")
            print(f"  Updated: {updated}")
            print(f"  Skipped: {skipped}")
            
        if args.verify:
            success = verify_prompts(client, label=args.label)
            if success:
                print("\n✓ All prompts verified successfully")
            else:
                print("\n✗ Some prompts failed verification")
                sys.exit(1)
                
    finally:
        client.flush()


if __name__ == "__main__":
    main()
