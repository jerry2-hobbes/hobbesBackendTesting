"""
Workflow Steps for Step Functions Migration.

Each step is an independent async function that:
1. Receives a standard payload (organization_id, batch_id, config, user_id)
2. Creates its own DB session
3. Loads the batch from DB
4. Executes its work
5. Saves results to DB
6. Returns a StepResult with status and accumulated data

The Step Functions state machine orchestrates these steps, passing the
accumulated step_data between them.
"""

from evals.workflow_steps.base import StepResult, run_step_with_session

__all__ = ["StepResult", "run_step_with_session"]
