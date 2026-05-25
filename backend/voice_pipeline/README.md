# Voice Pipeline

The `voice_pipeline` package hosts Hobbes' browser-based voice experience.
The runtime path is now WebSocket browser audio only.

## High-Level Architecture

- **API (`voice_pipeline/api.py`)**
  FastAPI router for browser session lifecycle and media streaming via
  `/api/phone/browser-stream`.

- **Agent (`voice_pipeline/audio/pipecat_voice_agent.py`)**
  Pipecat pipeline orchestration for browser audio input/output, transcription,
  LLM reasoning, tool calls, and TTS playback.

- **State + Repository (`voice_pipeline/core/`, `voice_pipeline/repository/`)**
  Session models and persistence used by the browser voice flow.

- **Tools + Services (`voice_pipeline/tools/`, `voice_pipeline/services/`)**
  Product tools (slides, docs, segments, scheduling) and supporting services
  for prompt assembly, suggestions, analytics, and recording finalization.

## Browser Voice Flow

1. Frontend starts a browser voice session through `/api/phone/browser/calls/start`.
2. Frontend connects to `/api/phone/browser-stream?call_id=<uuid>`.
3. `PipecatVoiceAgent` boots a browser serializer + STT/LLM/TTS pipeline.
4. Agent exchanges audio/text/tool events with the browser widget over WebSocket.
5. Session recording, transcripts, usage, and analytics are finalized on shutdown.

## Required Environment

- `ANTHROPIC_API_KEY`
- `CARTESIA_API_KEY`

Additional service keys may be required depending on enabled tools/integrations.
