# Animated Onboarding Pointer

**Last Updated**: 2025-10-12
**Component**: `OnboardingPointer.tsx`
**Feature**: Realistic animated cursor with hybrid vision + DOM positioning

---

## Overview

The onboarding pointer system provides an animated, cursor-like visual guide that smoothly moves across the screen to direct users to target elements. It combines:

- 🖱️ **Realistic cursor design** - SVG cursor icon (not pulsing circles)
- ✨ **Smooth GPU-accelerated animation** - Transform-based movement
- 🎯 **Hybrid positioning** - DOM-based element finding with LLM coordinate fallback
- 🌍 **Cross-viewport accuracy** - Works on any screen size
- 💬 **Contextual tooltips** - Actionable guidance text

---

## Visual Design

### Cursor Icon

**Design Evolution:**
- **Before**: Pulsing circles (abstract, not intuitive)
- **After**: Realistic cursor SVG (familiar, clear intent)

**SVG Structure:**
```svg
<svg width="32" height="32" viewBox="0 0 24 24">
  {/* White outline for visibility */}
  <path d="M5 3L5 17L9 13L12 19L14.5 18L11.5 12L17 12L5 3Z"
        fill="white" stroke={primaryColor} />

  {/* Colored fill with opacity */}
  <path d="M5 3L5 17L9 13L12 19L14.5 18L11.5 12L17 12L5 3Z"
        fill={primaryColor} opacity="0.8" />
</svg>
```

### Animation States

**1. Idle Animation** (when stationary):
```css
@keyframes cursorIdle {
  0%, 100% { transform: translateY(0px) rotate(0deg); }
  50%      { transform: translateY(-4px) rotate(-2deg); }
}
```
- Subtle floating motion
- 2s duration, infinite loop
- Creates "alive" feeling

**2. Bounce Animation** (on arrival):
```css
@keyframes cursorBounce {
  0%   { transform: scale(1) rotate(0deg); }
  30%  { transform: scale(1.3) rotate(-5deg); }
  50%  { transform: scale(0.9) rotate(2deg); }
  70%  { transform: scale(1.1) rotate(-2deg); }
  100% { transform: scale(1) rotate(0deg); }
}
```
- Playful arrival animation
- 0.8s duration
- Draws attention without being distracting

**3. Pulsing Ring** (during movement):
```css
@keyframes ringPulse {
  0%   { transform: scale(0.5); opacity: 0.8; }
  100% { transform: scale(2); opacity: 0; }
}
```
- Expanding ring around cursor
- Creates motion trail effect
- 0.8s synchronized with movement

**4. Pulsing Dot** (click indicator):
```css
@keyframes dotPulse {
  0%, 100% { opacity: 1; transform: scale(1); }
  50%      { opacity: 0.4; transform: scale(0.8); }
}
```
- Small dot near cursor tip
- Indicates clickable action
- 2s duration, infinite loop

---

## Movement Animation

### GPU-Accelerated Transform

**Before (CPU-bound):**
```typescript
style={{
  left: `${x}px`,
  top: `${y}px`,
  transition: 'left 0.6s, top 0.6s'
}}
```

**After (GPU-accelerated):**
```typescript
style={{
  position: 'fixed',
  left: 0,
  top: 0,
  transform: `translate(${x}px, ${y}px)`,
  transition: 'transform 0.8s cubic-bezier(0.34, 1.56, 0.64, 1)',
  willChange: 'transform, opacity'
}}
```

**Benefits:**
- ✅ 60fps smooth animation (GPU layer)
- ✅ No layout reflow/repaint
- ✅ Better performance on mobile
- ✅ More natural motion curve

### Easing Curve

**Cubic-bezier(0.34, 1.56, 0.64, 1):**
- Slight overshoot (1.56) creates "bouncy" effect
- Natural deceleration
- Feels like real cursor movement
- Professional polish

### First Render vs. Movement

```typescript
transition: isFirstRender
  ? 'opacity 0.3s ease-in-out'  // Fade in only
  : 'transform 0.8s cubic-bezier(0.34, 1.56, 0.64, 1), opacity 0.3s ease-in-out'
```

- **First appearance**: Fades in at target location (no movement)
- **Subsequent updates**: Smoothly animates from previous position
- Prevents jarring "fly in from nowhere" effect

---

## Hybrid Positioning System

### Architecture

The pointer uses **two-tier positioning** for maximum accuracy:

```
┌──────────────────────────────────────────────────────┐
│ 1. LLM Analyzes Screenshot                           │
│    Returns: coordinates + element_hints              │
└─────────────────────┬────────────────────────────────┘
                      │
                      ▼
┌──────────────────────────────────────────────────────┐
│ 2. Frontend Element Finder                           │
│    Try: Find element in DOM using hints              │
└─────────────────────┬────────────────────────────────┘
                      │
          ┌───────────┴───────────┐
          │                       │
          ▼                       ▼
    ✅ Found                  ❌ Not Found
          │                       │
          │                       │
    Use DOM coords            Use LLM coords
    (100% accurate)           (may scale wrong)
```

