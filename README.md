# Hobbes Backend

FastAPI backend for Hobbes - an AI-powered onboarding platform with voice agent capabilities.

## Quick Start

### Prerequisites

- Docker
- `.env` file in the project root (copy from `backend/env.example`)

### Option 1: Docker Compose (Recommended)

```bash
cd backend
docker compose up --build
```

The API will be available at `http://localhost:8000`

### Option 2: Docker Run

```bash
cd backend

# Build
docker build -t hobbes-backend .

# Run
docker run --rm \
    --name hobbes-backend \
    --env-file ../.env \
    -p 8000:80 \
    hobbes-backend
```

## Development with Debugging

For development with hot reload and debugger support:

```bash
cd backend
docker compose -f docker-compose.yml -f docker-compose.override.yml up --build
```

This enables:
- **Hot reload**: Code changes sync automatically
- **Debugger**: Attach VS Code or any debugpy-compatible debugger to port `5678`
- **API**: Available at `http://localhost:8080`

### VS Code Debug Configuration

Add to `.vscode/launch.json`:

```json
{
  "name": "Attach to Docker",
  "type": "debugpy",
  "request": "attach",
  "connect": { "host": "localhost", "port": 5678 },
  "pathMappings": [
    { "localRoot": "${workspaceFolder}/backend", "remoteRoot": "/app" }
  ]
}
```

## Environment Variables

Create a `.env` file in the project root. See `backend/env.example` for the template.

### Required

| Variable | Description |
|----------|-------------|
| `GEMINI_API_KEY` | Google AI API key for Gemini |
| `SUPABASE_DB_*` | PostgreSQL connection (HOST, PORT, NAME, USER, PASSWORD) |
| `SUPABASE_URL` | Supabase project URL |
| `SUPABASE_SERVICE_KEY` | Supabase service role key |

### Voice Agent

| Variable | Description |
|----------|-------------|
| `CARTESIA_API_KEY` | Cartesia API for STT/TTS |
| `GOOGLE_APPLICATION_CREDENTIALS` | Path to Google Cloud credentials JSON (for Gemini TTS) |

### Optional

| Variable | Description |
|----------|-------------|
| `ANTHROPIC_API_KEY` | Claude API for analytics |
| `SENDGRID_API_KEY` | Email functionality |
| `EXA_API_KEY` | User enrichment |
| `LANGFUSE_*` | LLM observability (PUBLIC_KEY, SECRET_KEY, BASE_URL, ENABLED) |

## API Endpoints

| Endpoint | Description |
|----------|-------------|
| `GET /health` | Health check |
| `GET /docs` | OpenAPI documentation |
| `WS /ws/{client_id}` | WebSocket chat |
| `WS /phone/voice` | Voice agent WebSocket |

## Running Tests

```bash
# Start dev container
docker compose -f docker-compose.yml -f docker-compose.override.yml up --build

# In another terminal, exec into container
docker exec -it backend-fastapi-1 bash

# Run tests
cd /app && pytest tests/ -v
```

## Project Structure

```
backend/
├── main.py              # FastAPI entry point
├── phone/               # Voice agent (Pipecat-based)
├── services/            # AI services (Gemini, Langfuse)
├── db/                  # Database models and repositories
├── auth/                # Authentication
└── organizations/       # Multi-tenant org management
```

See [CLAUDE.md](CLAUDE.md) for detailed architecture documentation.

## Deployment

- **AWS ECS**: Auto-deploy on push to `main`/`develop`, manual production deploy
- **Multi-region**: us-west-2, eu-west-1, ap-southeast-1

See [CI-CD-SETUP.md](CI-CD-SETUP.md) for deployment configuration.
