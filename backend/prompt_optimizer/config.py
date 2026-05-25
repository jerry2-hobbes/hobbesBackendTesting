"""
Shared configuration for the Prompt Optimization Framework.

This module centralizes all LLM and service configurations to ensure
consistency across all agents and services.
"""

import asyncio
import os
import logging
from typing import Optional
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


# =============================================================================
# LLM Configuration
# =============================================================================

@dataclass
class LLMConfig:
    """Configuration for LLM-based agents."""
    
    # Model settings
    model: str = field(
        default_factory=lambda: os.getenv("PROMPT_OPTIMIZER_MODEL", "gpt-5.4")
    )
    temperature: float = 0.1
    max_output_tokens: int = 8192
    
    # Response format
    response_mime_type: str = "application/json"
    
    # Retry settings
    max_retries: int = 3
    retry_delay: float = 1.0
    
    # Timeout
    timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("PROMPT_OPTIMIZER_TIMEOUT_SECONDS", "360"))
    )
    max_concurrent_requests: int = field(
        default_factory=lambda: max(1, int(os.getenv("PROMPT_OPTIMIZER_MAX_CONCURRENT_REQUESTS", "3")))
    )


# Default LLM configuration - use this in all agents
DEFAULT_LLM_CONFIG = LLMConfig()


# =============================================================================
# API Configuration
# =============================================================================