### Element Hints

**From LLM:**
```json
{
  "text_contains": "Add to Cart",
  "tag_name": "button",
  "near_text": "Wireless Headphones",
  "role": "button",
  "attributes": {...}
}
```

**Element Finder Algorithm:**

```typescript
function findElementByHints(hints: ElementHints) {
  // 1. Get candidates by tag
  let candidates = document.querySelectorAll(hints.tag_name);

  // 2. PRIORITIZE EXACT TEXT MATCHES
  const exactMatches = candidates.filter(el =>
    el.textContent.trim().toLowerCase() === hints.text_contains.toLowerCase()
  );
  if (exactMatches.length > 0) {
    candidates = exactMatches;  // Use exact matches only
  } else {
    // Fall back to partial matches
    candidates = candidates.filter(el =>
      el.textContent.toLowerCase().includes(hints.text_contains.toLowerCase())
    );
  }

  // 3. FLEXIBLE ROLE/ATTRIBUTE FILTERING
  // Only apply if it won't eliminate all candidates
  if (hints.role) {
    const roleFiltered = candidates.filter(el =>
      el.getAttribute('role') === hints.role
    );
    if (roleFiltered.length > 0) {
      candidates = roleFiltered;  // Use role filter
    } else {
      // Skip role filter - keep candidates we found
    }
  }

  // 4. SMART PROXIMITY FILTERING
  if (hints.near_text && candidates.length > 1) {
    // Find MOST SPECIFIC element containing near_text
    const contextElements = document.querySelectorAll('*')
      .filter(el => el.textContent.includes(hints.near_text))
      .filter(el => !['html', 'body', 'main'].includes(el.tagName.toLowerCase()))
      .sort((a, b) => a.textContent.length - b.textContent.length);  // Shortest = most specific

    const contextElement = contextElements[0];
    // Keep only candidates within 500px of context element
    candidates = candidates.filter(el => {
      const distance = calculateDistance(el, contextElement);
      return distance < 500;
    });
  }

  // 5. Return DOM coordinates
  const element = candidates[0];
  const rect = element.getBoundingClientRect();
  return {
    x: rect.left + rect.width / 2,
    y: rect.top + rect.height / 2
  };
}
```

### Key Improvements (2025-10-12)

**1. Exact Text Match Prioritization**
- **Problem**: "Products" matched both "Products" tab and "Browse Products" button
- **Solution**: Prefer exact matches over partial matches
- **Result**: Step 4 now points to correct "Products" tab

**2. Flexible Role/Attribute Filters**
- **Problem**: "Reviews" tab missing `role="tab"` eliminated all candidates
- **Solution**: Skip filters that would eliminate all candidates
- **Result**: Works on elements without semantic ARIA roles

**3. Smart Proximity Filtering**
- **Problem**: `near_text` matched HTML root element (contains all text)
- **Solution**: Find most specific element by text length, exclude containers
- **Result**: "Add to Cart near Wireless Headphones" finds correct button

**4. Cross-Viewport Accuracy**
- **Problem**: LLM coordinates based on screenshot resolution don't scale
- **Solution**: DOM-based positioning uses actual element coordinates
- **Result**: Accurate on laptop, external monitor, any screen size

---

## State Management

### Component State

```typescript
const [isVisible, setIsVisible] = useState(false);      // Fade in/out
const [position, setPosition] = useState({ x: 0, y: 0 }); // Current position
const [isFirstRender, setIsFirstRender] = useState(true); // Animation mode
const [currentTooltip, setCurrentTooltip] = useState(''); // Tooltip text
const [isAnimating, setIsAnimating] = useState(false);   // Movement animation
```

### Update Flow

```typescript
useEffect(() => {
  if (pointer) {
    // 1. Try hybrid positioning
    const domCoords = pointer.element_hints
      ? findElementByHints(pointer.element_hints)
      : null;

    const { x, y } = domCoords || { x: pointer.x, y: pointer.y };

    // 2. Trigger animation if position changed
    if (position.x !== x || position.y !== y) {
      setIsAnimating(true);
      setTimeout(() => setIsAnimating(false), 800);
    }

    // 3. Update position (CSS transition handles animation)
    setPosition({ x, y });
    setCurrentTooltip(pointer.tooltipText);
    setIsVisible(true);
    setIsFirstRender(false);
  }
}, [pointer]);
```

---

## Performance

### Optimization Techniques

**1. GPU Acceleration**
- `transform: translate()` instead of `left/top`
- `willChange: 'transform, opacity'` creates GPU layer
- No layout reflow/repaint

**2. CSS Transitions**
- Native browser animation (60fps)
- No JavaScript animation loops
- Automatic frame interpolation

