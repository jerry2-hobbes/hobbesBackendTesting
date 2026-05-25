## Voice Test Suite

Run from `/app` (container) or `backend/` (host):

- `make test` for fast validation (`not integration`)
- `make test-unit` for explicit `unit` marker selection
- `make test-all` for all tests
- `make test-report` for artifacts
- `make test-voice-smoke` for voice-critical regression coverage before live call testing

## Directory Layout

- `tests/conftest.py`: shared fixtures and test setup
- `tests/phone/api/`: API behavior tests
- `tests/phone/agent/`: agent manager tests
- `tests/phone/audio/`: serializer and Pipecat voice agent tests
- `tests/phone/tools/`: tool handler tests
- `tests/phone/services/`: voice-related service tests

`make test-report` writes:

- `reports/tests/pytest.out` (full pytest output)
- `reports/tests/junit.xml` (CI/JUnit format)
- `reports/tests/coverage.xml` (coverage artifact)

For manual live testing, follow `tests/VOICE_MANUAL_CHECKLIST.md`.
