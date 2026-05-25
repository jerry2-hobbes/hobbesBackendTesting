# Onboarding System CRUD API Documentation

## Overview

This document describes the customer-managed onboarding system that allows organizations to create, configure, and manage onboarding flows through a platform UI. The system replaces hardcoded demo steps with database-driven configuration.

### Key Features

- **Multiple Flows**: Organizations can create multiple onboarding flows (e.g., "New User Tour", "Admin Setup")
- **Version Control**: Flows support draft/published/archived states with version history
- **Natural Language Steps**: Steps are defined with natural language instructions that the LLM interprets
- **Conditional Branching**: Show/hide steps based on user responses or attributes
- **Pre-Onboarding Questionnaire**: Collect information before starting the onboarding flow
- **Reusable Questions**: Questions can be shared across multiple flows
- **Session Tracking**: Track user progress, responses, and completion metrics
- **Analytics**: Detailed event logs for step completions and user behavior

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                    Platform UI (Frontend)                    │
│              (Customer configures flows here)                │
└───────────────────────────┬─────────────────────────────────┘
                            │ REST API
                            ▼
┌─────────────────────────────────────────────────────────────┐
│              Backend CRUD API (/api/onboarding)              │
│            flow_router.py → flow_service.py                  │
└───────────────────────────┬─────────────────────────────────┘
                            │
                            ▼
┌─────────────────────────────────────────────────────────────┐
│                   Repository Layer                           │
│     (db/repositories/onboarding.py - SQL operations)         │
└───────────────────────────┬─────────────────────────────────┘
                            │
                            ▼
