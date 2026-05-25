# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Hobbes Backend - AI-Powered Onboarding Platform

This is the FastAPI backend service for Hobbes, an AI-powered onboarding and customer support platform that provides real-time chat assistance with visual UI guidance capabilities.

## Development Commands

### Local Development
```bash
# Navigate to backend directory
cd backend

# Build Docker container
docker build -t onboarding-backend .

# Run with environment variables
docker run --env-file ../.env -p 8000:8000 onboarding-backend

# Alternative: Direct Python execution
python -m uvicorn main:app --host 0.0.0.0 --port 8000
```

### Dependency Management
- Package manager: `uv` with `pyproject.toml`
- Install dependencies: `uv pip install --system .`
- Lock file: `uv.lock` ensures reproducible builds
- Python version: 3.11

### Testing & Quality
- No test framework currently configured (tests should be added when modifying code)
- Playwright installed for web scraping functionality
- Consider adding pytest for unit tests

### Deployment Commands
- **Development**: Automatic deployment on push to `develop` or `main` branches
- **Production**: Manual trigger via GitHub Actions workflow with approval required
- **AWS ECS**: Deploys to multiple regions (us-west-2, eu-west-1, ap-southeast-1)
- **Cerebrium**: Alternative deployment option configured in `cerebrium.toml`

## Architecture Overview

### Core Service Architecture

The application follows a modular FastAPI architecture with clear separation of concerns:

#### Main Application (`main.py`)
- WebSocket endpoint: `/ws/{client_id}` for real-time chat
- REST endpoints for walkthrough processing
- Health check: `/health`
- Modular router inclusion for email support, scraping, and debugging

#### WebSocket Communication System (`websocket/`)

**Key Components:**
- `ChatWebSocketHandler`: Manages WebSocket lifecycle with timeout monitoring
- `ConnectionContext`: Maintains session state and metadata
- `MessageProcessor`: Routes messages through the AI processing pipeline
- `TimeoutService`: Monitors connection activity and handles idle timeouts

**Message Flow:**
1. Client connects with session metadata (client_key, data_display_id, enable_highlight)
2. Messages processed through `ChatService` with Gemini AI
3. DOM analysis performed for UI element highlighting (when enabled)
4. Workflow manager handles multi-step guided interactions
5. Response sent with optional highlight commands for UI guidance

#### AI Integration Layer (`services/`)

**Gemini Service:**
- Primary AI provider using Google Gemini API
- Model: Gemini 2.5 Flash for text chat
- Video processing capabilities for walkthroughs
- Conversation analytics with structured insights extraction

**Hyperspell RAG Service:**
- Knowledge base retrieval with vector search
- Context-aware query processing
- Organization-specific API token management
- Fallback to traditional Firebase retrieval when unavailable

**DOM Analyzer:**
- Processes structured DOM for element identification
- Generates highlight commands with confidence scoring
- Multiple matching strategies: text, attributes, position
- Element type detection and interaction intent analysis

**Workflow Manager:**
- Manages multi-step guided interactions
- Predefined workflows for common tasks
- State management across conversation turns
- User confirmation handling for sensitive actions

#### Prompt Management System

**Block-based Architecture:**
- Global Hobbes proprietary block stored in Langfuse
- Per-org `company_prompt_body` and `tools_policy_prompt` from DB
- Runtime asset sections appended from current org content
- Reusable `get_*` helpers in `voice_pipeline/prompts/sales_agent_prompt.py`
  serve as fallback defaults and source material for sync/migration scripts

#### Video Walkthrough Processing (`walkthrough/`)

**Comprehensive Analysis Pipeline:**
- `GeminiVideoProcessor`: AI-powered video frame analysis
- `DOMProcessor`: Correlates DOM events with video timeline
- `TimelineSync`: Synchronizes user interactions across video and DOM
- `StorageUtils`: Handles Firebase Storage operations

**Processing Steps:**
1. Download video from Firebase Storage
2. Extract frames and analyze with Gemini Vision
3. Process DOM recording data
4. Correlate video events with DOM interactions
5. Extract UI elements and user flows
6. Generate structured context for AI assistant

#### Web Scraping System (`scraper/`)

**Intelligent Content Extraction:**
- Playwright-based web scraping for dynamic content
- LLM-powered extraction of structured information
- Company context generation from scraped data
- Async processing with error handling

#### Email Support System (`email_support/`)

**Features:**
- SendGrid integration for transactional emails
- Async email processing with `asyncio.to_thread`
- Lambda-compatible service design
- Support request handling with reply-to configuration

### Key Design Patterns

#### Service Layer Pattern
- Business logic encapsulated in service classes
- Services are stateless and thread-safe
- Lazy initialization for resource-intensive services (DOM Analyzer, Workflow Manager)
- Dependency injection through constructor parameters

#### Repository Pattern
- Database operations abstracted through repositories
- Centralized data access through PostgreSQL repositories
- Consistent error handling and logging
- Transaction support through SQLAlchemy

#### Message Processing Pipeline
- Clear separation between transport (WebSocket) and processing (Services)
- Middleware-style processing with enrichment at each stage
- Async/await throughout for non-blocking operations
- Graceful degradation when optional features unavailable

#### Configuration Management
- Environment variables for secrets (never committed)
- PostgreSQL database for dynamic runtime configuration
- Config classes with type hints for validation
- Default configurations with override capability

## Database Integration

### PostgreSQL Database
The application now uses PostgreSQL as its primary database, with support for:
- Organizations and user management
- Session recordings and chat transcripts
- Agent configurations and knowledge sources
- Walkthrough metadata and processing results

