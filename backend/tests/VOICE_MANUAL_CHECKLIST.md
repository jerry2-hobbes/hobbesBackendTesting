# Voice Manual Checklist

Use this after `make test-voice-smoke` passes.

## Preflight

- Confirm backend is running with Docker (`make up` or your normal compose command).
- Confirm required voice env vars are loaded (`ANTHROPIC_API_KEY`, `CARTESIA_API_KEY`).
- `GEMINI_API_KEY` is optional for the voice smoke itself and only needed for non-voice Gemini consumers (for example suggestions/evals).
- Confirm browser widget can connect to `/api/phone/browser/calls/start`.

## Happy Path

- Start a new browser voice session.
- Verify widget receives `pipeline_ready`.
- Verify initial greeting is spoken once.
- Speak a simple prompt and confirm:
  - user transcription appears,
  - assistant responds in voice,
  - assistant response streams to the UI text channel.

## Interaction Path

- Interrupt assistant mid-response and confirm interruption is respected.
- Trigger at least one tool flow (`replay_video`, `show_presentation_slide`, or `show_documentation`) and confirm UI event + spoken continuation.
- For a sales-agent org with scheduling enabled, ask to schedule and confirm function path executes.

## Research / Greeting Path

- Start a session with `research_pending=true`.
- Confirm greeting waits until research context is injected or skip is signaled.
- Trigger skip path and confirm generic greeting is sent.

## Shutdown / Recovery

- Disconnect browser tab and confirm session shuts down cleanly.
- Reconnect with a fresh session and confirm no stale state leaks from previous session.
- Confirm disconnected status is emitted in notifier stream.

## Log / Artifact Checks

- Review service logs for unexpected exceptions in `phone/audio/pipecat_voice_agent.py`.
- Verify no duplicate greeting logs for a single call.
- If doing release validation, run `make test-report` and archive:
  - `reports/tests/pytest.out`
  - `reports/tests/junit.xml`
  - `reports/tests/coverage.xml`
