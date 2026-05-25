# Onboarding System Documentation

**Last Updated**: 2025-10-12

## Overview

The Hobbes onboarding system provides AI-powered, step-by-step user onboarding with:
- 🎯 **Vision-based step verification** - Claude Vision analyzes screenshots to verify action completion
- 👆 **Animated cursor guidance** - Smooth cursor animations guide users to target elements
- 🎨 **Hybrid positioning** - DOM-based element finding with LLM coordinate fallback
- 💬 **Conversational guidance** - Users can ask questions while completing steps
- 🔄 **Automatic progression** - Steps advance automatically when actions are completed

---

## Architecture

### Core Components

```
┌─────────────────────────────────────────────────────────────┐
│ Frontend (React Widget)                                     │
│  - useOnboarding hook                                       │
│  - OnboardingPointer component                              │
│  - Action tracking & DOM capture                            │
└─────────────────────┬───────────────────────────────────────┘
                      │
                      ▼
┌─────────────────────────────────────────────────────────────┐
│ Backend (FastAPI)                                           │
│  - POST /api/onboarding/sessions                            │
│  - POST /api/onboarding/sessions/{id}/turns                 │
│  - Vision-based verification with Claude                    │
└─────────────────────┬───────────────────────────────────────┘
                      │
                      ▼
┌─────────────────────────────────────────────────────────────┐
│ Claude Vision API                                           │
│  - Analyzes screenshots                                     │
│  - Verifies action completion                               │
│  - Provides pointer coordinates & guidance                  │
└─────────────────────────────────────────────────────────────┘
```

### Vision-Based Verification

**How it works:**
1. User performs action (click, input, navigation)
2. Frontend captures screenshot + action details
3. Backend sends to Claude Vision with prompt:
   - "User clicked X. Did this complete the current step?"
   - Screenshot shows before/after state
4. Claude responds with:
   - `action_completed: true/false` - Vision-verified completion
   - `assistant_message` - Acknowledgment + next step guidance
   - `pointer` - Coordinates for next element
5. Backend marks step complete (if verified) and advances

**Benefits:**
- ✅ Single source of truth (what user sees)
- ✅ Handles all UI patterns (dropdowns, modals, tabs, etc.)
- ✅ No fragile DOM selectors
- ✅ No additional API calls (same call for guidance + verification)

### Hybrid Positioning System

The animated cursor uses **hybrid vision + DOM positioning** for 100% accuracy:

**1. Element Hints from LLM**
```json
{
  "pointer": {
    "x": 450,
    "y": 300,
    "tooltipText": "Click here",
    "element_hints": {
      "text_contains": "Add to Cart",
      "tag_name": "button",
      "near_text": "Wireless Headphones",
      "role": "button"
    }
  }
}
```

**2. Frontend Element Finder**
```typescript
function findElementByHints(hints: ElementHints) {
  // 1. Filter by tag name
  let candidates = document.querySelectorAll(hints.tag_name);

  // 2. Prioritize exact text matches over partial
  const exactMatches = candidates.filter(el =>
    el.textContent.trim() === hints.text_contains
  );

  // 3. Apply role/attributes filters (flexible - won't eliminate all)
  // 4. Use near_text for proximity filtering (finds most specific element)
  // 5. Return DOM coordinates from bounding rect

  return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 };
}
```

**3. Fallback to LLM Coordinates**
If element hints don't find a match, fall back to LLM's vision-based coordinates.

**Key Improvements (2025-10-12)**:
- ✅ **Exact text matching** - Prefers "Products" over "Browse Products"
- ✅ **Flexible filters** - Role/attributes are preferences, not requirements
- ✅ **Smart proximity** - Finds most specific element for `near_text` (not HTML root)
- ✅ **Cross-viewport accuracy** - Works on laptop and external monitors

### Animated Cursor

**Design:**
- Realistic cursor SVG (not pulsing circles)
- Smooth GPU-accelerated movement (`transform: translate()`)
- Bounce animation on arrival
- Idle floating animation
- Tooltip with actionable guidance

**Animation Behavior:**
- First appearance: Fade in (0.3s)
- Movement: Smooth 0.8s transition with cubic-bezier easing
- Visual feedback: Pulsing ring during movement

---

## Quick Start

