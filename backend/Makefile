# Hobbes Backend Makefile
#
# Usage:
#   make up          # Standard backend (single worker, port 8000)
#   make dev         # Dev mode with debugpy (port 8080, waits for debugger)
#   make redis       # Backend with Redis + multi-worker (port 8000)
#   make test        # Run backend tests in Docker (unit + integration-safe defaults)
#   make test-unit   # Run only unit tests in Docker
#   make test-all    # Run all tests in Docker
#   make test-report # Run tests with coverage + junit artifacts in reports/tests
#   make test-voice-smoke # Run voice-critical regression tests in Docker
#   make down        # Stop all containers
#   make logs        # View logs
#   make redis-cli   # Open Redis CLI

REPORT_DIR ?= reports/tests
UV_CACHE_DIR ?= $(PWD)/.uv-cache
COMPOSE ?= docker compose
FASTAPI_SERVICE ?= fastapi

TEST_CONTAINER_ARGS = --rm --user root -e UV_PROJECT_ENVIRONMENT=/tmp/.venv -v $(UV_CACHE_DIR):/root/.cache/uv
TEST_REPORT_VOLUME = -v $(PWD)/reports:/app/reports
FASTAPI_TEST_RUN = $(COMPOSE) run $(TEST_CONTAINER_ARGS) $(FASTAPI_SERVICE)
FASTAPI_TEST_REPORT_RUN = $(COMPOSE) run $(TEST_CONTAINER_ARGS) $(TEST_REPORT_VOLUME) $(FASTAPI_SERVICE)
PYTEST = uv run --extra test pytest
VOICE_SMOKE_TESTS = \
	tests/phone/api/test_phone_api_behavior.py \
	tests/phone/audio/test_pipecat_voice_agent_behavior.py \
	tests/phone/audio/test_pipecat_voice_agent_runtime_helpers.py \
	tests/phone/audio/test_pipecat_voice_agent_processors.py \
	tests/phone/tools/test_pipecat_tool_handlers.py \
	tests/phone/services/test_sales_agent_service.py \
	tests/phone/services/test_streaming_orchestrator.py

.PHONY: up dev redis test test-unit test-all test-report test-voice-smoke down logs redis-cli

up:
	$(COMPOSE) up --build

dev:
	$(COMPOSE) -f docker-compose.yml -f docker-compose.dev.yml up --build

redis:
	$(COMPOSE) -f docker-compose.yml -f docker-compose.redis.yml up --build

test:
	$(FASTAPI_TEST_RUN) $(PYTEST) tests -m "not integration" -q

test-unit:
	$(FASTAPI_TEST_RUN) $(PYTEST) tests -m unit -q

test-all:
	$(FASTAPI_TEST_RUN) $(PYTEST) tests -q

test-report:
	$(FASTAPI_TEST_REPORT_RUN) sh -lc 'mkdir -p $(REPORT_DIR) && $(PYTEST) tests -m "not integration" --cov=phone --cov=services --cov-report=term-missing --cov-report=xml:$(REPORT_DIR)/coverage.xml --junitxml=$(REPORT_DIR)/junit.xml -q | tee $(REPORT_DIR)/pytest.out'

test-voice-smoke:
	$(FASTAPI_TEST_RUN) $(PYTEST) $(VOICE_SMOKE_TESTS) -q

down:
	$(COMPOSE) down
	$(COMPOSE) -f docker-compose.yml -f docker-compose.redis.yml down 2>/dev/null || true

logs:
	$(COMPOSE) logs -f

redis-cli:
	docker exec -it backend-redis-1 redis-cli
