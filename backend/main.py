import os
import logging
import sys
import warnings
from typing import Union
from loguru import logger as loguru_logger

# Silence optional-transformer framework warnings in runtimes that intentionally
# do not install PyTorch (we use ONNX-backed paths for VAD/voice components).
os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")

# Pipecat's latest released package still emits OpenAI-context deprecation
# warnings even though the recommended universal context API is not available in
# the installed version. Suppress those specific upstream warnings until a
# non-deprecated migration path exists in a released package.
warnings.filterwarnings(
    "ignore",
    message=r".*OpenAILLMContext.*deprecated.*",
    category=DeprecationWarning,
)

# Configure logging to show all info messages
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)

# Keep Loguru-based voice/Pipecat logs aligned with the app's standard INFO
# verbosity unless explicitly overridden.
loguru_level = os.getenv("LOGURU_LEVEL", os.getenv("LOG_LEVEL", "INFO")).upper()
loguru_logger.remove()
loguru_logger.add(sys.stderr, level=loguru_level)

# Suppress high-volume third-party INFO logs that are not actionable in normal
# backend operation. Keep warnings/errors intact.
for noisy_logger in ("google_genai", "httpx", "httpcore", "urllib3"):
    logging.getLogger(noisy_logger).setLevel(logging.WARNING)

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import sentry_sdk
from sentry_sdk.integrations.starlette import StarletteIntegration
from sentry_sdk.integrations.fastapi import FastApiIntegration
from cors_public_widget import PublicWidgetCORSMiddleware
from voice_pipeline import router as phone_router
from widget.api import router as widget_router
from auth.router import router as auth_router
from users.router import router as users_router
from organizations.router import router as organizations_router
from storage.router import router as storage_router
from session_analytics.api import router as session_analytics_router
from sales_analytics.api import router as sales_analytics_router
from voice_pipeline.videos_router import router as videos_router
from voice_pipeline.recordings_router import router as recordings_router
from video_segmentation.segmentation_router import router as segmentation_router
from voice_pipeline.presentations_router import router as presentations_router
from voice_pipeline.documentation_router import router as documentation_router
from voice_pipeline.api_research import router as research_router
from sales_agents.router import router as sales_agents_router
from sales_agents.context_pack_router import router as context_packs_router
from public.api import router as public_router
from dashboard.api import router as dashboard_router
from slack import slack_router
from evals.router import router as evals_router
from evals.batch_router import router as eval_batch_router
from evals.custom_eval_router import router as custom_eval_router
from evals.batch_scoring_router import router as batch_scoring_router
from evals.performance_router import router as performance_router
from evals.optimization_workflow_router import router as optimization_workflow_router
from evals.knowledge_gap_router import router as knowledge_gap_router
from webhooks.api import router as webhooks_router
from onboarding.router import router as onboarding_router
from onboarding.public_router import public_router as onboarding_public_router
from email_checker.router import router as email_checker_router
from prompt_optimizer.router import router as prompt_optimizer_router
from people.api import router as people_router
from accounts.api import router as accounts_router
from prompt_versions.router import router as prompt_versions_router
from knowledge.router import router as knowledge_router
from integrations.cartesia_router import router as cartesia_router
from demo_studio.router import router as demo_studio_router
from daytona_demo.router import router as daytona_demo_router
from demo.router import router as demo_router
from evals.scheduled_pipeline_router import router as scheduled_pipeline_router

load_dotenv()

# Initialize Sentry before creating the FastAPI app
sentry_sdk.init(
    dsn="https://14fb583da5f1ffb9ff3f8426551deb74@o4509849712328704.ingest.us.sentry.io/4509849717899264",
    # Add data like request headers and IP for users
    send_default_pii=True,
    # Set traces_sample_rate to capture performance data
    traces_sample_rate=1.0,  # Capture 100% of transactions for performance monitoring
    # Disable auto-enabling integrations to avoid conflicts
    auto_enabling_integrations=False,
    # Configure integrations with custom options
    integrations=[
        StarletteIntegration(
            transaction_style="endpoint",  # Use endpoint names for transactions
            failed_request_status_codes={400, 403, 404, *range(500, 600)},  # Report 4xx and 5xx errors
            http_methods_to_capture=("CONNECT", "DELETE", "GET", "PATCH", "POST", "PUT", "TRACE"),
        ),
        FastApiIntegration(
            transaction_style="endpoint",  # Use endpoint names for transactions
            failed_request_status_codes={400, 403, 404, *range(500, 600)},  # Report 4xx and 5xx errors
            http_methods_to_capture=("CONNECT", "DELETE", "GET", "PATCH", "POST", "PUT", "TRACE"),
        ),
    ],
    # Set environment
    environment=os.getenv("ENVIRONMENT", "development"),
    # Set release version if available
    release=os.getenv("RELEASE_VERSION", "unknown"),
)