### 1. Start Backend
```bash
cd backend
python -m uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

### 2. Start Widget Dev Server
```bash
cd hobbesWidget
npm run dev
```

### 3. Enable Onboarding

**Option A: URL Parameter (Easiest)**
```
http://localhost:5173/?hobbes_onboarding=true
```

**Option B: Database Config**
```sql
UPDATE organizations
SET widget_config = jsonb_set(
  widget_config,
  '{onboarding_enabled}',
  'true'
)
WHERE client_key = 'your-org-id';
```

**Option C: Runtime Initialization**
```javascript
window.HobbesWidget.init({
  clientKey: 'your-key',
  onboarding: {
    enabled: true,
    autoStart: true,
    steps: [...]
  }
});
```

### 4. Test Demo Flow

The demo includes 5 steps:
1. Click "Browse Products"
2. Click "Reviews" tab
3. Click "FAQ" tab
4. Click "Products" tab
5. Add "Wireless Headphones" to cart

Watch console logs to see step progression and element finding.

---

## Step Configuration

### Step Schema

```typescript
interface OnboardingStep {
  id: string;                    // Unique identifier
  title: string;                 // User-facing title
  description?: string;          // Detailed guidance
  text_hint?: string;            // Text to match in element
  success_event?: string;        // Optional: specific event name
  metadata?: Record<string, any>; // Custom data
}
```

### Examples

**Button Click:**
```javascript
{
  id: "click_products",
  title: "Browse Products",
  description: "Click the Browse Products button to explore our catalog",
  text_hint: "Browse Products"
}
```

**Tab Navigation:**
```javascript
{
  id: "view_reviews",
  title: "View Reviews",
  description: "Click on the Reviews tab to see customer feedback",
  text_hint: "Reviews"
}
```

**Contextual Action (near_text):**
```javascript
{
  id: "add_to_cart",
  title: "Add Wireless Headphones to Cart",
  description: "Click the Add to Cart button for Wireless Headphones",
  text_hint: "Add to Cart",
  metadata: {
    product_name: "Wireless Headphones"  // LLM uses for near_text hint
  }
}
```

**Input Field:**
```javascript
{
  id: "enter_email",
  title: "Enter Email",
  description: "Type your email in the email field",
  text_hint: "email"  // Matches input name/placeholder/id
}
```

---

## API Reference

### Create Session

```http
POST /api/onboarding/sessions
Content-Type: application/json

{
  "session_id": "uuid",
  "client_key": "org-123",
  "user_id": "user-456",
  "email": "user@example.com",
  "steps": [
    {
      "id": "step1",
      "title": "Click Get Started",
      "text_hint": "Get Started"
    }
  ]
}
```

**Response:**
```json
{
  "session": {
    "session_id": "uuid",
    "is_complete": false,
    "completed_step_ids": [],
    "active_step": {
      "id": "step1",
      "title": "Click Get Started",
      "status": "active",
      "position": 1,
      "total_steps": 3
    }
  },
  "highlight": null,
  "steps": [
    {
      "id": "step1",
      "title": "Click Get Started",
      "description": null,
      "status": "active",
      "position": 1,
      "total_steps": 3
    },
    {
      "id": "step2",
      "title": "Enter Email",
      "description": null,
      "status": "pending",
      "position": 2,
      "total_steps": 3
    },
    {
      "id": "step3",
      "title": "Create Password",
      "description": null,
      "status": "pending",
      "position": 3,
      "total_steps": 3
    }
  ]
}
```

### Process Turn

```http
POST /api/onboarding/sessions/{session_id}/turns
Content-Type: application/json