┌─────────────────────────────────────────────────────────────┐
│                PostgreSQL Database (Supabase)                │
│           9 tables for flows, steps, questions, etc.         │
└─────────────────────────────────────────────────────────────┘
```

## Database Schema

### Core Tables

#### 1. `onboarding_flows`
Main container for an onboarding experience.

**Columns:**
- `id` (UUID) - Primary key
- `organization_id` (UUID) - Foreign key to organizations
- `name` (TEXT) - Display name (e.g., "New User Tour")
- `description` (TEXT) - Optional description
- `slug` (TEXT) - URL-friendly identifier (e.g., "new-user-tour")
- `is_active` (BOOLEAN) - Whether flow is active
- `auto_start` (BOOLEAN) - Auto-start when widget loads
- `enable_highlight` (BOOLEAN) - Visual highlighting feature
- `primary_color` (TEXT) - Override widget color
- `theme` (TEXT) - 'light', 'dark', or 'auto'
- `created_at`, `updated_at` - Timestamps
- `created_by` (UUID) - User who created the flow

**Indexes:**
- `organization_id`
- `(organization_id, is_active)`
- `UNIQUE(organization_id, slug)`

#### 2. `onboarding_flow_versions`
Version history for flows (draft, published, archived).

**Columns:**
- `id` (UUID) - Primary key
- `flow_id` (UUID) - Foreign key to onboarding_flows
- `version_number` (INTEGER) - Sequential version number
- `status` (TEXT) - 'draft', 'published', or 'archived'
- `config` (JSONB) - Full flow configuration snapshot
- `published_at`, `published_by` - Publishing info
- `change_notes` (TEXT) - Version change description
- `created_at`, `created_by` - Timestamps

**Indexes:**
- `flow_id`
- `(flow_id, status)`
- `UNIQUE(flow_id, version_number)`

#### 3. `onboarding_steps`
Individual steps within a flow.

**Columns:**
- `id` (UUID) - Primary key
- `flow_id` (UUID) - Foreign key to onboarding_flows
- `step_key` (TEXT) - Unique identifier within flow (e.g., "click-settings")
- `title` (TEXT) - Display title (e.g., "Open Settings")
- `description` (TEXT) - **Natural language instruction for LLM** (critical field)
- `order_index` (INTEGER) - Display order
- `text_hint` (TEXT) - Optional text to look for in UI
- `success_event` (TEXT) - Optional event name that marks completion
- `enable_polling` (BOOLEAN) - Enable UI polling for dynamic content
- `polling_interval_ms` (INTEGER) - Polling frequency (default 500)
- `polling_timeout_ms` (INTEGER) - Polling timeout (default 5000)
- `parent_step_id` (UUID) - For nested/sub-steps
- `metadata` (JSONB) - Flexible additional data
- `created_at`, `updated_at` - Timestamps

**Indexes:**
- `(flow_id, order_index)`
- `parent_step_id`
- `UNIQUE(flow_id, step_key)`

#### 4. `onboarding_conditions`
Branching logic for conditional flows.

**Columns:**
- `id` (UUID) - Primary key
- `flow_id` (UUID) - Foreign key to onboarding_flows
- `step_id` (UUID) - Foreign key to onboarding_steps
- `condition_type` (TEXT) - Type of condition:
  - `question_answer` - Based on questionnaire response
  - `user_attribute` - Based on user property
  - `previous_step` - Based on previous step outcome
  - `custom_event` - Based on custom event
  - `always` - Always show
  - `never` - Never show
- `condition_config` (JSONB) - Condition logic, examples:
  ```json
  {"question_id": "uuid", "operator": "equals", "value": "option1"}
  {"attribute": "role", "operator": "in", "values": ["admin", "owner"]}
  ```
- `action` (TEXT) - Action to take: 'show', 'hide', 'skip'
- `priority` (INTEGER) - Evaluation priority (higher first)
- `created_at`, `updated_at` - Timestamps

**Indexes:**
- `flow_id`
- `step_id`

#### 5. `onboarding_questions`
Reusable questionnaire questions.

**Columns:**
- `id` (UUID) - Primary key
- `organization_id` (UUID) - Foreign key to organizations
- `question_key` (TEXT) - Unique identifier (e.g., "user-role", "company-size")
- `question_text` (TEXT) - Question display text
- `description` (TEXT) - Helper text
- `question_type` (TEXT) - Type:
  - `single_choice` - Radio buttons
  - `multiple_choice` - Checkboxes
  - `text_input` - Short text field
  - `text_area` - Long text field
  - `rating` - 1-5 stars
  - `boolean` - Yes/No
- `options` (JSONB) - Array of `{"value": "...", "label": "..."}`
- `is_required` (BOOLEAN) - Required question
- `validation_rules` (JSONB) - Validation config
- `is_shared` (BOOLEAN) - Can be used across multiple flows
- `metadata` (JSONB) - Additional data
- `created_at`, `updated_at` - Timestamps

**Indexes:**
- `organization_id`
- `(organization_id, is_shared)`
- `UNIQUE(organization_id, question_key)`

#### 6. `onboarding_flow_questions`
Many-to-many link between flows and questions.

**Columns:**
- `id` (UUID) - Primary key
- `flow_id` (UUID) - Foreign key to onboarding_flows
- `question_id` (UUID) - Foreign key to onboarding_questions
- `order_index` (INTEGER) - Display order in questionnaire
- `is_required` (BOOLEAN) - Override question's default
- `custom_label` (TEXT) - Override question text for this flow
- `show_condition` (JSONB) - Conditional display logic
- `created_at` - Timestamp

**Indexes:**
- `(flow_id, order_index)`
- `question_id`
- `UNIQUE(flow_id, question_id)`

#### 7. `onboarding_user_sessions`
Track user progress through onboarding.

**Columns:**
- `id` (UUID) - Primary key
- `organization_id` (UUID) - Foreign key to organizations
- `flow_id` (UUID) - Foreign key to onboarding_flows
- `user_id` (UUID) - Foreign key to users (if authenticated)
- `anonymous_id` (TEXT) - If anonymous user
- `session_id` (TEXT) - Frontend session ID
- `current_step_id` (UUID) - Current step
- `status` (TEXT) - Session status:
  - `not_started`
  - `in_progress`
  - `completed`
  - `abandoned`
  - `skipped`
- `total_steps` (INTEGER) - Total steps in flow
- `completed_steps` (INTEGER) - Number completed
- `time_spent_seconds` (INTEGER) - Total time spent
- `started_at`, `completed_at`, `last_activity_at` - Timestamps
- `user_agent`, `browser_info` (JSONB) - Browser metadata
- `metadata` (JSONB) - Additional tracking data

**Indexes:**
- `organization_id`
- `flow_id`
- `user_id`
- `status`
- `session_id`

#### 8. `onboarding_user_responses`
Store user answers to questionnaire questions.

**Columns:**
- `id` (UUID) - Primary key
- `session_id` (UUID) - Foreign key to onboarding_user_sessions
- `question_id` (UUID) - Foreign key to onboarding_questions
- `answer` (JSONB) - Flexible answer (string, array, number, etc.)
- `is_valid` (BOOLEAN) - Validation status
- `answered_at` - Timestamp

**Indexes:**
- `session_id`
- `question_id`
- `UNIQUE(session_id, question_id)`

#### 9. `onboarding_step_completions`
Detailed event log of step completions for analytics.

**Columns:**
- `id` (UUID) - Primary key
- `session_id` (UUID) - Foreign key to onboarding_user_sessions
- `step_id` (UUID) - Foreign key to onboarding_steps
- `started_at`, `completed_at` - Timestamps
- `time_spent_seconds` (INTEGER) - Time on this step
- `status` (TEXT) - Completion status:
  - `started`
  - `completed`
  - `skipped`
  - `failed`
- `action_count` (INTEGER) - Number of actions taken
- `error_count` (INTEGER) - Number of errors
- `metadata` (JSONB) - Additional event data

**Indexes:**
- `session_id`
- `step_id`
- `status`

## API Endpoints

Base URL: `/api/onboarding`

### Flows

#### `POST /flows`
Create a new onboarding flow.

**Request Body:**
```json
{
  "organization_id": "uuid",
  "name": "New User Tour",
  "description": "Welcome tour for new users",
  "slug": "new-user-tour",
  "is_active": true,
  "auto_start": false,
  "enable_highlight": false,
  "primary_color": "#6366f1",
  "theme": "auto"
}
```

**Response:** `201 Created`
```json
{
  "id": "uuid",
  "organization_id": "uuid",
  "name": "New User Tour",
  "slug": "new-user-tour",
  "is_active": true,
  "auto_start": false,
  "enable_highlight": false,
  "primary_color": "#6366f1",
  "theme": "auto",
  "created_at": "2025-01-15T10:00:00Z",
  "updated_at": "2025-01-15T10:00:00Z",
  "created_by": null
}
```

#### `GET /flows/{flow_id}`
Get a flow by ID.

**Response:** `200 OK`

#### `GET /flows/{flow_id}/complete`
Get complete flow with steps, questions, and conditions.

**Response:** `200 OK`
```json
{
  "id": "uuid",
  "name": "New User Tour",
  "slug": "new-user-tour",
  "is_active": true,
  "auto_start": false,
  "enable_highlight": false,
  "steps": [
    {
      "id": "uuid",
      "flow_id": "uuid",
      "step_key": "open-settings",
      "title": "Open Settings",
      "description": "Click on Settings in the sidebar to configure your app",
      "order_index": 0,
      "text_hint": "Settings",
      "success_event": null,
      "enable_polling": false,
      "metadata": {},
      "created_at": "2025-01-15T10:05:00Z"
    }
  ],
  "questions": [
    {
      "id": "uuid",
      "question_key": "user-role",
      "question_text": "What is your role?",
      "question_type": "single_choice",
      "options": [
        {"value": "admin", "label": "Administrator"},
        {"value": "user", "label": "Regular User"}
      ],
      "is_required": true,
      "order_index": 0
    }
  ],
  "conditions": []
}
```

#### `GET /organizations/{organization_id}/flows`
List flows for an organization.

**Query Parameters:**
- `is_active` (optional): Filter by active status
- `limit` (default: 100): Max results
- `offset` (default: 0): Pagination offset

**Response:** `200 OK` - Array of flow summaries

#### `GET /organizations/{organization_id}/flows/{slug}`
**Widget API Endpoint** - Get active flow by slug with all data.

**Response:** `200 OK` or `404 Not Found`

#### `PUT /flows/{flow_id}`
Update an existing flow.

**Request Body:** (all fields optional)
```json
{
  "name": "Updated Name",
  "is_active": false,
  "primary_color": "#ef4444"
}
```

**Response:** `200 OK`

#### `DELETE /flows/{flow_id}`
Delete a flow (cascades to steps, questions, etc.).

**Response:** `204 No Content`

### Steps

#### `POST /steps`
Create a new step.

**Request Body:**
```json
{
  "flow_id": "uuid",
  "step_key": "open-settings",
  "title": "Open Settings",
  "description": "Click on Settings in the sidebar to configure your app",
  "order_index": 0,
  "text_hint": "Settings",
  "success_event": null,
  "enable_polling": false,
  "polling_interval_ms": 500,
  "polling_timeout_ms": 5000,
  "metadata": {}
}
```

**Response:** `201 Created`

#### `POST /steps/bulk`
Create multiple steps at once.

**Request Body:** Array of step creation objects

**Response:** `201 Created` - Array of created steps

#### `GET /steps/{step_id}`
Get a step by ID.

**Response:** `200 OK`

#### `GET /flows/{flow_id}/steps`
List all steps for a flow (ordered by order_index).

**Response:** `200 OK` - Array of steps

#### `PUT /steps/{step_id}`
Update an existing step.

**Request Body:** (all fields optional)
```json
{
  "title": "Updated Title",
  "description": "Updated description",
  "text_hint": "New hint"
}
```

**Response:** `200 OK`

#### `DELETE /steps/{step_id}`
Delete a step.

**Response:** `204 No Content`

#### `POST /flows/{flow_id}/steps/reorder`
Reorder steps in a flow.

**Request Body:**
```json
{
  "step_order": ["step-uuid-1", "step-uuid-2", "step-uuid-3"]
}
```

**Response:** `200 OK`

### Questions

#### `POST /questions`
Create a new question.

**Request Body:**
```json
{
  "organization_id": "uuid",
  "question_key": "user-role",
  "question_text": "What is your role?",
  "description": "This helps us customize your experience",
  "question_type": "single_choice",
  "options": [
    {"value": "admin", "label": "Administrator"},
    {"value": "user", "label": "Regular User"},
    {"value": "viewer", "label": "Viewer"}
  ],
  "is_required": true,
  "validation_rules": {},
  "is_shared": false,
  "metadata": {}
}
```

**Response:** `201 Created`

#### `GET /questions/{question_id}`
Get a question by ID.

**Response:** `200 OK`

#### `GET /organizations/{organization_id}/questions`
List questions for an organization.

**Query Parameters:**
- `is_shared` (optional): Filter by shared status

**Response:** `200 OK` - Array of questions

#### `PUT /questions/{question_id}`
Update an existing question.

**Response:** `200 OK`

#### `DELETE /questions/{question_id}`
Delete a question.

**Response:** `204 No Content`

### Flow-Question Links

#### `POST /flows/{flow_id}/questions/{question_id}`
Link a question to a flow.

**Query Parameters:**
- `order_index` (required): Display order
- `is_required` (optional): Override question's default
- `custom_label` (optional): Override question text

**Response:** `201 Created`

#### `DELETE /flows/{flow_id}/questions/{question_id}`
Unlink a question from a flow.

**Response:** `204 No Content`

### Conditions

#### `POST /conditions`
Create a new condition.

**Request Body:**
```json
{
  "flow_id": "uuid",
  "step_id": "uuid",
  "condition_type": "question_answer",
  "condition_config": {
    "question_key": "user-role",
    "operator": "equals",
    "value": "admin"
  },
  "action": "show",
  "priority": 0
}
```

**Response:** `201 Created`

#### `GET /flows/{flow_id}/conditions`
Get all conditions for a flow.

**Response:** `200 OK` - Array of conditions

#### `DELETE /conditions/{condition_id}`
Delete a condition.

**Response:** `204 No Content`

### Sessions

#### `POST /sessions`
Create a new user session.

**Request Body:**
```json
{
  "organization_id": "uuid",
  "flow_id": "uuid",
  "session_id": "frontend-session-id",
  "user_id": "uuid",
  "anonymous_id": null,
  "current_step_id": null,
  "status": "not_started",
  "user_agent": "Mozilla/5.0...",
  "browser_info": {"browser": "Chrome", "version": "120"},
  "metadata": {}
}
```

**Response:** `201 Created`

#### `GET /sessions/{session_id}`
Get a session by database ID (UUID).

**Response:** `200 OK`

#### `GET /sessions/by-session-id/{session_id}`
Get a session by frontend session ID (string).

**Response:** `200 OK`

#### `GET /sessions/{session_id}/complete`
Get a session with all responses and step completions.

**Response:** `200 OK`

#### `PUT /sessions/{session_id}`
Update a user session.

**Request Body:**
```json
{
  "current_step_id": "uuid",
  "status": "in_progress",
  "completed_steps": 2,
  "time_spent_seconds": 120
}
```

**Response:** `200 OK`

#### `POST /sessions/responses`
Save a user's response to a question.

**Request Body:**
```json
{
  "session_id": "uuid",
  "question_id": "uuid",
  "answer": "admin",
  "is_valid": true
}
```

**Response:** `201 Created`

#### `POST /sessions/completions`
Record a step completion.

**Request Body:**
```json
{
  "session_id": "uuid",
  "step_id": "uuid",
  "status": "completed",
  "action_count": 1,
  "error_count": 0,
  "time_spent_seconds": 45,
  "metadata": {}
}
```

**Response:** `201 Created`

## Data Models (TypeScript)

```typescript
// Enums
type FlowStatus = "draft" | "published" | "archived";
type SessionStatus = "not_started" | "in_progress" | "completed" | "abandoned" | "skipped";
type StepStatus = "started" | "completed" | "skipped" | "failed";
type ConditionType = "question_answer" | "user_attribute" | "previous_step" | "custom_event" | "always" | "never";
type ConditionAction = "show" | "hide" | "skip";
type QuestionType = "single_choice" | "multiple_choice" | "text_input" | "text_area" | "rating" | "boolean";