ENV = os.getenv("ENV", "dev")

app = FastAPI(
    title="Hobbes API",
    docs_url=None if ENV == "prod" else "/docs",
    redoc_url=None if ENV == "prod" else "/redoc",
    openapi_url=None if ENV == "prod" else "/openapi.json",
)

# Startup event to warm up database connection pool
@app.on_event("startup")
async def startup_event():
    """Initialize services on startup to avoid cold start delays."""
    import logging
    from sqlalchemy import text
    logger = logging.getLogger(__name__)

    # Warm up database connection pool
    logger.info("Warming up database connection pool...")
    try:
        from db.postgres.postgres_session import get_postgres_session
        # Create a test connection to initialize the pool
        async with get_postgres_session() as session:
            # Simple query to ensure connection is established
            await session.execute(text("SELECT 1"))
        logger.info("Database connection pool warmed up successfully")
    except Exception as e:
        logger.warning(f"Database warmup failed: {e} - will initialize on first request")

    # Initialize Redis for multi-worker coordination
    try:
        from services.redis_service import RedisService
        redis = RedisService.get_instance()
        if await redis.connect():
            logger.info(f"Redis connected (worker_id={redis.worker_id})")

            # Initialize the notifier's pub/sub listener
            from phone import notifier
            await notifier.initialize_notifier()

            # Initialize the agent manager's RPC listener
            from voice_pipeline.api import get_agent_manager
            agent_manager = get_agent_manager()
            await agent_manager.initialize()
            logger.info("Agent manager RPC listener initialized")
        else:
            logger.info("Redis not available, using local-only mode")
    except Exception as e:
        logger.warning(f"Redis initialization failed: {e} - using local-only mode")

    # Initialize Langfuse for LLM observability
    try:
        from services.langfuse_service import init as init_langfuse
        if init_langfuse():
            logger.info("Langfuse initialized successfully")
        else:
            logger.info("Langfuse disabled or not configured")
    except Exception as e:
        logger.warning(f"Langfuse initialization failed: {e}")


@app.on_event("shutdown")
async def shutdown_event():
    """Clean up resources on shutdown."""
    import logging
    logger = logging.getLogger(__name__)

    # Shutdown agent manager RPC listener
    try:
        from voice_pipeline.api import _AGENT_MANAGER
        if _AGENT_MANAGER is not None:
            await _AGENT_MANAGER.shutdown()
            logger.info("Agent manager shutdown complete")
    except Exception as e:
        logger.warning(f"Agent manager shutdown failed: {e}")

    # Shutdown notifier pub/sub listener
    try:
        from phone import notifier
        await notifier.shutdown_notifier()
        logger.info("Notifier shutdown complete")
    except Exception as e:
        logger.warning(f"Notifier shutdown failed: {e}")

    # Close Redis connection
    try:
        from services.redis_service import RedisService
        redis = RedisService.get_instance()
        await redis.close()
        logger.info("Redis connection closed")
    except Exception as e:
        logger.warning(f"Redis shutdown failed: {e}")


# Add CORS middleware
# Security note: pairing allow_origins=["*"] with allow_credentials=True is a
# misconfiguration that lets any site make authenticated requests on behalf of
# a logged-in user. We restrict origins to our own domains (and localhost for
# local development), with optional overrides via environment variables.
_default_cors_origins = [
    "https://app.hihobbes.com",
    "https://staging.hihobbes.com",
    "https://agent.hihobbes.com",
    "https://demo.hihobbes.com",
    "https://origin-custom.hihobbes.com",
    # Staging demo frontend served from the default CloudFront domain (no
    # custom hihobbes.com alias). Added explicitly because the default regex
    # only covers *.hihobbes.com.
    "https://d26ptg9xcpve9f.cloudfront.net",
]
_runtime_env = os.getenv("ENV", os.getenv("ENVIRONMENT", "dev")).strip().lower()

