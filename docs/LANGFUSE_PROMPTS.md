# Langfuse Prompt Management Architecture

This document explains how voice agent prompts are managed via Langfuse, including the architecture, update workflow, and important technical details.

For policy classification of prompt sections (`LOCKED` / `HYBRID` / `COMPANY`), see `docs/PROMPT_SECTION_POLICY.md`.

## Overview

The Hobbes voice agent system prompts are stored and versioned in Langfuse, a prompt management and LLM observability platform. This allows:

- **Version control**: Track prompt changes over time
- **A/B testing**: Test different prompt versions
- **Centralized management**: Update prompts without code deploys
- **Team collaboration**: Non-engineers can update prompts via UI
- **Prompt linking**: Associate traces with the exact prompt version used

## Architecture

### Storage Structure

Prompts are organized in Langfuse as individual, reusable sections:

```
Langfuse Prompts (24 total)
├── get_voice_conversation_rules      - Voice interaction fundamentals
├── get_base_instruction               - Core agent identity and behavior
├── get_guardrails_and_boundaries      - What NOT to do
├── get_structured_conversation_flow   - Discovery → Demo → Book structure
├── get_qualification_principles       - Lead qualification logic
├── get_transition_phrases             - Smooth conversational transitions
├── get_tool_disambiguation_rules      - When to use which tool
├── get_tool_trigger_conditions        - Tool invocation rules
├── get_tool_usage_instructions        - How to use each tool
├── get_complete_few_shot_examples     - Example conversations
├── get_discovery_driven_demo_selection - When to show demos
├── get_brand_personality              - Tone and character
├── get_objection_handling_framework   - Responding to resistance
├── get_booking_instructions           - Meeting scheduling guidelines
├── get_example_interactions           - Sample dialogues
├── get_integrations_deployment        - Technical integration details
├── get_pricing_competitors            - Pricing discussion guidance
├── get_faq_instructions               - Common questions and answers
├── get_voice_edge_cases               - Handling silence, interruptions
├── get_error_recovery                 - Tool failures, wrong path recovery
├── get_slide_usage_instructions       - Presentation slide guidelines
├── get_slide_talk_tracks              - Slide content reference
└── get_slide_vs_video_guidance        - Demo-first visual strategy
```

Each prompt has:
- **Name**: Unique identifier (e.g., `get_voice_conversation_rules`)
- **Labels**: Tags for filtering (`production`, `voice-agent`, `staging`)
- **Version**: Auto-incremented on each update
- **Content**: The actual prompt text with template variables

### Composability: UI vs Python SDK

**IMPORTANT**: Langfuse has two different behaviors for prompt composition:

#### Langfuse UI Playground (Automatic Composition)

The UI Playground supports composability syntax:
```
@@@langfusePrompt:name=get_voice_conversation_rules|label=production@@@
```

When you test prompts in the UI, these references are **automatically resolved** to the actual prompt content.

#### Python SDK (Manual Composition)

**The Python SDK's `compile()` method does NOT resolve `@@@langfusePrompt:...@@@` references.**