### Database Migration
- Firebase has been completely removed from the codebase
- All data operations now use PostgreSQL through SQLAlchemy
- Database factory pattern allows for future extensibility

## Deployment Architecture

### AWS ECS Deployment
- **Blue-Green Deployment**: Zero-downtime deployments with rollback capability
- **Multi-Region**: Deploys to us-west-2, eu-west-1, ap-southeast-1
- **GitHub OIDC**: Secure AWS access without long-lived credentials
- **ECR Registry**: Container storage with lifecycle policies
- **Note**: AWS resources may reference "syra" or "trysyra" for historical reasons

### Lambda Functions (`lambda_handlers/`)
**Available Handlers:**
- `support_email_handler`: Processes support email requests
- `web_crawler_handler`: Handles web scraping requests
- `hyperspell_auth_handler`: Manages Hyperspell authentication
- `walkthrough_status_handler`: Returns walkthrough processing status

### CI/CD Pipeline (GitHub Actions)
**Workflows:**
- `deploy-dev.yml`: Automatic deployment to development
- `deploy-prod.yml`: Manual production deployment with approval
- `claude.yml`: AI-powered code review
- `setup-aws-oidc.yml`: Configure AWS authentication

**Pipeline Steps:**
1. Build Docker image
2. Push to ECR
3. Update ECS service
4. Monitor deployment health
5. Rollback on failure

## Important Implementation Details

### WebSocket Session Handling
**Session Metadata:**
- `client_key`: Organization identifier
- `data_display_id`: Prompt version selector
- `enable_highlight`: Toggle for DOM highlighting features
- `session_id`: Unique conversation identifier
- `user_id`, `email`: Optional user identification

**Timeout Behavior:**
- Warning after 4 minutes of inactivity
- Connection closed after 5 minutes
- Graceful cleanup of resources

### DOM Processing Logic
**Two-tier Approach:**
1. **DOM Snapshot**: Always sent as base64 image for visual context
2. **DOM Structure**: Only processed when `enable_highlight=true`

**Element Identification:**
- Text matching with fuzzy search
- Attribute-based selection (id, class, data-*)
- Position-based selection for ambiguous cases
- Confidence scoring for match quality

### Prompt Construction Strategy
**Block-based prompt assembly (current model):**
1. Hobbes proprietary section (global, from Langfuse)
2. Company context and coaching section (`company_prompt_body` from DB)
3. Tools and action policy (global, from Langfuse + org `tools_policy_prompt`)
4. Runtime asset sections (video catalog, presentation decks, documentation)
5. Session context (visitor info, user details)

**Dynamic Features:**
- Capability-aware section generation (video/slides/documentation toggles)
- Org-specific Langfuse prompt snapshots with local block-based fallback
- Per-org personality customization via DB fields

### Error Handling Patterns
- Try-catch blocks at service boundaries
- Detailed logging with context
- User-friendly error messages
- Graceful feature degradation
- Automatic retries for transient failures

## Environment Variables

### Required
```bash
GEMINI_API_KEY=<google-ai-api-key>        # Google AI API key for Gemini
DATABASE_URL=<postgresql-connection-url>   # PostgreSQL database connection
```

### Optional
```bash
SENDGRID_API_KEY=<sendgrid-api-key>       # For email support functionality
SUPPORT_FROM_EMAIL=<support-email>         # From address for support emails
DATABASE_TYPE=postgres                    # Database type (defaults to postgres)
```

## Common Development Tasks

### Adding New WebSocket Message Types
1. Define new message type in `websocket/models.py`
2. Add handler in `websocket/message_processor.py`
3. Update client documentation

### Adding New API Endpoints
1. Create route in `main.py` or new router module
2. Implement service layer logic
3. Add database operations through repositories if needed
4. Update API documentation

### Modifying Prompt Templates
1. Edit prompt helpers in `voice_pipeline/prompts/sales_agent_prompt.py`
2. Update Langfuse sync via `scripts/sync_prompts_to_langfuse.py`
3. Test with different session types

### Adding New Services
1. Create service class in `services/` directory
2. Follow existing patterns (lazy init, error handling)
3. Add to relevant handlers/processors
4. Update this documentation

### Processing New Data Types
1. Extend processor in appropriate module
2. Add database models and migrations if needed
3. Update relevant services and repositories
4. Add data validation

### Implementing New Workflows
1. Define workflow in `workflow_manager.py`
2. Add trigger phrases and steps
3. Test DOM element detection
4. Verify confirmation flow

## Performance Considerations

- WebSocket connections are long-lived - implement proper cleanup
- Lazy load heavy services (DOM Analyzer, Workflow Manager)
- Use async/await for all I/O operations
- Implement caching where appropriate
- Monitor PostgreSQL connection pool and query performance

## Security Notes

- Never log sensitive information (API keys, tokens)
- Validate all user input
- Use environment variables for secrets
- Implement rate limiting for public endpoints
- Sanitize data before storage

## Debugging Tips

- Check `/health` endpoint for service status
- Use debug router endpoints for testing
- Monitor WebSocket connection logs
- Check PostgreSQL logs and database status
- Review GitHub Actions logs for deployment problems

## Notes on Naming

- The project is "Hobbes" in documentation and user-facing content
- AWS resources and some internal systems may reference "syra" or "trysyra" for historical reasons
- The analytics engine identifies as "Syra‑CX‑Insight‑Engine" internally
- These naming inconsistencies are expected and should be preserved for compatibility