**3. Minimal Re-renders**
- State updates only when pointer changes
- Memoized computations where possible

### Performance Metrics

- Element finding: <10ms
- Screenshot capture: ~100-200ms
- LLM inference: ~2-3s
- Animation: 60fps (GPU accelerated)
- **Total per action**: ~2.5-3.5s

---

## Accessibility

### Design Considerations

✅ **High Contrast**: White outline on colored cursor
✅ **Drop Shadow**: Visible on any background
✅ **Non-Interactive**: `pointerEvents: 'none'` - doesn't block clicks
✅ **Clear Intent**: Cursor shape universally understood
✅ **Motion Timing**: 0.8s - fast enough but not jarring
✅ **Tooltip**: Explicit text guidance for context

### Browser Compatibility

- CSS transitions: All modern browsers
- SVG: All modern browsers
- Transform3d: All modern browsers (GPU)
- Fallback: If animations fail, pointer still appears (functional)

---

## Future Enhancements

### Potential Improvements

**1. Adaptive Speed**
```typescript
const duration = Math.min(Math.max(distance / 1000, 0.5), 1.2);
```
- Longer distances move slightly faster
- Prevents waiting too long

**2. Path-Based Animation**
```typescript
transition: 'offset-path 0.8s'
offsetPath: 'path("M ... C ...")'
```
- Curved paths instead of straight lines
- More natural, less "robotic"

**3. Click Animation**
```css
@keyframes clickPulse {
  0% { transform: scale(1); }
  50% { transform: scale(1.2); }
  100% { transform: scale(1); }
}
```
- Visual feedback when step completes
- Confirms user's action was correct

**4. Sound Effects** (Optional)
```typescript
const moveSound = new Audio('/sounds/whoosh.mp3');
const clickSound = new Audio('/sounds/click.mp3');
```
- Audio feedback for movement/completion
- Configurable (off by default)

**5. Configuration Options**
```typescript
interface PointerConfig {
  animationDuration: number;     // Default: 800ms
  easingFunction: string;        // Default: cubic-bezier(...)
  enableBounce: boolean;         // Default: true
  enableIdleAnimation: boolean;  // Default: true
  enableSoundEffects: boolean;   // Default: false
}
```

---

## Testing Checklist

### Visual Testing
- [ ] Cursor appears at correct position
- [ ] Smooth movement between positions
- [ ] Fade in on first appearance
- [ ] Bounce animation on arrival
- [ ] Idle floating when stationary
- [ ] Tooltip displays correctly
- [ ] Visible on all backgrounds

### Positioning Testing
- [ ] Exact text matches work (e.g., "Products" vs "Browse Products")
- [ ] Role filters are flexible (doesn't break without ARIA roles)
- [ ] Proximity filter finds correct element (not HTML root)
- [ ] DOM coordinates used when hints work
- [ ] Falls back to LLM coordinates gracefully
- [ ] Accurate on laptop screen
- [ ] Accurate on external monitor
- [ ] Accurate after window resize

### Edge Cases
- [ ] Very long movements (>2000px)
- [ ] Rapid pointer updates
- [ ] Off-screen starting position
- [ ] Multiple elements with same text
- [ ] Elements without role attributes
- [ ] Nested elements

---

## Code Examples

### Complete Component Structure

```typescript
<div
  style={{
    position: 'fixed',
    left: 0,
    top: 0,
    transform: `translate(${x}px, ${y}px)`,
    zIndex: 999999,
    pointerEvents: 'none',
    opacity: isVisible ? 1 : 0,
    transition: isFirstRender
      ? 'opacity 0.3s ease-in-out'
      : 'transform 0.8s cubic-bezier(0.34, 1.56, 0.64, 1), opacity 0.3s ease-in-out',
    willChange: 'transform, opacity',
  }}
>
  {/* Cursor SVG */}
  <svg
    width="32"
    height="32"
    style={{
      animation: isAnimating
        ? 'cursorBounce 0.8s ease-out'
        : 'cursorIdle 2s ease-in-out infinite'
    }}
  >
    {/* Cursor paths */}
  </svg>

  {/* Pulsing ring */}
  {isAnimating && <div className="ring-pulse" />}

  {/* Click indicator dot */}
  <div className="click-dot" />

  {/* Tooltip */}
  {currentTooltip && (
    <div className="tooltip">
      {currentTooltip}
      <div className="arrow" />
    </div>
  )}
</div>
```

---

## Related Documentation

- **Main Onboarding Guide**: [ONBOARDING.md](./ONBOARDING.md)
- **Vision-Based Verification**: [vision_based_verification.md](./vision_based_verification.md)
- **Component**: `/src/widget/components/OnboardingPointer.tsx`
- **Element Finder**: `OnboardingPointer.tsx:24-155`

---

**Built with ❤️ for the smoothest onboarding experience!**
