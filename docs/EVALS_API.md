# Evaluations API Documentation

This document describes the FastAPI endpoints for the evaluation system. These endpoints provide programmatic access to LangFuse datasets, experiments, and the evaluation pipeline.

## Base URL

All endpoints are prefixed with `/api/evals`

## Authentication

Most endpoints support optional authentication. Set the environment variable `EVALS_ALLOW_UNAUTH=true` to allow unauthenticated access during development.

For authenticated requests, include a Bearer token:
```
Authorization: Bearer <your-token>
```

---

## Data Structure Overview

### Key Database Fields

The evaluation system uses the following data structure in Supabase PostgreSQL:

**eval_datasets**
- `id` (UUID): Primary key
- `prompt_name`: References the LangFuse dataset name
- `organization_id`: Organization identifier

**eval_dataset_items**
- `id` (UUID): **Uses LangFuse item ID directly as primary key** (not generated locally)
- `dataset_id`: Foreign key to eval_datasets
- `langfuse_item_id`: Stores the same LangFuse UUID for reference
- `input_vars`: JSON object with persona/goal/constraints

**eval_runs**
- `id` (UUID): Primary key
- `dataset_id`: Foreign key to eval_datasets
- `langfuse_run_id`: **Stores the dataset run UUID from LangFuse** (format: `61485c72-390a-4b6e...`)
- `config`: **Always NULL** (configuration moved to metadata)
- `metadata`: JSON object with run configuration and context
- `metrics`: **Automatically calculated by database trigger** - JSON object with aggregate scores: `{"evaluator_name": {"avg_score": 0.85, "min_score": 0.72, "max_score": 0.95, "count": 10}}`
- `status`: running | completed | failed (automatically set to 'completed' when all items are done)

**eval_run_items**
- `id` (UUID): Primary key
- `run_id`: Foreign key to eval_runs
- `dataset_item_id`: Foreign key to eval_dataset_items (uses LangFuse UUID)
- `trace_id`: LangFuse trace ID for this conversation
- `scores`: JSON object: `{"evaluator_name": {"score": 0.85, "reasoning": "..."}}`
- `output`: Full transcript text
- `status`: pending | running | completed | failed

---

