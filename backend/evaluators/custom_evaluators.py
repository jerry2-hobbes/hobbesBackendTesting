"""
Custom Evaluators for Sales Agent Experiments.

Provides evaluator functions that:
- Fetch evaluator prompts from LangFuse
- Use Gemini LLM to score transcripts
- Return Evaluation objects compatible with the LangFuse experiment runner

Note: LangFuse evaluators configured in the UI will automatically run
when experiments create traces. This module is for creating custom
evaluator functions when needed.
"""

import os
import json
import logging
from typing import Any, Optional, Callable
from dataclasses import dataclass

from evaluators.persona_formatter import format_persona_fields

logger = logging.getLogger(__name__)


@dataclass
class EvaluatorConfig:
    """Configuration for evaluators."""
    model: str = "gemini-2.5-flash"  # Use Gemini for evaluation
    temperature: float = 0.0
    label: str = "production"


def _get_gemini_client():
    """Get Gemini client for evaluation."""
    try:
        import google.generativeai as genai
        
        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not api_key:
            logger.error("GEMINI_API_KEY or GOOGLE_API_KEY not set")
            return None
        
        genai.configure(api_key=api_key)
        return genai
    except Exception as e:
        logger.error(f"Failed to initialize Gemini client: {e}")
        return None


def create_llm_evaluator(
    evaluator_prompt_name: str,
    score_name: str = None,
    config: EvaluatorConfig = None,
) -> Callable:
    """
    Create an evaluator function from a LangFuse evaluator prompt.
    
    The evaluator prompt should be a chat prompt that accepts:
    - {{transcript}}: The conversation transcript to evaluate
    - {{persona}}: The visitor persona (optional)
    - {{goal}}: The visitor's goal (optional)
    - {{constraint}}: The constraint (optional)
    
    The prompt should instruct the LLM to output a JSON with:
    - score: A numeric score (0-1 or configurable range)
    - reasoning: Explanation for the score
    
    Args:
        evaluator_prompt_name: Name of the evaluator prompt in LangFuse
        score_name: Name for the score (defaults to prompt name)
        config: Evaluator configuration
        
    Returns:
        Evaluator function compatible with LangFuse experiment runner
    """
    if config is None:
        config = EvaluatorConfig()
    
    if score_name is None:
        score_name = evaluator_prompt_name.replace("-", "_").replace(" ", "_")
    
    def evaluator(*, input, output, expected_output=None, metadata=None, **kwargs):
        """Evaluator function for LangFuse experiment runner."""
        from langfuse import Evaluation
        from evaluators.langfuse_evaluator_service import get_prompt
        
        try:
            # Get the evaluator prompt from LangFuse
            prompt = get_prompt(evaluator_prompt_name, label=config.label)
            
            if not prompt:
                logger.warning(f"Evaluator prompt '{evaluator_prompt_name}' not found")
                return Evaluation(
                    name=score_name,
                    value=None,
                    comment=f"Evaluator prompt '{evaluator_prompt_name}' not found"
                )
            
            # Compile the prompt with variables
            variables = {
                "transcript": output or "",
            }

            # Add optional variables if available (handles structured + legacy persona shapes)
            if isinstance(input, dict):
                _persona_fields = format_persona_fields(
                    input,
                    persona_default="",
                    goal_default="",
                    constraint_default="",
                )
                variables["persona"] = _persona_fields["persona"]
                variables["goal"] = _persona_fields["goal"]
                variables["constraint"] = _persona_fields["constraint"]
            
            # Compile the prompt
            if hasattr(prompt, "compile"):
                compiled = prompt.compile(**variables)
            else:
                # Fallback for text prompts
                compiled = prompt.prompt
                for key, value in variables.items():
                    compiled = compiled.replace(f"{{{{{key}}}}}", str(value))
            
            # Call the LLM to evaluate using Gemini
            genai = _get_gemini_client()
            if not genai:
                return Evaluation(
                    name=score_name,
                    value=None,
                    comment="Gemini client not available"
                )
            
            # Prepare the evaluation prompt
            if isinstance(compiled, list):
                # Chat format - extract content
                eval_text = "\n\n".join([
                    m.get("content", "") for m in compiled if m.get("content")
                ])
            else:
                eval_text = compiled
            
            # Create model with JSON output
            eval_model = genai.GenerativeModel(
                config.model,
                generation_config=genai.types.GenerationConfig(
                    temperature=config.temperature,
                    response_mime_type="application/json",
                ),
            )
            
            response = eval_model.generate_content(eval_text)
            
            # Parse the response
            result_text = response.text
            result = json.loads(result_text)
            
            score = result.get("score", 0)
            reasoning = result.get("reasoning", result.get("comment", ""))
            
            # Normalize score to 0-1 if needed
            if isinstance(score, (int, float)):
                if score > 1:
                    score = score / 10 if score <= 10 else score / 100
            
            return Evaluation(
                name=score_name,
                value=float(score),
                comment=reasoning
            )
            
        except Exception as e:
            logger.error(f"Evaluation failed for '{evaluator_prompt_name}': {e}")
            return Evaluation(
                name=score_name,
                value=None,
                comment=f"Evaluation error: {str(e)}"
            )
    
    return evaluator


