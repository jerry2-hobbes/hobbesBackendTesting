"""
Action-aware segmentation context derived from Browserbase interaction events.

This service translates raw click/scroll/navigation/input events into
higher-level boundary hints and interaction episodes that can be used by the
segmentation pipeline.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any, Optional

from storage.service import storage_service


class ActionBoundaryService:
    """Builds action-aware boundary hints from normalized interaction events."""

    EPISODE_GAP_SECONDS = 2.5
    LARGE_SCROLL_DELTA = 700
    LOW_SIGNAL_ACTIONS = {"mousemove"}

    async def build_context_from_storage_path(self, storage_path: str) -> dict[str, Any]:
        raw_bytes = storage_service.download_file(storage_path)
        parsed = json.loads(raw_bytes)
        if not isinstance(parsed, list):
            raise ValueError("Action timeline must be a JSON array of events")
        return self.build_context_from_events(parsed)

    def build_context_from_events(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        normalized = [event for event in (self._normalize_event(event) for event in events) if event]
        normalized.sort(key=lambda event: event["time_seconds"])

        if not normalized:
            return {
                "event_count": 0,
                "episodes": [],
                "hard_boundaries": [],
                "soft_boundaries": [],
                "timeline_summary": "No interaction events available.",
            }

        hard_boundaries = self._build_hard_boundaries(normalized)
        soft_boundaries = self._build_soft_boundaries(normalized, hard_boundaries)
        episodes = self._build_episodes(normalized, hard_boundaries)

        return {
            "event_count": len(normalized),
            "episodes": episodes,
            "hard_boundaries": hard_boundaries,
            "soft_boundaries": soft_boundaries,
            "timeline_summary": self._build_timeline_summary(episodes, hard_boundaries),
        }

    def summarize_segment_window(
        self,
        start_time: float,
        end_time: float,
        action_context: Optional[dict[str, Any]],
    ) -> Optional[dict[str, Any]]:
        if not action_context:
            return None

        overlapping_episodes = []
        for episode in action_context.get("episodes", []):
            if episode["end_time"] <= start_time or episode["start_time"] >= end_time:
                continue
            overlapping_episodes.append(episode)

        if not overlapping_episodes:
            return None

        action_counts: Counter[str] = Counter()
        page_urls: Counter[str] = Counter()
        for episode in overlapping_episodes:
            action_counts.update(episode.get("actions", []))
            if episode.get("page_url"):
                page_urls.update([episode["page_url"]])

        primary_action = self._select_primary_action(action_counts)
        dominant_page_url = page_urls.most_common(1)[0][0] if page_urls else None

        return {
            "primary_action": primary_action,
            "action_count": sum(action_counts.values()),
            "page_url": dominant_page_url,
            "episodes": [
                {
                    "start_time": episode["start_time"],
                    "end_time": episode["end_time"],
                    "summary": episode["summary"],
                }
                for episode in overlapping_episodes
            ],
        }

    def _normalize_event(self, event: dict[str, Any]) -> Optional[dict[str, Any]]:
        relative_ms = event.get("relative_ms")
        if relative_ms is None:
            relative_ms = event.get("ms_since_start")
        if relative_ms is None:
            return None

        try:
            time_seconds = float(relative_ms) / 1000.0
        except (TypeError, ValueError):
            return None

        event_type = str(event.get("event_type") or "unknown")
        event_data = event.get("event_data") or {}
        page_url = event.get("page_url")
        return {
            "time_seconds": round(time_seconds, 3),
            "event_type": event_type,
            "event_data": event_data,
            "page_url": page_url,
        }

    def _build_hard_boundaries(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        boundaries: list[dict[str, Any]] = []
        last_page_url: Optional[str] = None

        for event in events:
            page_url = event.get("page_url")
            if event["event_type"] == "navigation":
                target_url = (
                    event["event_data"].get("url")
                    or page_url
                    or "unknown page"
                )
                boundaries.append(
                    {
                        "time_seconds": event["time_seconds"],
                        "reason": f"navigation to {target_url}",
                    }
                )
                last_page_url = page_url or target_url
                continue

            if page_url and last_page_url and page_url != last_page_url:
                boundaries.append(
                    {
                        "time_seconds": event["time_seconds"],
                        "reason": f"page context changed to {page_url}",
                    }
                )
            if page_url:
                last_page_url = page_url

        return self._dedupe_boundaries(boundaries)

    def _build_soft_boundaries(
        self,
        events: list[dict[str, Any]],
        hard_boundaries: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        hard_times = {round(boundary["time_seconds"], 1) for boundary in hard_boundaries}
        boundaries: list[dict[str, Any]] = []
        last_scroll_y: Optional[float] = None
        last_time: Optional[float] = None

        for event in events:
            timestamp = event["time_seconds"]
            event_type = event["event_type"]
            if event_type == "scroll":
                scroll_y = event["event_data"].get("scrollY")
                if scroll_y is not None and last_scroll_y is not None:
                    try:
                        delta = abs(float(scroll_y) - float(last_scroll_y))
                    except (TypeError, ValueError):
                        delta = 0
                    if delta >= self.LARGE_SCROLL_DELTA and round(timestamp, 1) not in hard_times:
                        boundaries.append(
                            {
                                "time_seconds": timestamp,
                                "reason": f"large scroll jump ({int(delta)}px)",
                            }
                        )
                last_scroll_y = scroll_y

            if last_time is not None and event_type in {"click", "input"}:
                if timestamp - last_time >= self.EPISODE_GAP_SECONDS and round(timestamp, 1) not in hard_times:
                    boundaries.append(
                        {
                            "time_seconds": timestamp,
                            "reason": f"new {event_type} interaction after dwell",
                        }
                    )
            last_time = timestamp

        return self._dedupe_boundaries(boundaries)

    def _build_episodes(
        self,
        events: list[dict[str, Any]],
        hard_boundaries: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        hard_times = {round(boundary["time_seconds"], 1) for boundary in hard_boundaries}
        episodes: list[list[dict[str, Any]]] = []

        for event in events:
            if not episodes:
                episodes.append([event])
                continue

            previous_event = episodes[-1][-1]
            should_split = (
                round(event["time_seconds"], 1) in hard_times
                or event["time_seconds"] - previous_event["time_seconds"] >= self.EPISODE_GAP_SECONDS
            )

            if should_split:
                episodes.append([event])
            else:
                episodes[-1].append(event)

        return [self._summarize_episode(episode) for episode in episodes]

    def _summarize_episode(self, episode: list[dict[str, Any]]) -> dict[str, Any]:
        action_counts = Counter(event["event_type"] for event in episode)
        primary_action = self._select_primary_action(action_counts)
        page_url = next((event.get("page_url") for event in episode if event.get("page_url")), None)
        selector = None
        for event in episode:
            selector = (event.get("event_data") or {}).get("selector")
            if selector:
                break

        selector_text = None
        if isinstance(selector, dict):
            selector_text = (
                selector.get("dataTestId")
                or selector.get("id")
                or selector.get("name")
                or selector.get("textContent")
                or selector.get("cssSelector")
            )

        summary_parts = [primary_action]
        if selector_text:
            summary_parts.append(f"around {selector_text}")
        if page_url:
            summary_parts.append(f"on {page_url}")

        return {
            "start_time": episode[0]["time_seconds"],
            "end_time": episode[-1]["time_seconds"],
            "primary_action": primary_action,
            "actions": [event["event_type"] for event in episode],
            "page_url": page_url,
            "summary": " ".join(summary_parts),
        }

    def _build_timeline_summary(
        self,
        episodes: list[dict[str, Any]],
        hard_boundaries: list[dict[str, Any]],
    ) -> str:
        summary_bits = []
        if hard_boundaries:
            first_boundary = hard_boundaries[0]
            summary_bits.append(
                f"{len(hard_boundaries)} hard boundaries (first: {first_boundary['reason']})"
            )
        if episodes:
            summary_bits.append(
                f"{len(episodes)} interaction episodes (starting with: {episodes[0]['summary']})"
            )
        return ", ".join(summary_bits) if summary_bits else "No significant interaction episodes."

    def _dedupe_boundaries(self, boundaries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        deduped: list[dict[str, Any]] = []
        seen = set()
        for boundary in boundaries:
            key = round(boundary["time_seconds"], 1)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(boundary)
        deduped.sort(key=lambda boundary: boundary["time_seconds"])
        return deduped

    def _select_primary_action(self, action_counts: Counter[str]) -> str:
        if not action_counts:
            return "unknown"

        meaningful_actions = [
            (action, count)
            for action, count in action_counts.most_common()
            if action not in self.LOW_SIGNAL_ACTIONS
        ]
        if meaningful_actions:
            return meaningful_actions[0][0]

        return action_counts.most_common(1)[0][0]