According to [Langfuse FAQ](https://langfuse.com/faq/all/conditional-prompt-embedding):
> "Langfuse prompt references don't support conditional logic directly. However, you can achieve dynamic prompt selection by handling the logic in your application code."

This means we **must manually fetch and concatenate** prompts in our Python code.

### How It Works in Our Codebase

#### 1. Fetching Individual Prompts

```python
# backend/services/langfuse_service.py

def get_prompt(name: str, label: str = "production"):
    """Fetch a single prompt from Langfuse."""
    langfuse = _get_langfuse()
    if not langfuse:
        return None
    
    try:
        prompt = langfuse.get_prompt(name=name, label=label, cache_ttl_seconds=60)
        return prompt
    except Exception as e:
        logger.error(f"Failed to get prompt '{name}': {e}")
        return None
```

#### 2. Manual Composition

```python
# backend/phone/services/sales_agent_service.py

def build_prompt_from_langfuse_or_local(config) -> tuple[str, Optional[Any]]:
    """
    Build sales agent prompt from Langfuse with fallback to local.
    
    Returns:
        (prompt_text, langfuse_prompt_object)
    """
    try:
        # Try Langfuse first
        if is_langfuse_available():
            # Fetch each section individually
            sections = []
            section_names = [
                "get_voice_conversation_rules",
                "get_base_instruction",
                "get_guardrails_and_boundaries",
                # ... all 24 sections
            ]
            
            for name in section_names:
                prompt = get_individual_prompt(name)
                if prompt:
                    # Compile each section with template variables
                    compiled = prompt.compile(
                        agent_name=config.agent_name,
                        company_name=config.company_name,
                        contact_email=config.contact_email
                    )
                    sections.append(compiled)
            
            # Concatenate all sections
            full_prompt = "\n\n".join(sections)
            return full_prompt, None
        
    except Exception as e:
        logger.warning(f"Failed to build from Langfuse: {e}, falling back to local")
    
    # Fallback to local prompt building
    local_prompt = build_prompt_from_sections(config)
    return local_prompt, None
```

#### 3. Template Variables

Each prompt can contain template variables that are replaced at runtime.

**Identity Variables (3):**
- `{{agent_name}}` - The voice agent's name (e.g., "Hobbes")
- `{{company_name}}` - The company name (e.g., "Hobbes")
- `{{contact_email}}` - Support email (e.g., "team@hihobbes.com")

**Pre-rendered Content Block Variables (11):**
- `{{base_instruction_block}}` - Product description and agent role
- `{{guardrails_block}}` - Boundaries and truth requirements
- `{{conversation_flow_block}}` - Golden Path conversation structure
- `{{qualification_block}}` - Discovery/qualification framework
- `{{objection_block}}` - Objection handling framework
- `{{booking_block}}` - ICP criteria and booking instructions
- `{{example_interactions_block}}` - Example conversation interactions
- `{{integrations_block}}` - Integrations, deployment info, and partners
- `{{pricing_competitors_block}}` - Pricing, competitors, services, clients, privacy/compliance
- `{{faq_block}}` - FAQ responses
- `{{slide_talk_tracks_block}}` - Slide presentation talk tracks

**How New DB Columns Flow Into Block Variables:**

The new company-specific columns (`services_offered`, `partners`, `clients`, `privacy_compliance`) are incorporated through render functions that return empty strings when their data is missing:

| DB Column | Render Function | Included In |
|-----------|-----------------|-------------|
| `services_offered` | `render_services_block()` | `{{pricing_competitors_block}}` |
| `partners` | `render_partners_block()` | `{{integrations_block}}` |
| `clients` | `render_clients_block()` | `{{pricing_competitors_block}}` |
| `privacy_compliance` | `render_privacy_compliance_block()` | `{{pricing_competitors_block}}` |

**Default Handling:** When a field is NULL in the database, the corresponding render function returns an empty string, so that section is simply not included in the prompt. This follows the principle of "no data, no section."

These are replaced when calling `prompt.compile()`:

```python
compiled = prompt.compile(
    agent_name="Hobbes",
    company_name="Hobbes",
    contact_email="team@hihobbes.com",
    base_instruction_block=get_base_instruction(config),
    guardrails_block=get_guardrails_and_boundaries(config),
    pricing_competitors_block=get_pricing_competitors(config),
    # ... other blocks
)
```

### Fallback Mechanism

The system has a fallback hierarchy:

1. **Langfuse (Production)**: Try to fetch prompts from Langfuse
2. **Local Prompts (Fallback)**: If Langfuse unavailable, use `backend/phone/prompts/sales_agent_prompt.py`

This ensures the voice agent continues working even if:
- Langfuse is down
- API keys are misconfigured
- Network issues prevent API calls

The local prompt file is **deprecated** but maintained for backward compatibility.

## Update Workflow

### Updating Prompts

When you need to update voice agent prompts:

#### Option 1: Update via Langfuse UI (Recommended)

1. Log into Langfuse at https://cloud.langfuse.com
2. Navigate to **Prompt Management**
3. Find the prompt you want to update (e.g., `get_voice_conversation_rules`)
4. Click **Edit** → Make changes → **Save**
5. Langfuse automatically:
   - Creates a new version
   - Updates the `production` label to point to the new version
   - Preserves all previous versions

6. **Testing**: The change takes effect immediately (subject to 1-minute cache TTL)
   - Make a test call to verify the new prompt works
   - Check Langfuse traces to see the new prompt in action

#### Option 2: Update via Sync Script (For Bulk Updates)

If you're updating the local prompt file and want to sync to Langfuse:

1. **Edit Local Prompts**:
   ```bash
   backend/phone/prompts/sales_agent_prompt.py
   ```

2. **Run Sync Script** (from `backend/` directory):
   
   **Windows PowerShell:**
   ```powershell
   # Option 1: Using helper script (recommended)
   .\run-with-venv.ps1 -m scripts.sync_prompts_to_langfuse --sync
   
   # Option 2: Using venv Python directly
   & "..\.venv\Scripts\python.exe" -m scripts.sync_prompts_to_langfuse --sync
   
   # Option 3: With activated venv
   ..\. venv\Scripts\Activate.ps1
   python -m scripts.sync_prompts_to_langfuse --sync
   ```
   
   **Linux/Mac:**
   ```bash
   # Activate venv first
   source ../.venv/bin/activate
   python -m scripts.sync_prompts_to_langfuse --sync
   ```

3. **Dry Run** (Preview Changes):
   ```powershell
   .\run-with-venv.ps1 -m scripts.sync_prompts_to_langfuse --sync --dry-run
   ```

4. **Verify**:
   ```powershell
   .\run-with-venv.ps1 -m scripts.sync_prompts_to_langfuse --verify
   ```

The sync script will:
- Automatically load `.env` from project root
- Create new prompts if they don't exist
- Update existing prompts if content has changed (creates new version)
- Skip unchanged prompts
- Apply `production` and `voice-agent` labels

**Important Notes:**
- The sync script requires `python-dotenv` to be installed: `pip install python-dotenv`
- It automatically loads environment variables from `../.env` (project root)
- Must be run from the `backend/` directory for proper imports
- Use the helper script `run-with-venv.ps1` to ensure correct Python interpreter

### Script Commands

```bash
# List all prompts in Langfuse
python -m scripts.sync_prompts_to_langfuse --list

# Preview what would be synced (no changes made)
python -m scripts.sync_prompts_to_langfuse --sync --dry-run

# Sync prompts to Langfuse
python -m scripts.sync_prompts_to_langfuse --sync

# Verify prompt fetching and compilation
python -m scripts.sync_prompts_to_langfuse --verify
```

## Prompt Versioning

### Version Control

Every time you update a prompt in Langfuse:
1. A **new version** is created (version number increments)
2. The **previous versions** are preserved (immutable history)
3. Labels (`production`, `staging`) can point to specific versions

### Labels

Labels act as "pointers" to specific versions:

- `production` - The currently active version used by production voice agents
- `staging` - Version being tested before promotion
- `voice-agent` - Category tag for organization

### Retrieving Specific Versions

```python
# Get production version (default)
prompt = langfuse.get_prompt("get_voice_conversation_rules", label="production")

# Get a specific version
prompt = langfuse.get_prompt("get_voice_conversation_rules", version=5)

# Get staging version
prompt = langfuse.get_prompt("get_voice_conversation_rules", label="staging")
```

## Caching

Prompts are cached for **1 minute** (60 seconds) to reduce API calls:

```python
prompt = langfuse.get_prompt(name=name, label=label, cache_ttl_seconds=60)
```

This means:
- Prompt updates take up to 1 minute to propagate
- Reduces latency on every voice agent call
- Reduces Langfuse API usage

To force immediate refresh during testing, restart the FastAPI server.

## Environment Variables

Required for Langfuse integration:

```bash
# .env or environment
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_BASE_URL=https://cloud.langfuse.com  # Optional, defaults to cloud
LANGFUSE_ENABLED=true                           # Optional, defaults to true
```

If these are not set, the system falls back to local prompts automatically.

## Docker Deployment

### Ensuring Docker Uses Langfuse

Your Docker deployment is configured to use Langfuse prompts via environment variables.

**Configuration Check:**

1. **Environment File**: Docker Compose loads from `../.env` (parent directory):
   ```yaml
   # docker-compose.yml
   services:
     fastapi:
       env_file:
         - ../.env
   ```

2. **Required Variables in `.env`**:
   ```bash
   LANGFUSE_PUBLIC_KEY=pk-lf-...
   LANGFUSE_SECRET_KEY=sk-lf-...
   LANGFUSE_BASE_URL=https://us.cloud.langfuse.com
   LANGFUSE_ENABLED=true
   ```

3. **Verify Configuration**:
   ```bash
   # Run test script inside container
   docker compose exec fastapi python scripts/test_docker_langfuse.py
   ```

**What Happens at Runtime:**

1. FastAPI starts, Langfuse client initializes
2. Voice agent call initiated
3. `build_prompt_from_langfuse_or_local()` called
4. Tries to fetch 24 section prompts from Langfuse
5. If successful → Uses Langfuse prompts ✅
6. If fails → Falls back to local prompts ❌

**Deployment Checklist:**

- [ ] `.env` file exists in project root
- [ ] LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are set
- [ ] LANGFUSE_ENABLED=true (not false)
- [ ] All 24 prompts synced to Langfuse (run sync script)
- [ ] Docker container rebuilt after .env changes
- [ ] Test script passes all checks

### Rebuilding After Configuration Changes

If you update `.env` with Langfuse credentials:

```bash
# Stop containers
docker compose down

# Rebuild and start (picks up new .env)
docker compose up --build -d

# Verify Langfuse is working
docker compose exec fastapi python scripts/test_docker_langfuse.py
```

Note: `.env` is loaded at container startup, not at image build time.

## Tracing

When a voice agent uses a Langfuse prompt, the trace includes:
- The exact prompt version used
- All template variables and their values
- Link from trace → prompt version in Langfuse UI

This enables:
- Debugging which prompt version caused an issue
- A/B testing different prompt versions
- Understanding prompt performance over time

## Best Practices

### 1. Always Test After Updates

After updating a prompt:
- Make a test voice call
- Check Langfuse traces to verify:
  - Correct prompt version is used
  - Template variables are substituted correctly
  - Agent behavior is as expected

### 2. Use Staging Labels for Testing

Before promoting to production:
1. Create/update prompt with `staging` label
2. Configure test agent to use `staging` label
3. Run thorough tests
4. Update label to `production` when ready

### 3. Incremental Changes

Make small, focused changes rather than large rewrites:
- Easier to debug if something breaks
- Version history is more meaningful
- Rollback is simpler

### 4. Document Major Changes

In Langfuse, use the description field to note:
- What changed
- Why it changed
- Expected behavior difference

### 5. Monitor Traces

After prompt updates, monitor Langfuse traces for:
- Unexpected agent behavior
- Tool usage changes
- Conversation flow differences
- Error rate changes

## Troubleshooting

### Verifying Docker Deployment

To verify your Docker deployment is using Langfuse prompts:

**Option 1: Run Test Script**
```bash
docker compose exec fastapi python scripts/test_docker_langfuse.py
```

This script checks:
- Environment variables are set
- Langfuse connection works
- Prompts can be fetched
- Full prompt compilation succeeds

**Option 2: Check Logs**
```bash
docker compose logs fastapi | grep -i langfuse
```

Look for:
- ✅ `"Using Langfuse prompt"` - Langfuse is working
- ❌ `"Using local prompt building"` - Falling back to local

**Option 3: Manual Test**
```bash
docker compose exec fastapi python -c "
from services.langfuse_service import is_langfuse_available, get_sales_agent_full_prompt
print('Langfuse available:', is_langfuse_available())
compiled, _ = get_sales_agent_full_prompt()
print('Prompt compiled:', compiled is not None)
print('Prompt length:', len(compiled) if compiled else 0)
"
```

Expected output:
```
Langfuse available: True
Prompt compiled: True
Prompt length: 25000+  (varies based on sections)
```

### Prompt Not Updating

**Issue**: Voice agent still using old prompt after update

**Causes**:
1. **Cache TTL**: Prompts are cached for 1 minute
   - **Solution**: Wait 1 minute or restart FastAPI server

2. **Wrong Label**: You updated the prompt but didn't update the `production` label
   - **Solution**: Ensure `production` label points to the new version

3. **Fallback to Local**: Langfuse fetch failed, using local prompts
   - **Solution**: Check logs for Langfuse errors, verify environment variables

### Langfuse Connection Failed

**Issue**: `Failed to connect to Langfuse` or `Missing Langfuse credentials` errors

**Solutions**:
1. **Verify environment variables are set:**
   ```powershell
   # Windows
   Get-Content ..\.env | Select-String "LANGFUSE"
   
   # Linux/Mac
   grep LANGFUSE ../.env
   ```

2. **Check .env file location:**
   - Should be at project root: `E:\Projects\Hihobbes\hobbesBackend\.env`
   - NOT in `backend/` subdirectory
   
3. **Ensure python-dotenv is installed:**
   ```powershell
   pip install python-dotenv
   ```

4. **Use helper script or venv Python:**
   ```powershell
   # ✅ Correct - uses venv and loads .env
   .\run-with-venv.ps1 -m scripts.sync_prompts_to_langfuse --sync
   
   # ❌ Wrong - may use system Python without .env
   python -m scripts.sync_prompts_to_langfuse --sync
   ```

5. **Verify API keys are valid:**
   - Log into Langfuse UI → Settings → API Keys
   - Regenerate keys if needed
   - Update `.env` with new keys

6. **Check network connectivity:**
   ```powershell
   curl -I https://us.cloud.langfuse.com
   ```

7. **Verify LANGFUSE_ENABLED is not false:**
   ```bash
   # Should be true or not set
   LANGFUSE_ENABLED=true
   ```

### Prompts Out of Sync

**Issue**: Local prompts and Langfuse prompts differ

**Solutions**:
1. Decide which is the source of truth
2. If Local → Langfuse:
   ```bash
   python -m scripts.sync_prompts_to_langfuse --sync
   ```
3. If Langfuse → Local:
   - Manually update local file to match Langfuse
   - Or consider Langfuse as primary and deprecate local

### Template Variables Not Substituted

**Issue**: Seeing `{{agent_name}}` in compiled prompt

**Cause**: Variable name mismatch in `compile()` call

**Solution**:
```python
# ❌ Wrong variable name
prompt.compile(name="Hobbes")

# ✅ Correct variable name (matches prompt template)
prompt.compile(agent_name="Hobbes")
```

## Migration History

### Before: Hardcoded Local Prompts

Previously, all prompts were hardcoded in:
```
backend/phone/prompts/sales_agent_prompt.py
```

**Issues**:
- Prompt updates required code deploys
- No version history
- No A/B testing capability
- Engineers required for all prompt changes

### After: Langfuse Prompt Management

Now prompts are:
- Stored in Langfuse with version control
- Updated via UI without code deploys
- Traced and linked to LLM calls
- Cached for performance
- Fallback to local if Langfuse unavailable

**Local prompts are now deprecated but kept for backward compatibility.**

## Related Files

```
backend/
├── services/
│   └── langfuse_service.py          # Langfuse client, prompt fetching
├── phone/
│   ├── services/
│   │   └── sales_agent_service.py   # Prompt composition logic
│   ├── audio/
│   │   └── pipecat_voice_agent.py   # Voice agent using prompts
│   └── prompts/
│       └── sales_agent_prompt.py    # DEPRECATED: Local prompts (fallback)
├── scripts/
│   └── sync_prompts_to_langfuse.py  # Sync tool for bulk updates
└── docs/
    └── LANGFUSE_PROMPTS.md          # This file
```

## FAQ

### Q: Should I update prompts in Langfuse UI or in the local file?

**A**: Update in **Langfuse UI** for quick changes. The local file is deprecated and only used as a fallback.

### Q: How do I roll back to a previous prompt version?

**A**: In Langfuse UI:
1. Go to the prompt
2. Click "Versions" tab
3. Select the previous version
4. Click "Set as production"

### Q: Can I test a new prompt without affecting production?

**A**: Yes! Use labels:
1. Create/update prompt with `staging` label
2. Configure test environment to use `staging`
3. Test thoroughly
4. Update `production` label to the staging version when ready

### Q: What happens if Langfuse goes down?

**A**: The system automatically falls back to local prompts in `sales_agent_prompt.py`. Voice agents continue working.

### Q: How often are prompts refreshed from Langfuse?

**A**: Prompts are cached for 1 minute. After that, the next call fetches the latest version.

### Q: Do I need to restart the server after updating a prompt?

**A**: No, but the change may take up to 1 minute to propagate due to caching. Restarting forces immediate refresh.

### Q: Why are there 24 separate prompts instead of one big prompt?

**A**: Modular design allows:
- Reusing sections across different agents
- Updating specific sections without touching others
- Testing individual sections independently
- Easier collaboration (different people own different sections)

### Q: Does composability syntax `@@@langfusePrompt:...@@@` work in Python?

**A**: **NO**. This syntax only works in the Langfuse UI Playground. The Python SDK requires manual prompt fetching and concatenation, which is what our codebase does.

---

**Last Updated**: 2025-02-04  
**Maintainer**: Backend Team  
**Related**: [Langfuse Documentation](https://langfuse.com/docs)
