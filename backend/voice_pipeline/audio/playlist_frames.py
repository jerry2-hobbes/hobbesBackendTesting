from __future__ import annotations

from dataclasses import dataclass

from pipecat.frames.frames import SystemFrame


@dataclass
class PlaylistNarrationFrame(SystemFrame):
    """Structured signal that a playlist segment is now visible to the user."""

    index: int
    total: int
    label: str
    ai_context: str = ""

    @property
    def narration_index(self) -> int:
        return self.index + 1

    @property
    def is_final(self) -> bool:
        return self.narration_index >= self.total

