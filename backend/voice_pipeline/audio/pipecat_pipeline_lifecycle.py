from __future__ import annotations

from typing import Optional, Protocol

from loguru import logger

from pipecat.pipeline.runner import PipelineRunner

from voice_pipeline import notifier


class _PipelineLifecycleProtocol(Protocol):
    _pipeline_task: object | None
    _runner: PipelineRunner | None
    _pipeline_error: Optional[str]
    _session: object
    _agent_manager: object
    _audio_recorder: object | None
    _llm_model_name: Optional[str]

    async def _finalize_pipeline_run(self) -> None: ...
    async def shutdown(self) -> None: ...
    async def _upload_audio_recording(self) -> None: ...
    async def _finalize_session_recording(self) -> None: ...


class PipecatPipelineLifecycleMixin:
    """Pipeline execution + finalization lifecycle helpers."""

    async def _run_pipeline(self: _PipelineLifecycleProtocol) -> None:
        if not self._pipeline_task:
            raise RuntimeError("Pipeline task must be initialized before execution")

        llm_model = self._llm_model_name or "configured OpenAI LLM"
        logger.info(
            "[PIPECAT] Starting pipeline with Cartesia STT + {} + Cartesia Sonic 3.5 TTS...",
            llm_model,
        )
        self._runner = PipelineRunner()
        await self._agent_manager.register_media_agent(self._session.call_id, self)
        await notifier.broadcast_status(
            str(self._session.call_id),
            "active",
            self._session.metadata,
        )

        try:
            await self._runner.run(self._pipeline_task)
        except Exception as exc:
            logger.exception("Pipecat pipeline failed for call {}: {}", self._session.call_id, exc)
            self._pipeline_error = str(exc)
        finally:
            await self._finalize_pipeline_run()
            await self.shutdown()

        logger.info("[PIPECAT] Pipeline finished")

    async def _finalize_pipeline_run(self: _PipelineLifecycleProtocol) -> None:
        if self._audio_recorder:
            try:
                self._audio_recorder.stop_recording()
                logger.info("[AUDIO_RECORDING] Stopped recording for call {}", self._session.call_id)
            except Exception as exc:
                logger.warning("[AUDIO_RECORDING] Error stopping recording: {}", exc)

        await self._upload_audio_recording()
        await self._finalize_session_recording()