## Endpoints Overview

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/langfuse/datasets` | List all LangFuse datasets |
| GET | `/langfuse/datasets/{name}` | Get dataset with items |
| GET | `/langfuse/datasets/{name}/items/{item_id}` | Get a single dataset item |
| PATCH | `/langfuse/datasets/{name}/items/{item_id}` | Update a dataset item input |
| GET | `/langfuse/prompts` | List all LangFuse prompts |
| GET | `/langfuse/evaluators` | List evaluator prompts |
| GET | `/sales-agents` | List available sales agents |
| POST | `/experiments/run` | Execute an experiment |
| POST | `/experiments/scores` | Poll for experiment scores |
| GET | `/traces/{trace_id}/scores` | Get scores for a trace |
| PATCH | `/runs/{run_id}/items/{item_id}` | Update a run item |

---

## LangFuse Datasets

### List Datasets

Get all datasets from LangFuse.

**Endpoint:** `GET /api/evals/langfuse/datasets`

**Path Parameters:** None

**Query Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| organization_id | string (UUID) | Yes | Organization ID |

**Request Body:** None

**Response Schema:**
```typescript
{
  datasets: Array<{
    id: string;           // LangFuse dataset ID
    name: string;         // Dataset name
    description: string;  // Dataset description
    metadata: object;     // Additional metadata
    created_at: string;   // ISO 8601 timestamp
  }>;
  total: number;          // Total count
}
```

**Example Response:**
```json
{
  "datasets": [
    {
      "id": "clm3...",
      "name": "sales-personas-v1",
      "description": "Test personas for sales agent evaluation",
      "metadata": {},
      "created_at": "2024-01-15T10:30:00Z"
    }
  ],
  "total": 1
}
```

**Status Codes:**
- `200 OK`: Datasets retrieved successfully
- `500 Internal Server Error`: LangFuse service error

---

### Get Dataset with Items

Get a specific dataset with all its items.

**Endpoint:** `GET /api/evals/langfuse/datasets/{name}`

**Path Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| name | string | Yes | Dataset name in LangFuse |

**Query Parameters:** None

**Request Body:** None

**Response Schema:**
```typescript
{
  id: string;              // LangFuse dataset ID
  name: string;            // Dataset name
  description: string;     // Dataset description
  metadata: object;        // Additional metadata
  items: Array<{
    id: string;            // LangFuse item ID (UUID)
    input: object;         // Item input data
    expected_output: any;  // Expected output (optional)
    metadata: object;      // Item metadata
    status?: string;       // LangFuse item status
    created_at?: string;   // ISO 8601 timestamp
    updated_at?: string;   // ISO 8601 timestamp
  }>;
  item_count: number;      // Total items in dataset
}
```

**Example Response:**
```json
{
  "id": "clm3...",
  "name": "sales-personas-v1",
  "description": "Test personas for sales agent evaluation",
  "metadata": {},
  "items": [
    {
      "id": "61485c72-390a-4b6e-8c4a-1234abcd5678",
      "input": {
        "persona": "A small business owner looking for automation",
        "goal": "Reduce manual data entry",
        "constraints": "Budget-conscious, needs ROI proof"
      },
      "expected_output": null,
      "metadata": {},
      "status": "ACTIVE",
      "created_at": "2024-01-15T10:30:00Z",
      "updated_at": "2024-01-15T10:30:00Z"
    }
  ],
  "item_count": 10
}
```

**Status Codes:**
- `200 OK`: Dataset retrieved successfully
- `404 Not Found`: Dataset does not exist
- `500 Internal Server Error`: LangFuse service error

---

### Get Dataset Item

Get a single item from a LangFuse dataset.

**Endpoint:** `GET /api/evals/langfuse/datasets/{name}/items/{item_id}`

**Path Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| name | string | Yes | Dataset name in LangFuse |
| item_id | string | Yes | LangFuse dataset item ID |

**Query Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| organization_id | string (UUID) | Yes | Organization ID |

**Request Body:** None

**Response Schema:**
```typescript
{
  id: string;              // LangFuse item ID (UUID)
  input: object;           // Item input data
  expected_output?: any;   // Expected output when present
  metadata?: object;       // Item metadata when present
  status?: string;         // LangFuse item status
  created_at?: string;     // ISO 8601 timestamp
  updated_at?: string;     // ISO 8601 timestamp
}
```

**Example Response:**
```json
{
  "id": "71234abc-490a-4c7e-9d5a-9876fedc1234",
  "input": {
    "persona": "A skeptical enterprise CTO...",
    "goal": "Understand data protection...",
    "constraints": "Needs SOC2 compliance..."
  },
  "expected_output": null,
  "metadata": {
    "category": "enterprise",
    "difficulty": "high"
  },
  "status": "ACTIVE",
  "created_at": "2024-01-15T10:30:00Z",
  "updated_at": "2024-01-15T10:30:00Z"
}
```

**Status Codes:**
- `200 OK`: Item retrieved successfully
- `404 Not Found`: Dataset or item does not exist
- `500 Internal Server Error`: LangFuse service error

---

### Update Dataset Item

Update the `input` payload for an existing LangFuse dataset item and mirror the change into the local eval tables.

**Endpoint:** `PATCH /api/evals/langfuse/datasets/{name}/items/{item_id}`

**Path Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| name | string | Yes | Dataset name in LangFuse |
| item_id | string | Yes | LangFuse dataset item ID |

**Query Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| organization_id | string (UUID) | Yes | Organization ID |

**Request Body Schema:**
```typescript
{
  input: object;           // Required: replacement input payload
}
```

**Request Body Example:**
```json
{
  "input": {
    "persona": "A skeptical enterprise CTO evaluating security features",
    "goal": "Validate SOC2 and vendor lock-in answers",
    "constraints": "Needs concrete compliance details"
  }
}
```

**Response Schema:**
```typescript
{
  id: string;              // LangFuse item ID (UUID)
  input: object;           // Updated item input data
  expected_output?: any;   // Expected output when present
  metadata?: object;       // Item metadata when present
  status?: string;         // LangFuse item status
  created_at?: string;     // ISO 8601 timestamp
  updated_at?: string;     // ISO 8601 timestamp
}
```

**Example Response:**
```json
{
  "id": "71234abc-490a-4c7e-9d5a-9876fedc1234",
  "input": {
    "persona": "A skeptical enterprise CTO evaluating security features",
    "goal": "Validate SOC2 and vendor lock-in answers",
    "constraints": "Needs concrete compliance details"
  },
  "expected_output": null,
  "metadata": {
    "category": "enterprise",
    "difficulty": "high"
  },
  "status": "ACTIVE",
  "created_at": "2024-01-15T10:30:00Z",
  "updated_at": "2024-01-16T09:45:00Z"
}
```

**Status Codes:**
- `200 OK`: Item updated successfully
- `404 Not Found`: Dataset or item does not exist
- `503 Service Unavailable`: LangFuse client unavailable
- `500 Internal Server Error`: LangFuse or database sync error

---

## LangFuse Prompts

### List All Prompts

Get all prompts from LangFuse.

**Endpoint:** `GET /api/evals/langfuse/prompts`

**Path Parameters:** None

**Query Parameters:** None

**Request Body:** None

**Response Schema:**
```typescript
{
  prompts: Array<{
    name: string;         // Prompt name
    type: string;         // Prompt type (text/chat)
    labels: string[];     // Associated labels
    created_at: string;   // ISO 8601 timestamp
  }>;
  total: number;          // Total count
}
```

**Example Response:**
```json
{
  "prompts": [
    {
      "name": "sales-agent-system",
      "type": "text",
      "labels": ["production"],
      "created_at": "2024-01-10T08:00:00Z"
    }
  ],
  "total": 5
}
```

**Status Codes:**
- `200 OK`: Prompts retrieved successfully
- `500 Internal Server Error`: LangFuse service error

---

### List Evaluator Prompts

Get only prompts configured as evaluators (have "evaluator" label).

**Endpoint:** `GET /api/evals/langfuse/evaluators`

**Path Parameters:** None

**Query Parameters:** None

**Request Body:** None

**Response Schema:**
```typescript
{
  prompts: Array<{
    name: string;         // Evaluator prompt name
    type: string;         // Prompt type (text/chat)
    labels: string[];     // Associated labels (includes "evaluator")
    created_at: string;   // ISO 8601 timestamp
  }>;
  total: number;          // Total count
}
```

**Example Response:**
```json
{
  "prompts": [
    {
      "name": "objection-handling-evaluator",
      "type": "text",
      "labels": ["evaluator", "production"],
      "created_at": "2024-01-12T14:00:00Z"
    },
    {
      "name": "conversation-quality-judge",
      "type": "text", 
      "labels": ["evaluator"],
      "created_at": "2024-01-13T09:30:00Z"
    }
  ],
  "total": 2
}
```

**Status Codes:**
- `200 OK`: Evaluator prompts retrieved successfully
- `500 Internal Server Error`: LangFuse service error

---

## Sales Agents

### List Sales Agents

Get all available sales agents for evaluation from the database.

**Endpoint:** `GET /api/evals/sales-agents`

**Path Parameters:** None

**Query Parameters:**
| Name | Type | Required | Default | Description |
|------|------|----------|---------|-------------|
| organization_id | string (UUID) | No | All orgs | Filter by organization |
| is_active | boolean | No | All | Filter by active status |

**Request Body:** None

**Response Schema:**
```typescript
{
  agents: Array<{
    id: string;              // Sales agent UUID
    name: string;            // Internal name (e.g., "hobbes_agent")
    agent_name: string;      // Display name (e.g., "Hobbes")
    company_name: string;    // Company name
    organization_id: string; // Organization UUID
    description: string;     // Agent description
    is_active: boolean;      // Whether agent is active
    created_at?: string;     // ISO 8601 timestamp
    updated_at?: string;     // ISO 8601 timestamp
  }>;
  total: number;             // Total count
}
```

**Example Response:**
```json
{
  "agents": [
    {
      "id": "aaca0efd-d49a-4179-887e-89d2d7853096",
      "name": "hobbes_agent",
      "agent_name": "Hobbes",
      "company_name": "Hobbes AI",
      "organization_id": "550e8400-e29b-41d4-a716-446655440000",
      "description": "Main sales agent for Hobbes platform",
      "is_active": true,
      "created_at": "2024-01-10T10:00:00Z",
      "updated_at": "2024-01-15T14:30:00Z"
    }
  ],
  "total": 1
}
```

**Status Codes:**
- `200 OK`: Agents retrieved successfully
- `500 Internal Server Error`: Database error

---

## Experiments

### Run Experiment

Execute an experiment on a LangFuse dataset. This is a synchronous operation that may take several minutes depending on the dataset size and configuration.

**Endpoint:** `POST /api/evals/experiments/run`

**Path Parameters:** None

**Query Parameters:** None

**Request Body Schema:**
```typescript
{
  dataset_name: string;       // Required: LangFuse dataset name
  experiment_name: string;    // Required: Name for this experiment
  sales_agent_id: string;     // Required: UUID of sales agent
  use_single_shot?: boolean;  // Optional: Use single-shot mode (default: false)
  max_turns?: number;         // Optional: Max conversation turns (default: 18, range: 5-50)
  max_concurrency?: number;   // Optional: Parallel executions (default: 2, range: 1-10)
  metadata?: object;          // Optional: Additional metadata
}
```

**Request Body Example:**
```json
{
  "dataset_name": "sales-personas-v1",
  "experiment_name": "objection-handling-test",
  "sales_agent_id": "aaca0efd-d49a-4179-887e-89d2d7853096",
  "use_single_shot": false,
  "max_turns": 18,
  "max_concurrency": 2,
  "metadata": {
    "version": "1.0",
    "notes": "Testing new prompt with improved objection handling"
  }
}
```

**Request Parameters Details:**

| Field | Type | Required | Default | Valid Range | Description |
|-------|------|----------|---------|-------------|-------------|
| dataset_name | string | **Yes** | - | - | LangFuse dataset name to evaluate |
| experiment_name | string | **Yes** | - | - | Unique name for this experiment run |
| sales_agent_id | string (UUID) | **Yes** | - | - | ID of the sales agent configuration |
| use_single_shot | boolean | No | false | true/false | **true**: Single AI response (fast, ~5s/item)<br>**false**: Full multi-turn conversation (realistic, ~30s/item) |
| max_turns | integer | No | 18 | 5-50 | Maximum conversation turns in multi-turn mode |
| max_concurrency | integer | No | 2 | 1-10 | Number of parallel conversation executions |
| metadata | object | No | {} | - | Custom metadata for tracking and analysis |

**Response Schema:**
```typescript
{
  success: boolean;           // Whether experiment completed
  run_name: string;           // Generated run name (format: {experiment_name}_{YYYYMMDD}_{HHMMSS})
  dataset_name: string;       // Dataset name used
  experiment_name: string;    // Experiment name
  dataset_run_id: string;     // LangFuse dataset run UUID (e.g., "61485c72-390a-4b6e...")
  trace_ids: string[];        // Array of LangFuse trace IDs
  item_results: Array<{
    trace_id: string;         // LangFuse trace ID
    input: object;            // Input persona/goal/constraints
    output: string;           // Full transcript
    scores: object;           // Immediate scores (if available)
  }>;
  aggregate_scores: object;   // Aggregate metrics across all items
}
```

**Example Response:**
```json
{
  "success": true,
  "run_name": "objection-handling-test_20240115_143022",
  "dataset_name": "sales-personas-v1",
  "experiment_name": "objection-handling-test",
  "dataset_run_id": "61485c72-390a-4b6e-8c4a-1234abcd5678",
  "trace_ids": [
    "trace-abc123",
    "trace-def456",
    "trace-ghi789"
  ],
  "item_results": [
    {
      "trace_id": "trace-abc123",
      "input": {
        "persona": "A small business owner looking for automation",
        "goal": "Reduce manual data entry",
        "constraints": "Budget-conscious, needs ROI proof"
      },
      "output": "User: Hi, I'm looking for a solution to reduce manual data entry.\n\nAgent: Hello! I'd be happy to help you find the right automation solution...\n\n[Full conversation transcript]",
      "scores": {
        "objection_handling": {
          "score": 0.85,
          "reasoning": "Agent effectively addressed budget concerns with ROI examples"
        }
      }
    }
  ],
  "aggregate_scores": {}
}
```

**Status Codes:**
- `200 OK`: Experiment completed successfully
- `400 Bad Request`: Invalid parameters (e.g., max_turns out of range)
- `404 Not Found`: Dataset or sales agent not found
- `500 Internal Server Error`: Experiment execution failed

**Notes:**
- **Single-Shot Mode**: Fast but not realistic. Agent responds once per persona.
- **Multi-Turn Mode**: Simulates real conversation with back-and-forth exchanges.
- **Scoring**: LangFuse evaluators run asynchronously. Use `/experiments/scores` to poll.
- **Database Storage**: Creates records in `eval_runs` and `eval_run_items` tables.
- **LangFuse Run ID**: The `dataset_run_id` field contains the LangFuse dataset run UUID, stored in `eval_runs.langfuse_run_id`.

---

### Poll for Experiment Scores

Poll for scores after an experiment completes. LangFuse evaluators run asynchronously after traces are created.

**Endpoint:** `POST /api/evals/experiments/scores`

**Path Parameters:** None

**Query Parameters:** None

**Request Body Schema:**
```typescript
{
  dataset_name: string;       // Required: Dataset name from experiment
  run_name: string;           // Required: Run name from experiment response
  expected_items?: number;    // Optional: Expected item count (default: 0 = any)
  max_wait_seconds?: number;  // Optional: Max poll time (default: 60, range: 10-300)
  poll_interval?: number;     // Optional: Seconds between polls (default: 5, range: 1-30)
}
```

**Request Body Example:**
```json
{
  "dataset_name": "sales-personas-v1",
  "run_name": "objection-handling-test_20240115_143022",
  "expected_items": 10,
  "max_wait_seconds": 120,
  "poll_interval": 5
}
```

**Request Parameters Details:**

| Field | Type | Required | Default | Valid Range | Description |
|-------|------|----------|---------|-------------|-------------|
| dataset_name | string | **Yes** | - | - | Dataset name from experiment |
| run_name | string | **Yes** | - | - | Run name from experiment response |
| expected_items | integer | No | 0 | 0+ | Expected number of items (0 = accept any count) |
| max_wait_seconds | integer | No | 60 | 10-300 | Maximum time to wait for all scores |
| poll_interval | integer | No | 5 | 1-30 | Seconds to wait between polling attempts |

**Response Schema:**
```typescript
{
  items: Array<{
    trace_id: string;         // LangFuse trace ID
    input: object;            // Input persona data
    output: string;           // Full transcript
    scores: {                 // Nested scores by evaluator
      [evaluator_name: string]: {
        score: number;        // Numeric score (0-1 typical)
        reasoning: string;    // Human-readable explanation
      }
    }
  }>;
  all_scored: boolean;        // Whether all items have scores
  total: number;              // Total items retrieved
}
```

**Example Response:**
```json
{
  "items": [
    {
      "trace_id": "trace-abc123",
      "input": {
        "persona": "A small business owner...",
        "goal": "Reduce manual data entry",
        "constraints": "Budget-conscious"
      },
      "output": "User: Hi...\n\nAgent: Hello!...",
      "scores": {
        "objection_handling": {
          "score": 0.85,
          "reasoning": "Agent effectively addressed budget concerns with specific ROI examples"
        },
        "conversation_quality": {
          "score": 0.92,
          "reasoning": "Natural conversation flow with good empathy and engagement"
        },
        "closing_effectiveness": {
          "score": 0.78,
          "reasoning": "Clear next steps provided, though could be more assertive"
        }
      }
    }
  ],
  "all_scored": true,
  "total": 10
}
```

**Status Codes:**
- `200 OK`: Scores retrieved (may be partial if `all_scored: false`)
- `400 Bad Request`: Invalid parameters
- `404 Not Found`: Dataset or run not found
- `408 Request Timeout`: Max wait time exceeded without all scores
- `500 Internal Server Error`: LangFuse service error

**Notes:**
- **Polling Strategy**: The endpoint polls LangFuse every `poll_interval` seconds until all items have scores or `max_wait_seconds` is reached.
- **Partial Results**: If not all items are scored within the timeout, returns partial results with `all_scored: false`.
- **Score Format**: Each evaluator's scores are nested under the evaluator name with `score` and `reasoning` fields.
- **Database Update**: Scores are automatically persisted to `eval_run_items.scores` and aggregate metrics to `eval_runs.metrics`.

---

## Traces

### Get Trace Scores

Get all scores for a specific LangFuse trace.

**Endpoint:** `GET /api/evals/traces/{trace_id}/scores`

**Path Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| trace_id | string | Yes | LangFuse trace ID |

**Query Parameters:** None

**Request Body:** None

**Response Schema:**
```typescript
{
  trace_id: string;           // LangFuse trace ID
  scores: Array<{
    name: string;             // Evaluator/score name
    value: number;            // Numeric score value
    comment: string;          // Reasoning/explanation
    source: string;           // Score source (e.g., "evaluator")
    created_at: string;       // ISO 8601 timestamp
  }>;
  total: number;              // Total number of scores
}
```

**Example Response:**
```json
{
  "trace_id": "trace-abc123",
  "scores": [
    {
      "name": "objection_handling",
      "value": 0.85,
      "comment": "Agent effectively addressed budget concerns with specific ROI examples and case studies",
      "source": "evaluator",
      "created_at": "2024-01-15T14:35:00Z"
    },
    {
      "name": "conversation_quality",
      "value": 0.92,
      "comment": "Natural conversation flow with excellent empathy and engagement",
      "source": "evaluator",
      "created_at": "2024-01-15T14:35:15Z"
    }
  ],
  "total": 2
}
```

**Status Codes:**
- `200 OK`: Scores retrieved successfully
- `404 Not Found`: Trace does not exist
- `500 Internal Server Error`: LangFuse service error

**Notes:**
- Returns all scores associated with a trace from LangFuse
- Scores may be from multiple evaluators
- Each score includes timestamp showing when it was created

---

## Run Items

### Update Run Item

Update a run item with scores, output, trace ID, or status. Used to store evaluation results in the database.

**Endpoint:** `PATCH /api/evals/runs/{run_id}/items/{item_id}`

**Path Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| run_id | string (UUID) | Yes | Evaluation run ID |
| item_id | string (UUID) | Yes | Evaluation run item ID |

**Query Parameters:** None

**Request Body Schema:**
```typescript
{
  scores?: {                  // Optional: Nested scores by evaluator
    [evaluator_name: string]: {
      score: number;          // Numeric score (typically 0-1)
      reasoning: string;      // Human-readable explanation
    }
  };
  output?: string;            // Optional: Generated output/transcript
  trace_id?: string;          // Optional: LangFuse trace ID
  status?: string;            // Optional: Item status
  error?: string;             // Optional: Error message if failed
}
```

**Request Body Example:**
```json
{
  "scores": {
    "objection_handling": {
      "score": 0.85,
      "reasoning": "Agent effectively addressed budget concerns with ROI examples"
    },
    "conversation_quality": {
      "score": 0.92,
      "reasoning": "Natural flow, good engagement, empathetic responses"
    },
    "closing_effectiveness": {
      "score": 0.78,
      "reasoning": "Clear next steps but could be more assertive"
    }
  },
  "output": "User: Hi, I'm looking for a way to reduce manual data entry.\n\nAgent: Hello! I'd be happy to help...\n\n[Full conversation transcript]",
  "trace_id": "trace-abc123",
  "status": "completed"
}
```

**Request Parameters Details:**

| Field | Type | Required | Valid Values | Description |
|-------|------|----------|--------------|-------------|
| scores | object | No | - | Nested object with evaluator scores. Format: `{evaluator_name: {score, reasoning}}` |
| output | string | No | - | Full transcript or generated output text |
| trace_id | string | No | - | LangFuse trace ID for linking to observability platform |
| status | string | No | pending, running, completed, failed | Current status of the evaluation item |
| error | string | No | - | Error message if status is "failed" |

**Response Schema:**
Returns the complete updated `EvalRunItemResponse` object:

```typescript
{
  id: string;                 // Run item UUID
  run_id: string;             // Parent run UUID
  dataset_item_id: string;    // Dataset item UUID (LangFuse item ID)
  trace_id: string;           // LangFuse trace ID
  input_vars: object;         // Input variables (persona/goal/constraints)
  output: string;             // Generated output/transcript
  scores: object;             // Nested scores by evaluator
  status: string;             // Item status
  error: string;              // Error message (if any)
  started_at: string;         // ISO 8601 timestamp
  completed_at: string;       // ISO 8601 timestamp
  created_at: string;         // ISO 8601 timestamp
}
```

**Example Response:**
```json
{
  "id": "81234abc-590a-4d7e-ae6a-8765dcba4321",
  "run_id": "71234abc-490a-4c7e-9d5a-9876fedc1234",
  "dataset_item_id": "61485c72-390a-4b6e-8c4a-1234abcd5678",
  "trace_id": "trace-abc123",
  "input_vars": {
    "persona": "A small business owner looking for automation",
    "goal": "Reduce manual data entry",
    "constraints": "Budget-conscious, needs ROI proof"
  },
  "output": "User: Hi...\n\nAgent: Hello!...",
  "scores": {
    "objection_handling": {
      "score": 0.85,
      "reasoning": "Agent effectively addressed budget concerns with ROI examples"
    },
    "conversation_quality": {
      "score": 0.92,
      "reasoning": "Natural flow, good engagement"
    }
  },
  "status": "completed",
  "error": null,
  "started_at": "2024-01-15T14:30:00Z",
  "completed_at": "2024-01-15T14:31:45Z",
  "created_at": "2024-01-15T14:30:00Z"
}
```

**Status Codes:**
- `200 OK`: Run item updated successfully
- `400 Bad Request`: Invalid request body
- `404 Not Found`: Run or item not found
- `500 Internal Server Error`: Database error

**Notes:**
- **Partial Updates**: All fields are optional; only provided fields are updated
- **Score Format**: Must follow the nested structure `{evaluator_name: {score, reasoning}}`
- **Trace Linking**: The `trace_id` links to LangFuse for detailed observability
- **Status Tracking**: Use status updates to track evaluation progress
- **Automatic Metrics**: When updating scores, the parent run's `metrics` field is automatically updated with average scores per evaluator

---

## Database-Backed Endpoints

These endpoints work with the local Supabase PostgreSQL database for persistence and management of evaluation data.

### List Datasets (DB)

List all datasets stored in the database.

**Endpoint:** `GET /api/evals/datasets`

**Query Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| organization_id | string (UUID) | No | Filter by organization |

### Create Dataset (DB)

Create a new dataset record in the database.

**Endpoint:** `POST /api/evals/datasets`

**Request Body:**
```json
{
  "name": "dataset-name",
  "prompt_name": "langfuse-dataset-name",
  "organization_id": "550e8400-e29b-41d4-a716-446655440000"
}
```

### Get Dataset (DB)

Get a specific dataset by ID.

**Endpoint:** `GET /api/evals/datasets/{dataset_id}`

**Path Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| dataset_id | string (UUID) | Yes | Dataset ID |

### List Runs (DB)

List all evaluation runs, optionally filtered by dataset.

**Endpoint:** `GET /api/evals/runs`

**Query Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| dataset_id | string (UUID) | No | Filter by dataset |
| organization_id | string (UUID) | No | Filter by organization |
| status | string | No | Filter by status (running/completed/failed) |

### Create Run (DB)

Create a new evaluation run record.

**Endpoint:** `POST /api/evals/runs`

**Request Body:**
```json
{
  "dataset_id": "71234abc-490a-4c7e-9d5a-9876fedc1234",
  "prompt_name": "experiment",
  "prompt_version": "latest",
  "organization_id": "550e8400-e29b-41d4-a716-446655440000",
  "metadata": {
    "experiment_name": "test-run",
    "sales_agent_id": "aaca0efd-d49a-4179-887e-89d2d7853096"
  }
}
```

**Note:** The `config` field is **always NULL** and not stored. Configuration details should be placed in `metadata`.

### Get Run (DB)

Get a specific evaluation run by ID.

**Endpoint:** `GET /api/evals/runs/{run_id}`

**Path Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| run_id | string (UUID) | Yes | Run ID |

**Response includes:**
- Run details
- Aggregate metrics in `metrics` field: `{"evaluator_name": {"avg_score": 0.85}}`
- LangFuse dataset run UUID in `langfuse_run_id` field
- Status and timestamps

### Execute Run (DB)

Execute an evaluation run (triggers evaluation pipeline).

**Endpoint:** `POST /api/evals/runs/{run_id}/execute`

**Path Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| run_id | string (UUID) | Yes | Run ID to execute |

### Sync Run to LangFuse

Synchronize run data to LangFuse platform.

**Endpoint:** `POST /api/evals/runs/{run_id}/sync`

**Path Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| run_id | string (UUID) | Yes | Run ID to sync |

### List Run Items (DB)

List all items for a specific run.

**Endpoint:** `GET /api/evals/runs/{run_id}/items`

**Path Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| run_id | string (UUID) | Yes | Run ID |

**Query Parameters:**
| Name | Type | Required | Description |
|------|------|----------|-------------|
| status | string | No | Filter by status (pending/running/completed/failed) |

---

## Data Format Specifications

### Score Format

Individual item scores are stored in a nested JSON format in the `eval_run_items.scores` field:

```json
{
  "evaluator_name": {
    "score": 0.85,
    "reasoning": "Detailed explanation of the score with specific examples from the conversation..."
  },
  "another_evaluator": {
    "score": 0.72,
    "reasoning": "Assessment of performance with constructive feedback..."
  }
}
```

**Structure:**
- **Outer Key**: Evaluator/metric name (e.g., "objection_handling", "conversation_quality")
- **Inner Object**:
  - `score` (number): Numeric score, typically 0-1 range (0 = poor, 1 = excellent)
  - `reasoning` (string): Human-readable explanation of the score

**Benefits:**
- Multiple evaluators can score the same item
- Each score includes context via reasoning
- Easy to aggregate across multiple items
- Structured format for programmatic analysis

### Metrics Format

Aggregate run metrics are **automatically calculated by database trigger** and stored in the `eval_runs.metrics` field:

```json
{
  "objection_handling": {
    "avg_score": 0.843,
    "min_score": 0.72,
    "max_score": 0.95,
    "count": 10
  },
  "conversation_quality": {
    "avg_score": 0.887,
    "min_score": 0.80,
    "max_score": 0.98,
    "count": 10
  },
  "closing_effectiveness": {
    "avg_score": 0.765,
    "min_score": 0.65,
    "max_score": 0.88,
    "count": 10
  }
}
```

**Structure:**
- **Outer Key**: Evaluator/metric name (same as in individual scores)
- **Inner Object**:
  - `avg_score` (number): Average score across all items in the run (rounded to 3 decimals)
  - `min_score` (number): Minimum score across all items (rounded to 3 decimals)
  - `max_score` (number): Maximum score across all items (rounded to 3 decimals)
  - `count` (number): Number of items scored by this evaluator

**Automatic Calculation:**
- âœ… **Calculated by PostgreSQL trigger** - Updates automatically when any item scores change
- âœ… **Real-time** - Metrics update immediately within the same transaction (<1ms)
- âœ… **Always accurate** - Cannot become stale or out-of-sync
- âœ… **No application code needed** - Works with any client (API, Streamlit, SQL, etc.)

**Example Usage:**
```python
# Get run with metrics
run = get_run(run_id)

