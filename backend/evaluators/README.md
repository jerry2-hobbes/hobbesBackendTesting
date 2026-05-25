# Sales Agent Evaluator

A LangFuse-based evaluation system for testing sales agent prompts with simulated conversations using Claude Sonnet 4.6 by default.

## Features

- **Dataset Selection**: Import datasets from LangFuse containing test scenarios (persona, goal, constraints)
- **Sales Agent Selection**: Load sales agents from the database with their full prompt configurations
- **Transcript Generation**: Simulate conversations using **Claude Sonnet 4.6** by default
- **Automatic Evaluation**: LangFuse evaluators configured in the UI automatically score experiment traces
- **Experiment Tracking**: Run experiments via LangFuse Experiment API with full tracing

## How It Works

1. **Select a dataset** from LangFuse containing test scenarios
2. **Select a sales agent** from the database
3. **Run experiment** via `dataset.run_experiment()`
4. **Claude Sonnet 4.6 generates transcripts** for each dataset item
5. **Traces are captured** automatically in LangFuse
6. **Evaluators score traces** (configured in LangFuse UI)
7. **View results** in LangFuse dashboard

## Running Evaluations

Use the eval API endpoints exposed by `backend/evals/router.py`:
- Create/load datasets
- Add personas
- Run experiments
- Poll scores/results
- List sales agents by organization

## Module Structure

- **langfuse_evaluator_service.py**: LangFuse API integration for datasets, prompts, and experiments
- **sync_sales_agent_loader.py**: Synchronous database loader used by eval endpoints
- **eval_db_service.py**: Shared dataset/run persistence service used by eval endpoints
- **transcript_generator.py**: Generates conversations using **Anthropic / Claude** by default with LangFuse tracing
- **custom_evaluators.py**: Custom evaluator functions using **Gemini** (for local evaluation)

## Environment Variables

Required in `.env`:
- `LANGFUSE_PUBLIC_KEY`: LangFuse public key
- `LANGFUSE_SECRET_KEY`: LangFuse secret key
- `LANGFUSE_HOST`: LangFuse host (default: https://cloud.langfuse.com)
- `ANTHROPIC_API_KEY`: Anthropic API key for transcript generation
- `GEMINI_API_KEY` or `GOOGLE_API_KEY`: Google API key for Gemini-backed evaluators
- `DATABASE_URL`: PostgreSQL connection string (for sales agent loading)

## LangFuse Dataset Format

Datasets should contain items with these input fields:
- `persona`: Description of the visitor persona
- `goal`: The visitor's objective in the conversation
- `constraints`: Any constraints on the conversation (e.g., "limited time")
- `agent_name`: (optional) Override for agent name
- `company_name`: (optional) Override for company name

## LangFuse Evaluators

**Evaluators configured in LangFuse will automatically run on experiment traces.**

When you run an experiment:
1. Each dataset item generates a transcript (Claude Sonnet 4.6 by default)
2. A trace is created in LangFuse
3. Your LangFuse evaluators (configured in the UI) automatically score the trace
4. Scores appear in the experiment results

### Setting Up LangFuse Evaluators

1. Go to LangFuse dashboard → Evals
2. Create evaluators that match your scoring criteria
3. Run experiments - evaluators will automatically score traces

### Custom Evaluators (Optional)

If you need local evaluators (not recommended - use LangFuse UI instead):

```python
from evaluators.custom_evaluators import create_llm_evaluator

# Create from LangFuse prompt
evaluator = create_llm_evaluator("my-evaluator-prompt", score_name="my_score")
```

## Transcript Model

The system uses `claude-sonnet-4-6` by default for transcript generation so offline simulations stay aligned with the live Pipecat voice pipeline.

Gemini remains in use for custom evaluators unless you change those separately.

To change the model, update `TranscriptConfig`:

```python
from evaluators.transcript_generator import TranscriptConfig

config = TranscriptConfig(
    model="claude-sonnet-4-6",  # or another supported transcript model
    max_turns=10,
    temperature=0.7,
)
```

## Testing

Run a quick test to verify everything works:

```python
# From backend/ directory
from evaluators.langfuse_evaluator_service import run_experiment, get_dataset
from evaluators.transcript_generator import create_experiment_task, TranscriptConfig

# Get dataset
dataset = get_dataset("Hobbes Sales Agent v1")

# Create task with simple prompt
task = create_experiment_task(
    "You are a helpful sales agent. Be concise and professional.",
    TranscriptConfig(model="claude-sonnet-4-6", max_turns=3)
)

# Run experiment
result = run_experiment(
    dataset_name="Hobbes Sales Agent v1",
    experiment_name="test_run",
    task_func=task,
)

# Check LangFuse dashboard for traces and scores
```