def create_simple_evaluator(
    evaluation_prompt: str,
    score_name: str,
    config: EvaluatorConfig = None,
) -> Callable:
    """
    Create a simple evaluator from a raw prompt string.
    
    Args:
        evaluation_prompt: The evaluation prompt with {{transcript}} placeholder
        score_name: Name for the score
        config: Evaluator configuration
        
    Returns:
        Evaluator function compatible with LangFuse experiment runner
    """
    if config is None:
        config = EvaluatorConfig()
    
    def evaluator(*, input, output, expected_output=None, metadata=None, **kwargs):
        """Evaluator function for LangFuse experiment runner."""
        from langfuse import Evaluation
        
        try:
            # Compile the prompt
            compiled = evaluation_prompt.replace("{{transcript}}", output or "")
            
            if isinstance(input, dict):
                _persona_fields = format_persona_fields(
                    input,
                    persona_default="",
                    goal_default="",
                    constraint_default="",
                )
                compiled = compiled.replace("{{persona}}", _persona_fields["persona"])
                compiled = compiled.replace("{{goal}}", _persona_fields["goal"])
                compiled = compiled.replace("{{constraint}}", _persona_fields["constraint"])
            
            # Call the LLM to evaluate using Gemini
            genai = _get_gemini_client()
            if not genai:
                return Evaluation(
                    name=score_name,
                    value=None,
                    comment="Gemini client not available"
                )
            
            # Create model with JSON output
            eval_model = genai.GenerativeModel(
                config.model,
                generation_config=genai.types.GenerationConfig(
                    temperature=config.temperature,
                    response_mime_type="application/json",
                ),
            )
            
            response = eval_model.generate_content(compiled)
            
            result_text = response.text
            result = json.loads(result_text)
            
            score = result.get("score", 0)
            reasoning = result.get("reasoning", result.get("comment", ""))
            
            if isinstance(score, (int, float)):
                if score > 1:
                    score = score / 10 if score <= 10 else score / 100
            
            return Evaluation(
                name=score_name,
                value=float(score),
                comment=reasoning
            )
            
        except Exception as e:
            logger.error(f"Evaluation failed: {e}")
            return Evaluation(
                name=score_name,
                value=None,
                comment=f"Evaluation error: {str(e)}"
            )
    
    return evaluator


# Built-in evaluator prompts have been removed.
# Evaluators are now configured directly in LangFuse.
# See LangFuse dashboard for evaluator configuration.
EVALUATOR_PROMPTS = {}


def get_builtin_evaluators(config: EvaluatorConfig = None) -> dict[str, Callable]:
    """
    Get all built-in evaluator functions.
    
    Returns:
        Dict mapping evaluator name to evaluator function
    """
    if config is None:
        config = EvaluatorConfig()
    
    evaluators = {}
    for name, prompt in EVALUATOR_PROMPTS.items():
        evaluators[name] = create_simple_evaluator(prompt, name, config)
    
    return evaluators
