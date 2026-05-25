# Vision-Based Action Verification

**Date**: 2025-10-12
**Architecture Change**: Replaced DOM-based action detection with pure vision verification

## Overview

The onboarding system now uses **Claude Vision to verify action completion** instead of DOM-based matching. This provides much more reliable verification for complex UI interactions like dropdowns, modals, and dynamic content.

## Architecture

### Before (DOM-Based)

```
1. User clicks dropdown
2. Frontend sends: action + screenshot
3. Backend action_detector checks DOM selectors/text
4. If DOM matches → mark complete
5. Call LLM for guidance
```

**Problems:**
- DOM matching fragile (selector changes break it)
- Can't verify visual results (dropdown actually opened?)
- Complex logic for different UI patterns
- False positives/negatives

### After (Vision-Based)

```
1. User clicks dropdown
2. Frontend sends: action + screenshot
3. Backend calls LLM with screenshot
4. LLM analyzes: "Did dropdown open?" → action_completed: true/false
5. If true → mark complete, guide to next step
6. If false → guide user to correct element
```

**Benefits:**
- ✅ Single source of truth (vision)
- ✅ No extra API calls (already calling for guidance)
- ✅ Handles all UI patterns naturally
- ✅ Sees exactly what user sees
- ✅ Simpler backend code

## Implementation Details

### Schema Changes

**Added to `AssistantDecision` (schemas.py)**:
```python
action_completed: Optional[bool] = Field(
    None,
    description="Whether the user's action completed the current step (vision-based verification)."
)
```

### Prompt Changes

**Updated JSON response template (prompting.py)**:
```python
{
  "assistant_message": "string",
  "pointer": {...},
  "action_completed": boolean | null  # NEW
}
```

**Added verification instructions**:
```
VISION-BASED ACTION VERIFICATION:
When you receive a user action, you MUST verify if it completed the current step:
- Set action_completed: true ONLY if you can visually confirm the action succeeded
- Set action_completed: false if the action did NOT complete the step
- Set action_completed: null if no action was provided

Examples of visual confirmation:
- Step "Open dropdown": Verify dropdown menu IS NOW OPEN in screenshot
- Step "Select Gmail": Verify Gmail IS NOW SELECTED (highlighted/active state visible)
- Step "Click Settings": Verify Settings page/panel IS NOW VISIBLE
```

### Service Changes

**Removed `action_detector` usage (service.py)**:

Before:
```python
if self._action_detector.matches_step(step, action):
    state.mark_step_completed(step_id)
    return {"matched": True}
```

After:
```python
# Build action context without pre-judging
action_context = self._build_action_context(state, request)

# Ask LLM to verify via vision
effective_message = (
    f"User performed this action: {action_json}\n"
    f"IMPORTANT: Analyze the screenshot to determine if this action completed the current step."
)

# LLM returns action_completed: true/false
assistant_decision = await self._llm.generate(llm_input)

# Use LLM's verdict
if assistant_decision.action_completed is True:
    state.mark_step_completed(current_step.config.id, evidence={"source": "vision_verified"})
```

### LLM Client Changes

**Parse `action_completed` field (llm_client.py)**:
```python
action_completed = payload.get("action_completed")
if action_completed is not None:
    logger.info(f"LLM vision verification: action_completed={action_completed}")

decision = AssistantDecision(
    assistant_message=assistant_message,
    pointer=pointer,
    action_completed=action_completed,  # NEW
    ...
)
```

## Example Flow

### Step 3: "Open Integrations Dropdown"

**User Action:**
1. User clicks near "Integrations" text
2. Frontend captures screenshot showing dropdown NOW OPEN
3. Frontend sends to backend: `{action: {type: "click", element: {...}}, dom_snapshot: "..."}`