// Flow
interface OnboardingFlow {
  id: string;
  organization_id: string;
  name: string;
  description?: string;
  slug: string;
  is_active: boolean;
  auto_start: boolean;
  enable_highlight: boolean;
  primary_color?: string;
  theme?: string;
  created_at: string;
  updated_at: string;
  created_by?: string;
}

interface OnboardingFlowCreate {
  organization_id: string;
  name: string;
  description?: string;
  slug: string;
  is_active?: boolean;
  auto_start?: boolean;
  enable_highlight?: boolean;
  primary_color?: string;
  theme?: string;
}

// Step
interface OnboardingStep {
  id: string;
  flow_id: string;
  step_key: string;
  title: string;
  description: string;  // Natural language instruction for LLM
  order_index: number;
  text_hint?: string;
  success_event?: string;
  enable_polling: boolean;
  polling_interval_ms: number;
  polling_timeout_ms: number;
  parent_step_id?: string;
  metadata: Record<string, any>;
  created_at: string;
  updated_at: string;
}

interface OnboardingStepCreate {
  flow_id: string;
  step_key: string;
  title: string;
  description: string;
  order_index: number;
  text_hint?: string;
  success_event?: string;
  enable_polling?: boolean;
  polling_interval_ms?: number;
  polling_timeout_ms?: number;
  parent_step_id?: string;
  metadata?: Record<string, any>;
}

