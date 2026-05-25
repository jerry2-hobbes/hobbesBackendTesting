"""
LangFuse Evaluation System for Sales Agent Prompts.

This module provides tools to:
- Fetch datasets from LangFuse containing persona, goal, and constraint variables
- Run experiments using the sales_agent prompt with agent configs from the database
- Generate transcripts via LLM simulation
- Score transcripts using existing LangFuse evaluators
"""

from .langfuse_evaluator_service import (
    list_datasets,
    get_dataset,
    list_prompts,
    get_evaluator_prompts,
    run_experiment,
    get_experiment_results,
)
from .transcript_generator import generate_transcript

__all__ = [
    "list_datasets",
    "get_dataset",
    "list_prompts",
    "get_evaluator_prompts",
    "run_experiment",
    "get_experiment_results",
    "generate_transcript",
]