{
  "message": "How do I do this?",  // Optional user message
  "action": {                       // Optional user action
    "type": "click",
    "step_id": "step1",
    "payload": {
      "element": {
        "text": "Get Started",
        "tagName": "BUTTON",
        "selector": "button.cta"
      }
    }
  },
  "dom_snapshot": "data:image/jpeg;base64,...",  // Screenshot
  "dom_structure": {...},                         // Structured DOM
  "viewport": {
    "width": 1920,
    "height": 1080
  }
}
```

**Response:**
```json
{
  "assistant_message": "Perfect! You clicked Get Started. Now enter your email.",
  "pointer": {
    "x": 450,
    "y": 350,
    "tooltipText": "Enter your email here",
    "action": "point",
    "element_hints": {
      "text_contains": "email",
      "tag_name": "input",
      "role": null
    }
  },
  "highlight": null,
  "session": {
    "session_id": "uuid",
    "is_complete": false,
    "completed_step_ids": ["step1"],
    "active_step": {
      "id": "step2",
      "title": "Enter Email",
      "status": "active",
      "position": 2,
      "total_steps": 3
    }
  }
}
```

### Demo Endpoint

```http
GET /api/widget/onboarding/demo-steps
```

Returns pre-configured demo onboarding flow (5 steps).

---

## Frontend Integration

### useOnboarding Hook

```typescript
import { useOnboarding } from './hooks/useOnboarding';