// Question
interface QuestionOption {
  value: string;
  label: string;
}

interface OnboardingQuestion {
  id: string;
  organization_id: string;
  question_key: string;
  question_text: string;
  description?: string;
  question_type: QuestionType;
  options?: QuestionOption[];
  is_required: boolean;
  validation_rules: Record<string, any>;
  is_shared: boolean;
  metadata: Record<string, any>;
  created_at: string;
  updated_at: string;
}

// Condition
interface OnboardingCondition {
  id: string;
  flow_id: string;
  step_id: string;
  condition_type: ConditionType;
  condition_config: Record<string, any>;
  action: ConditionAction;
  priority: number;
  created_at: string;
  updated_at: string;
}

// Complete Flow (for widget)
interface OnboardingFlowComplete extends OnboardingFlow {
  steps: OnboardingStep[];
  questions: OnboardingQuestion[];
  conditions: OnboardingCondition[];
}
```

## Example Workflows

### 1. Create a New Onboarding Flow

```typescript
// Step 1: Create the flow
const flow = await fetch('/api/onboarding/flows', {
  method: 'POST',
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({
    organization_id: 'org-uuid',
    name: 'Product Tour',
    slug: 'product-tour',
    is_active: true,
    auto_start: false,
    enable_highlight: false
  })
});