# Match hihobbes.com and its subdomains (prod, staging, PR previews, widget
# domains) and localhost/127.0.0.1 on any port for local development.
_default_cors_regex_parts = [
    r"^(https?://(localhost|127\.0\.0\.1)(:\d+)?"
    r"|https://([a-zA-Z0-9-]+\.)*hihobbes\.com"
]
if _runtime_env != "prod":
    _default_cors_regex_parts.append(r"|https://[a-zA-Z0-9-]+\.daytonaproxy[0-9]+\.net")
_default_cors_regex = "".join(_default_cors_regex_parts) + r")$"

_cors_origins_env = os.getenv("CORS_ALLOW_ORIGINS", "").strip()
cors_allow_origins = (
    [o.strip() for o in _cors_origins_env.split(",") if o.strip()]
    if _cors_origins_env
    else _default_cors_origins
)
cors_allow_origin_regex = os.getenv("CORS_ALLOW_ORIGIN_REGEX", _default_cors_regex) or None

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_allow_origins,
    allow_origin_regex=cors_allow_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# The widget is embedded on third-party customer sites (e.g. salonscale.com),
# so its public endpoints cannot rely on the strict CORS allowlist above.
# PublicWidgetCORSMiddleware opens CORS (any origin, no credentials) on a
# narrow, explicit set of public widget paths and short-circuits the preflight
# so the strict CORSMiddleware never rejects them. Added after CORSMiddleware
# so it runs first in the stack (Starlette wraps middleware in LIFO order).
app.add_middleware(PublicWidgetCORSMiddleware)

# Catch-all handler for unhandled exceptions.
# When an unhandled exception bypasses FastAPI's ExceptionMiddleware, Starlette's
# ServerErrorMiddleware returns a plain 500 *without* CORS headers.  The browser
# then blocks the response entirely, surfacing a misleading "Load failed" /
# "Failed to fetch" error instead of the real status code.  This handler
# converts unhandled exceptions into a proper JSONResponse so the CORS
# middleware can attach the required headers.
@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    logger = logging.getLogger(__name__)
    logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
    )


@app.get("/health")
def health():
    return {"status": "healthy"}

# Include all routers
app.include_router(widget_router)
app.include_router(auth_router)
app.include_router(users_router)
app.include_router(organizations_router)
app.include_router(storage_router)
app.include_router(phone_router, prefix="/api/phone", tags=["Phone"])
app.include_router(videos_router)
app.include_router(recordings_router)
app.include_router(segmentation_router)
app.include_router(presentations_router)
app.include_router(documentation_router)
app.include_router(research_router)
app.include_router(sales_agents_router)
app.include_router(context_packs_router)
app.include_router(session_analytics_router)
app.include_router(sales_analytics_router)
app.include_router(public_router)
app.include_router(dashboard_router)
app.include_router(slack_router)
app.include_router(evals_router)
app.include_router(eval_batch_router)
app.include_router(custom_eval_router)
app.include_router(batch_scoring_router)
app.include_router(performance_router)
app.include_router(optimization_workflow_router)
app.include_router(knowledge_gap_router)
app.include_router(webhooks_router)
app.include_router(onboarding_router)
app.include_router(onboarding_public_router)
app.include_router(email_checker_router)
app.include_router(prompt_optimizer_router)
app.include_router(people_router)
app.include_router(accounts_router)
app.include_router(prompt_versions_router)
app.include_router(knowledge_router)
app.include_router(cartesia_router)
app.include_router(demo_studio_router)
app.include_router(daytona_demo_router)
app.include_router(demo_router)
app.include_router(scheduled_pipeline_router)

# Sentry debug endpoint for testing error reporting
@app.get("/sentry-debug")
async def trigger_error():
    """
    Debug endpoint to test Sentry error reporting.
    This will create a transaction in Performance and an error event in Issues.
    """
    division_by_zero = 1 / 0

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