# Access aggregate performance
for evaluator, metrics in run["metrics"].items():
    print(f"{evaluator}:")
    print(f"  Average: {metrics['avg_score']:.3f}")
    print(f"  Range: {metrics['min_score']:.3f} - {metrics['max_score']:.3f}")
    print(f"  Count: {metrics['count']} items")

# Output:
# objection_handling:
#   Average: 0.843
#   Range: 0.720 - 0.950
#   Count: 10 items
# conversation_quality:
#   Average: 0.887
#   Range: 0.800 - 0.980
#   Count: 10 items
```

**Technical Details:**
- Trigger function: `recalculate_eval_run_metrics()`
- Fires on: `AFTER UPDATE OF scores ON eval_run_items`
- Also fires on: `AFTER UPDATE OF status` when status becomes 'completed'
- Migration: `20260213000000_add_metrics_auto_calculation_trigger.sql`

---

## Error Responses

All endpoints return standard HTTP error codes:

| Code | Description |
|------|-------------|
| 400 | Bad Request - Invalid parameters |
| 401 | Unauthorized - Authentication required |
| 404 | Not Found - Resource doesn't exist |
| 500 | Internal Server Error |

Error response format:
```json
{
  "detail": "Error message describing what went wrong"
}
```

---

## Custom Evaluator Management Endpoints

These endpoints allow creating, managing, and testing **custom LLM-as-a-Judge evaluators** that are auto-generated from plain-English descriptions using Gemini.

**Base URL:** `/api/evals/evaluators`

### Endpoints Overview

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/` | Create a custom evaluator from a description |
| GET | `/` | List evaluators (custom + Langfuse) for an org |
| GET | `/{evaluator_id}` | Get evaluator detail with active template |
| PATCH | `/{evaluator_id}` | Update evaluator (description triggers rebuild) |
| DELETE | `/{evaluator_id}` | Soft-delete (archive) a custom evaluator |
| POST | `/sync-langfuse` | Sync Langfuse evaluators into local registry |
| POST | `/{evaluator_id}/test` | Test-run evaluator against a sample transcript |