function OnboardingFlow() {
  const {
    // State
    currentStep,       // Current active step
    completedSteps,    // Array of completed step IDs
    isComplete,        // All steps done?
    messages,          // Chat messages
    isLoading,         // Processing?
    error,             // Error message
    sessionId,         // Current session ID

    // Actions
    startOnboarding,   // () => Promise<void>
    sendMessage,       // (text: string) => Promise<void>
    restartOnboarding, // () => Promise<void>
  } = useOnboarding({
    clientKey: 'org-123',
    userId: 'user-456',
    email: 'user@example.com',
    steps: onboardingSteps,
    enableHighlight: false,  // Vision-based pointer only
    primaryColor: '#007bff',
    onComplete: () => console.log('Done!'),
  });

  return (
    <div>
      {currentStep && (
        <div>
          <h2>Step {currentStep.position} of {currentStep.total_steps}</h2>
          <p>{currentStep.description}</p>
        </div>
      )}
    </div>
  );
}
```

### OnboardingPointer Component

Automatically rendered by `useOnboarding` hook when pointer data is received. No manual integration needed.

---

## Configuration

### Backend Configuration

**Environment Variables:**
```bash
ANTHROPIC_API_KEY=your-claude-api-key
DATABASE_URL=postgresql://...
```

**Prompt Customization:**
Edit `/backend/onboarding/prompting.py` to customize:
- System prompt instructions
- JSON response template
- Vision verification rules
- Coordinate system guidance

### Frontend Configuration

**Screenshot Settings (`visualCapture.ts`):**
```typescript
{
  library: 'modern-screenshot',  // Library choice
  captureViewportOnly: true,     // Only visible area
  type: 'jpeg',                  // Image format
  quality: 0.8,                  // JPEG quality
  scale: 1.0,                    // No scaling
}
```

**Action Tracking:**
Automatically tracks:
- `click` - Button/link clicks
- `focusin` - Input field focus
- `change` - Form field changes
- `input` - Text input (debounced)

---

## How It Works

### Complete Flow Example

**Step: "Click Browse Products Button"**

1. **User sees pointer**
   - Animated cursor at coordinates (450, 300)
   - Tooltip: "Click here to browse products"

2. **User clicks button**
   - Frontend captures click event
   - Takes screenshot
   - Sends to backend:
     ```json
     {
       "action": {"type": "click", "element": {"text": "Browse Products"}},
       "dom_snapshot": "base64...",
       "viewport": {"width": 1920, "height": 1080}
     }
     ```

3. **Backend processes**
   - Sends to Claude Vision:
     - Screenshot
     - "User clicked 'Browse Products'. Did this complete the step?"
   - Claude analyzes and responds:
     ```json
     {
       "assistant_message": "Great! Now check out the Reviews tab.",
       "pointer": {
         "x": 520,
         "y": 180,
         "tooltipText": "Click Reviews tab",
         "element_hints": {
           "text_contains": "Reviews",
           "tag_name": "button"
         }
       },
       "action_completed": true
     }
     ```
   - Marks step complete
   - Advances to next step

4. **Frontend updates**
   - Displays message: "Great! Now check out the Reviews tab."
   - Cursor smoothly animates to (520, 180)
   - Element finder searches DOM:
     - Finds button with exact text "Reviews"
     - Uses DOM coordinates instead of LLM's
     - Positions cursor at center of actual element
   - Progress: 1/5 steps complete

5. **User clicks Reviews tab**
   - Process repeats...

---

## Edge Cases Handled

### 1. Multi-Step Completion Prevention
**Problem:** LLM seeing multiple target elements and marking future steps complete

**Solution:**
- Prompt explicitly says "ONLY verify the CURRENT step"
- Backend validates action was actually performed (`request.action is not None`)
- Only ONE step marked complete per user action

### 2. Race Condition (Concurrent Requests)
**Problem:** Multiple events firing simultaneously (e.g., `focusin` + `change`)

**Solution:**
- Mutex lock (`isProcessingActionRef`) prevents concurrent requests
- Actions processed sequentially
- Duplicate actions filtered (same element within 500ms)

### 3. Viewport Scaling
**Problem:** Pointer accurate on laptop but wrong on external monitor

**Solution:**
- Hybrid positioning uses actual DOM element coordinates
- Element hints filter intelligently (exact matches, flexible roles)
- Falls back to LLM coordinates only if element not found

### 4. Wrong Element Selected
**Problem:** LLM matches "Browse Products" instead of "Products"

**Solution:**
- Exact text matches prioritized over partial matches
- `near_text` proximity filter finds most specific element (not HTML root)
- Role/attributes are preferences, not hard requirements

### 5. Off-Track Exploration
**Problem:** User clicks wrong element

**Solution:**
- Vision verification returns `action_completed: false`
- Conversational acknowledgment: "I see you're exploring! To continue, click..."
- Re-points to correct element

### 6. Page Navigation
**Problem:** User navigates away from current page

**Solution:**
- Backend detects via DOM change
- Provides guidance about returning to correct page
- Maintains session state

---

## Troubleshooting

### Pointer Not Appearing

**Check:**
1. Backend logs: Is pointer data in response?
2. Element hints: Are they finding the element?
3. Console logs: Look for "❌ No matching element found in DOM"

**Fix:**
- Make `text_hint` more specific
- Remove optional role/attributes that might not exist
- Check element actually exists on page

### Steps Not Completing

**Check:**
1. Backend logs: `action_completed: true` from LLM?
2. Console: Is action being tracked?
3. Vision verification: Is LLM seeing the result?

**Fix:**
- Ensure screenshot shows the UI change
- Make step description clearer
- Check action type matches step requirement

### Pointer Position Inaccurate

**Check:**
1. Console: "✅ Using DOM-based positioning" or "⚠️ Using LLM coordinates"?
2. Element hints: Are filters too strict (eliminating all candidates)?
3. Viewport size: Reported correctly?

**Fix:**
- Use hybrid positioning (element hints)
- Make role/attributes optional
- Simplify `text_hint` to ensure matches

### Race Conditions

**Check:**
1. Multiple actions fired at same time?
2. Console: "Skipping action - request already in progress"

**Fix:**
- Already handled by mutex lock
- If still occurring, increase debounce time

---

## Best Practices

### 1. Design Clear Steps
- ✅ One action per step
- ✅ Use exact button/link text in `text_hint`
- ✅ Provide detailed descriptions for context
- ❌ Don't make steps too generic

### 2. Test Thoroughly
- Happy path (all steps in order)
- Off-track (wrong element clicks)
- Different screen sizes
- Different browsers

### 3. Monitor Performance
- Vision verification: ~2-3s per action
- Element finding: <10ms
- Total: ~2.5-3.5s per step

### 4. Handle Errors Gracefully
- Show loading states during processing
- Provide clear error messages
- Allow retry on failure
- Offer "Ask for help" option

### 5. Analytics
Track:
- Step completion rates
- Time per step
- Common mistakes
- Drop-off points

---

## Related Documentation

- **Backend Service**: `/backend/onboarding/service.py`
- **LLM Prompting**: `/backend/onboarding/prompting.py`
- **Frontend Hook**: `/src/widget/hooks/useOnboarding.ts`
- **Pointer Component**: `/src/widget/components/OnboardingPointer.tsx`
- **Element Finding**: `OnboardingPointer.tsx:24-155`

---

## Support

For questions or issues:
1. Check console logs (comprehensive logging throughout)
2. Review this documentation
3. Check backend logs for LLM responses
4. Test with simple 1-2 step flows first

---

**Built with ❤️ using Claude Vision and intelligent DOM positioning!**