const flowData = await flow.json();
const flowId = flowData.id;

// Step 2: Add steps
const steps = [
  {
    flow_id: flowId,
    step_key: 'welcome',
    title: 'Welcome',
    description: 'Show welcome message',
    order_index: 0,
    text_hint: null
  },
  {
    flow_id: flowId,
    step_key: 'browse-products',
    title: 'Browse Products',
    description: 'Click on Products in the navigation menu',
    order_index: 1,
    text_hint: 'Products'
  },
  {
    flow_id: flowId,
    step_key: 'view-details',
    title: 'View Product Details',
    description: 'Click on any product card to see details',
    order_index: 2,
    text_hint: null,
    enable_polling: true,
    polling_interval_ms: 500,
    polling_timeout_ms: 5000
  }
];

await fetch('/api/onboarding/steps/bulk', {
  method: 'POST',
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify(steps)
});

// Step 3: Create questions
const question = await fetch('/api/onboarding/questions', {
  method: 'POST',
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({
    organization_id: 'org-uuid',
    question_key: 'user-role',
    question_text: 'What is your role?',
    question_type: 'single_choice',
    options: [
      {value: 'admin', label: 'Administrator'},
      {value: 'user', label: 'Regular User'}
    ],
    is_required: true
  })
});

const questionData = await question.json();

