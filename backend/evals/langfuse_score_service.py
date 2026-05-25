from __future__ import annotations

from typing import Any


class LangfuseScoreService:
    @staticmethod
    def build_scores_dict(scores: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        payload: dict[str, dict[str, Any]] = {}
        for score in scores or []:
            name = str(score.get("name", "unknown"))
            payload[name] = {
                "score": score.get("value"),
                "reasoning": score.get("comment", ""),
                "source": score.get("source") or "langfuse",
                "created_at": score.get("created_at"),
            }
        return payload

    @staticmethod
    def merge_scores(
        existing_scores: dict[str, Any] | None,
        incoming_scores: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        merged = dict(existing_scores or {})
        merged.update(incoming_scores)
        return merged