**Backend Processing:**
```python
# 1. Build action context (no pre-judgment)
action_context = {
    "element_text": "Integrations",
    "current_step": "Open Integrations Dropdown",
    "action": {...}
}

# 2. Ask LLM to verify
effective_message = """
User performed this action: {type: "click", element: {text: "Integrations", ...}}

Current step: 'Open Integrations Dropdown' (id: 3)

IMPORTANT: Analyze the screenshot to determine if this action completed the current step.
Set action_completed: true if you see visual evidence of success.
"""

# 3. LLM analyzes screenshot and responds
{
  "assistant_message": "Great! The integrations menu is now open. Select Gmail from the list.",
  "pointer": {
    "x": 450,
    "y": 320,
    "tooltipText": "Click Gmail here",
    "element_hints": {"text_contains": "Gmail"}
  },
  "action_completed": true  # ✅ LLM verified dropdown opened!
}

# 4. Backend marks step complete
state.mark_step_completed("3", evidence={"source": "vision_verified"})
```

**User sees:**
- ✅ Step 3 marked complete
- 👆 Pointer moves to Gmail option
- 💬 "Great! The integrations menu is now open. Select Gmail from the list."

## Edge Cases Handled

### Dropdown Click Missed Target
**User clicks 10px away from dropdown button**

LLM Response:
```json
{
  "assistant_message": "Almost there! Click directly on the Integrations button to open the menu.",
  "pointer": {
    "x": 400,
    "y": 300,
    "tooltipText": "Click here",
    "element_hints": {"text_contains": "Integrations"}
  },
  "action_completed": false  # ❌ Dropdown didn't open
}
```

### File Upload Dialog
**Step: "Upload app icon"**

LLM verifies file picker dialog IS OPEN:
```json
{
  "assistant_message": "Perfect! The file picker is open. Select your app icon file.",
  "action_completed": true
}
```

### Tab Switch
**Step: "Click Reviews tab"**

LLM verifies Reviews tab IS NOW ACTIVE (visual state change):
```json
{
  "assistant_message": "Nice! You're now viewing reviews. Let's head back to Products.",
  "pointer": {...},
  "action_completed": true
}
```

## Performance Impact

**No additional cost!**
- Before: 1 API call for guidance
- After: 1 API call for guidance + verification (same call!)

The `action_completed` field is just an additional output from the same Vision API call we were already making.

## Migration Notes

### Deprecated Components

**action_detector.py** - No longer used for action verification. Can be removed in future cleanup.

The `ActionDetector` class is still instantiated but its `matches_step` method is never called.

### Legacy Fields (Deprecated)

**AssistantDecision fields:**
- `advance_to_step_id` - LLM shouldn't use this anymore
- `mark_completed_step_id` - LLM shouldn't use this anymore

These are kept for backwards compatibility but logged as warnings if LLM tries to use them.

## Testing Recommendations

### Manual Testing

1. **Dropdown interactions**: Click dropdown → verify step completes only when dropdown opens
2. **Missed clicks**: Click near but not on element → verify step doesn't complete
3. **Modal dialogs**: Trigger modal → verify step completes when modal appears
4. **Form submissions**: Submit form → verify step completes when success message shown
5. **Tab switches**: Click tab → verify step completes when tab becomes active

### Key Metrics to Monitor

- **Action completion accuracy**: % of correctly verified actions
- **False positives**: Steps marked complete when they shouldn't be
- **False negatives**: Steps not marked complete when they should be
- **API latency**: Verify no significant increase (should be same)

## Future Enhancements

### Confidence Scoring
Add `confidence: 0.0-1.0` to indicate LLM's certainty:
```json
{
  "action_completed": true,
  "confidence": 0.95
}
```

### Visual Diffs
Send before/after screenshots to help LLM see changes:
```python
{
  "screenshot_before": "...",
  "screenshot_after": "...",
  "action": {...}
}
```

### Partial Completion
Support multi-step interactions:
```json
{
  "action_completed": "partial",
  "progress": 0.5,
  "next_action": "Now click the Save button"
}
```

## Rollback Plan

If vision verification has issues:

1. **Revert service.py**: Change `_build_action_context` back to `_analyze_widget_action`
2. **Re-enable action_detector**: Uncomment the `matches_step` call
3. **Remove prompt changes**: Revert prompting.py to previous version
4. **Note**: This is unlikely to be needed - vision is more reliable than DOM matching

## Related Documentation

- [Hybrid Vision + DOM Architecture](./hybrid_onboarding_architecture.md)
- [Modern Screenshot Migration](./modern_screenshot_migration.md)
- [Animated Pointer Feature](./animated_pointer.md)