// Step 4: Link question to flow
await fetch(`/api/onboarding/flows/${flowId}/questions/${questionData.id}?order_index=0`, {
  method: 'POST'
});
```

### 2. Widget Integration

```typescript
// Widget fetches flow on initialization
const response = await fetch(
  `/api/onboarding/organizations/${orgId}/flows/${flowSlug}`
);

if (response.ok) {
  const flowData = await response.json();

  // flowData contains:
  // - Flow configuration (auto_start, enable_highlight, etc.)
  // - All steps with natural language descriptions
  // - All questions for pre-onboarding questionnaire
  // - All conditions for branching logic

  // 1. Show questionnaire if questions exist
  if (flowData.questions.length > 0) {
    showQuestionnaire(flowData.questions);
  }

  // 2. Start onboarding flow
  startOnboarding(flowData.steps);
}
```

### 3. Track User Progress

```typescript
// Create session when user starts onboarding
const session = await fetch('/api/onboarding/sessions', {
  method: 'POST',
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({
    organization_id: 'org-uuid',
    flow_id: 'flow-uuid',
    session_id: 'frontend-session-id',
    user_id: 'user-uuid',
    status: 'in_progress'
  })
});

const sessionData = await session.json();

// Save questionnaire responses
for (const response of userResponses) {
  await fetch('/api/onboarding/sessions/responses', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      session_id: sessionData.id,
      question_id: response.question_id,
      answer: response.answer,
      is_valid: true
    })
  });
}