---

### Create Custom Evaluator

Create a new custom LLM-as-a-Judge evaluator. The builder agent converts a plain-English description into structured evaluation criteria.

**Endpoint:** `POST /api/evals/evaluators/`

**Request Body:**
```json
{
  "organization_id": "550e8400-e29b-41d4-a716-446655440000",
  "description": "Evaluate how well the agent handles pricing objections and communicates value",
  "name": null,
  "score_type": "NUMERIC",
  "min_value": 0,
  "max_value": 100,
  "scope": "traces",
  "model": "gemini-2.5-flash",
  "temperature": 0.0,
  "weight": 1.0,
  "sync_to_langfuse": true,
  "dry_run": false
}
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `organization_id` | string | Yes | Organization UUID |
| `description` | string | Yes | Plain-English evaluator description (min 10 chars) |
| `name` | string | No | Override AI-suggested name |
| `score_type` | string | No | `NUMERIC`, `BOOLEAN`, or `CATEGORICAL` (default: `NUMERIC`) |
| `scope` | string | No | `traces`, `dataset`, or `both` (default: `traces`) |
| `model` | string | No | Gemini model for the judge (default: `gemini-2.5-flash`) |
| `sync_to_langfuse` | bool | No | Create a Langfuse score config (default: `true`) |
| `dry_run` | bool | No | Return preview without persisting (default: `false`) |

**Response (201):**
```json
{
  "registry": { "id": "...", "name": "...", "slug": "...", "evaluator_type": "custom", ... },
  "template": { "id": "...", "name": "...", "version": 1, "judge_prompt": "...", ... },
  "builder_output": {
    "suggested_name": "Pricing Objection Handling",
    "suggested_slug": "pricing_objection_handling",
    "suggested_description": "Evaluates how effectively the agent handles pricing objections...",
    "criteria_section": "Full evaluation criteria text...",
    "scoring_guidance": "Rubric guidance...",
    "key_checkpoints": ["Acknowledges concern", "Provides ROI", ...]
  },
  "dry_run": false
}
```

---

### List Evaluators

List all evaluators visible to an organisation (custom + global Langfuse).

**Endpoint:** `GET /api/evals/evaluators/`

**Query Parameters:**

| Param | Type | Required | Description |
|-------|------|----------|-------------|
| `organization_id` | string | Yes | Organisation UUID |
| `include_archived` | bool | No | Include archived evaluators (default: `false`) |
| `evaluator_type` | string | No | Filter: `langfuse`, `custom`, or omit for all |
| `limit` | int | No | Max results, 1-500 (default: `100`) |
| `offset` | int | No | Skip N results (default: `0`) |

**Response (200):**
```json
{
  "evaluators": [ { "id": "...", "name": "...", "evaluator_type": "custom", ... } ],
  "total": 12,
  "custom_count": 5,
  "langfuse_count": 7
}
```

---

### Get Evaluator Detail

Get evaluator details including the currently active template (for custom type).

**Endpoint:** `GET /api/evals/evaluators/{evaluator_id}`

**Response (200):**
```json
{
  "registry": { "id": "...", "name": "...", "evaluator_type": "custom", "template_id": "...", ... },
  "template": { "id": "...", "version": 3, "judge_prompt": "...", "scoring_rubric": "...", ... }
}
```

---

### Update Evaluator

Update a custom evaluator. If `description` is provided, the builder agent re-runs and creates a new template version (the old version is preserved in history).

**Endpoint:** `PATCH /api/evals/evaluators/{evaluator_id}?organization_id=...`

**Request Body:**
```json
{
  "name": "Updated Name",
  "description": "New description triggers template rebuild",
  "is_active": true,
  "weight": 2.0,
  "model": "gemini-2.5-flash",
  "temperature": 0.1
}
```

All fields are optional. Only `description` triggers a full rebuild.

---

### Archive (Soft-Delete) Evaluator

**Endpoint:** `DELETE /api/evals/evaluators/{evaluator_id}?organization_id=...`

**Response:** `204 No Content`

Only custom evaluators can be archived. Langfuse-hosted evaluators are managed via sync.

---

### Sync Langfuse Evaluators

Fetch all evaluator names from the Langfuse account and upsert them into the local registry as global evaluators. Deactivates any Langfuse evaluators no longer present upstream.

**Endpoint:** `POST /api/evals/evaluators/sync-langfuse`

**Request Body:**
```json
{
  "organization_id": "550e8400-e29b-41d4-a716-446655440000"
}
```

**Response (200):**
```json
{
  "synced": 7,
  "new": 2,
  "deactivated": 1,
  "evaluator_names": ["clarity", "empathy", "goal_completion", ...]
}
```

---

### Test Evaluator

Run an evaluator against a sample transcript. No scores are persisted — useful for previewing how an evaluator scores.

**Endpoint:** `POST /api/evals/evaluators/{evaluator_id}/test`

**Request Body:**
```json
{
  "transcript": "Agent: Hi there! ... Prospect: Sounds great, let's proceed."
}
```

**Response (200):**
```json
{
  "score": 85.0,
  "reasoning": "The agent demonstrated strong objection handling...",
  "latency_ms": 8720
}
```

---

### Database Tables

Two new tables support this feature:

**`evaluator_templates`** — LLM-as-a-Judge prompt templates with automatic version history.
- Composite unique constraint: `(organization_id, name, version)`
- Only one version per `(org, name)` is `is_active = true` at a time

**`evaluator_registry`** — Single catalogue of ALL evaluators (Langfuse + custom) per org.
- `evaluator_type`: `langfuse` (synced) or `custom` (user-created)
- `organization_id IS NULL` for global (Langfuse-hosted) evaluators
- Soft-delete via `is_archived` flag

Migration: `supabase/migrations/20260228000000_create_evaluator_tables.sql`

---


## Interactive API Documentation

Access auto-generated API documentation:

- **Swagger UI**: http://localhost:8000/docs - Interactive API explorer with test interface
- **ReDoc**: http://localhost:8000/redoc - Clean, organized documentation for reference  
- **OpenAPI Schema**: http://localhost:8000/openapi.json - Machine-readable specification

### Authentication

To test authenticated endpoints in Swagger UI:

1. Click the "Authorize" button (lock icon) at the top
2. Enter your Bearer token: Bearer <your-token>
3. Click "Authorize" to apply to all requests

For development, set EVALS_ALLOW_UNAUTH=true to allow unauthenticated access.