@dataclass
class LangfuseConfig:
    """Configuration for Langfuse API."""
    
    host: str = field(default_factory=lambda: os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com"))
    public_key: str = field(default_factory=lambda: os.getenv("LANGFUSE_PUBLIC_KEY", ""))
    secret_key: str = field(default_factory=lambda: os.getenv("LANGFUSE_SECRET_KEY", ""))
    
    @property
    def is_configured(self) -> bool:
        """Check if Langfuse is properly configured."""
        return bool(self.public_key and self.secret_key)


@dataclass  
class DatabaseConfig:
    """Configuration for database connections."""
    
    url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", ""))
    supabase_url: str = field(default_factory=lambda: os.getenv("SUPABASE_URL", ""))
    supabase_key: str = field(default_factory=lambda: os.getenv("SUPABASE_KEY", ""))
    
    @property
    def is_configured(self) -> bool:
        """Check if database is properly configured."""
        return bool(self.url or (self.supabase_url and self.supabase_key))


# =============================================================================
# Pipeline Configuration
# =============================================================================

@dataclass
class PipelineDefaults:
    """Default values for pipeline execution."""
    
    # Trace filtering
    score_threshold: float = 0.6
    min_failed_traces: int = 10
    max_traces_to_analyze: int = 300
    
    # Change constraints
    max_changes: int = 5
    max_scope_percent: float = 20.0
    
    # Labels
    staging_label: str = "staging"
    production_label: str = "production"


PIPELINE_DEFAULTS = PipelineDefaults()


# =============================================================================
# OpenAI Client Factory
# =============================================================================

_optimizer_llm_client = None
_optimizer_llm_semaphore: asyncio.Semaphore | None = None


def get_optimizer_llm_client():
    """
    Get a configured optimizer LLM client (singleton).
    
    Returns:
        Configured AsyncOpenAI client, or None if not configured.
    """
    global _optimizer_llm_client
    
    if _optimizer_llm_client is not None:
        return _optimizer_llm_client
    
    try:
        from openai import AsyncOpenAI
        
        api_key = (os.getenv("OPENAI_API_KEY") or "").strip()
        if not api_key:
            logger.error("OPENAI_API_KEY not set")
            return None
        
        _optimizer_llm_client = AsyncOpenAI(
            api_key=api_key,
            timeout=DEFAULT_LLM_CONFIG.timeout_seconds,
        )
        logger.info("Prompt optimizer LLM client initialized")
        return _optimizer_llm_client
        
    except ImportError:
        logger.error("openai package not installed")
        return None
    except Exception as e:
        logger.error(f"Failed to initialize optimizer LLM client: {e}")
        return None


def _get_optimizer_llm_semaphore() -> asyncio.Semaphore:
    global _optimizer_llm_semaphore
    if _optimizer_llm_semaphore is None:
        _optimizer_llm_semaphore = asyncio.Semaphore(DEFAULT_LLM_CONFIG.max_concurrent_requests)
    return _optimizer_llm_semaphore


def _extract_openai_response_text(response: object) -> str:
    output_text = getattr(response, "output_text", None)
    if isinstance(output_text, str) and output_text.strip():
        return output_text.strip()

    texts: list[str] = []
    for output_item in getattr(response, "output", []) or []:
        for content_item in getattr(output_item, "content", []) or []:
            text_value = getattr(content_item, "text", None)
            if isinstance(text_value, str) and text_value.strip():
                texts.append(text_value.strip())

    return "\n".join(texts).strip()


async def generate_optimizer_text(
    client: object,
    *,
    model: str,
    prompt: str,
    response_input: object | None = None,
    temperature: float,
    max_output_tokens: Optional[int] = None,
    timeout_seconds: Optional[float] = None,
    reasoning_effort: Optional[str] = "high",
) -> str:
    """Run an optimizer/planner LLM call against either OpenAI or legacy Gemini-style test doubles."""
    effective_timeout = max(
        5.0,
        float(timeout_seconds if timeout_seconds is not None else DEFAULT_LLM_CONFIG.timeout_seconds),
    )

    models_api = getattr(client, "models", None)
    if models_api and hasattr(models_api, "generate_content"):
        from google.genai import types

        genai_config = types.GenerateContentConfig(
            temperature=temperature,
            response_mime_type="application/json",
        )
        if max_output_tokens is not None:
            genai_config.max_output_tokens = max_output_tokens
        response = await asyncio.wait_for(
            asyncio.to_thread(
                client.models.generate_content,
                model=model,
                contents=prompt,
                config=genai_config,
            ),
            timeout=effective_timeout,
        )
        return str(getattr(response, "text", "") or "").strip()

    responses_api = getattr(client, "responses", None)
    if responses_api and hasattr(responses_api, "create"):
        request_kwargs = {
            "model": model,
            "input": response_input if response_input is not None else prompt,
            "timeout": effective_timeout,
        }
        if max_output_tokens is not None:
            request_kwargs["max_output_tokens"] = max_output_tokens
        if reasoning_effort:
            request_kwargs["reasoning"] = {"effort": reasoning_effort}
        async with _get_optimizer_llm_semaphore():
            response = await client.responses.create(**request_kwargs)
        return _extract_openai_response_text(response)

    raise TypeError(f"Unsupported optimizer LLM client type: {type(client)!r}")


# =============================================================================
# Utility Functions
# =============================================================================

def validate_environment() -> tuple[bool, list[str]]:
    """
    Validate that all required environment variables are set.
    
    Returns:
        Tuple of (is_valid, list of missing variables)
    """
    required_vars = [
        "OPENAI_API_KEY",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
    ]
    
    optional_vars = [
        "LANGFUSE_HOST",
        "DATABASE_URL",
        "SUPABASE_URL",
        "SUPABASE_KEY",
        "PROMPT_OPTIMIZER_MODEL",
        "PROMPT_OPTIMIZER_MAX_CONCURRENT_REQUESTS",
    ]
    
    missing = []
    for var in required_vars:
        if not os.getenv(var):
            missing.append(var)
    
    return len(missing) == 0, missing


def log_configuration():
    """Log the current configuration (for debugging)."""
    llm = DEFAULT_LLM_CONFIG
    pipeline = PIPELINE_DEFAULTS
    langfuse = LangfuseConfig()
    
    logger.info("=== Prompt Optimizer Configuration ===")
    logger.info(f"LLM Model: {llm.model}")
    logger.info(f"LLM Temperature: {llm.temperature}")
    logger.info(f"Score Threshold: {pipeline.score_threshold * 100:.0f}%")
    logger.info(f"Max Changes: {pipeline.max_changes}")
    logger.info(f"Langfuse Host: {langfuse.host}")
    logger.info(f"Langfuse Configured: {langfuse.is_configured}")