// Record step completion
await fetch('/api/onboarding/sessions/completions', {
  method: 'POST',
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({
    session_id: sessionData.id,
    step_id: 'step-uuid',
    status: 'completed',
    action_count: 1,
    time_spent_seconds: 45
  })
});

// Update session progress
await fetch(`/api/onboarding/sessions/${sessionData.id}`, {
  method: 'PUT',
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({
    current_step_id: 'next-step-uuid',
    completed_steps: 2,
    time_spent_seconds: 120
  })
});
```

## Integration Guide

### Platform UI Implementation

1. **Flows Management Page**
   - List all flows for organization (`GET /organizations/{org_id}/flows`)
   - Create/Edit/Delete flow modal (`POST/PUT/DELETE /flows`)
   - Toggle active status
   - Duplicate flow functionality

2. **Flow Builder Page**
   - Visual step editor with drag-and-drop reordering
   - Add/Edit/Delete steps (`POST/PUT/DELETE /steps`)
   - Reorder steps (`POST /flows/{flow_id}/steps/reorder`)
   - Preview mode

3. **Questions Library**
   - List all questions (`GET /organizations/{org_id}/questions`)
   - Create reusable questions (`POST /questions`)
   - Mark questions as shared

4. **Flow Configuration**
   - Link questions to flow
   - Set question display order
   - Configure conditions for branching
   - Set flow appearance (colors, theme)

5. **Analytics Dashboard**
   - Query session data for metrics
   - Show completion rates
   - Track user responses
   - Identify drop-off points

### Widget Updates Required

The widget needs minor updates to fetch flows from the database instead of hardcoded demos:

**Current:**
```typescript
// widget/api.py returns hardcoded demo steps
onboarding_steps: [...]
```

**New:**
```typescript
// Widget initialization
const config = await fetchWidgetConfig(clientKey);

if (config.onboarding_enabled && config.onboarding_flow_slug) {
  // Fetch complete flow from database
  const flow = await fetch(
    `/api/onboarding/organizations/${orgId}/flows/${config.onboarding_flow_slug}`
  );

  if (flow.ok) {
    const flowData = await flow.json();
    initializeOnboarding(flowData);
  }
}
```

## Migration Path

### Phase 1: Backend Setup (Complete)
- ✅ Database migration created (`supabase/migrations/20251013_onboarding_system.sql`)
- ✅ Pydantic models created (`backend/db/models/onboarding.py`)
- ✅ Repository layer created (`backend/db/repositories/onboarding.py`)
- ✅ Service layer created (`backend/onboarding/flow_service.py`)
- ✅ API endpoints created (`backend/onboarding/flow_router.py`)

### Phase 2: Platform UI (Next)
- [ ] Create flows management page
- [ ] Create flow builder with step editor
- [ ] Create questions library
- [ ] Add branching conditions UI
- [ ] Test end-to-end flow creation

### Phase 3: Widget Integration
- [ ] Update widget to fetch flows from API
- [ ] Add questionnaire display logic
- [ ] Implement condition evaluation in widget
- [ ] Test with database-driven flows

### Phase 4: Migration
- [ ] Create seed script to migrate existing demo flows to database
- [ ] Update widget API to read from database
- [ ] Remove hardcoded demo steps
- [ ] Deploy and test

## Notes

- All timestamps use PostgreSQL `TIMESTAMPTZ` (timezone-aware)
- All IDs use UUIDs for cross-system compatibility
- JSONB fields allow flexible metadata without schema changes
- Unique constraints prevent duplicates (e.g., slug per organization)
- Cascade deletes ensure referential integrity
- Indexes optimize common query patterns

## Support

For questions or issues, refer to:
- Database schema: `supabase/migrations/20251013_onboarding_system.sql`
- Backend models: `backend/db/models/onboarding.py`
- Backend repository: `backend/db/repositories/onboarding.py`
- Backend service: `backend/onboarding/flow_service.py`
- API router: `backend/onboarding/flow_router.py`
