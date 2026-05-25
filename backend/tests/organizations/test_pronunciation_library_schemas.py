from __future__ import annotations

import pytest
from pydantic import ValidationError

from organizations.schemas import (
    MAX_PRONUNCIATION_LIBRARY_ENTRIES,
    PronunciationLibraryUpdateRequest,
)

pytestmark = pytest.mark.unit


def test_pronunciation_library_schema_trims_values() -> None:
    request = PronunciationLibraryUpdateRequest(
        entries=[
            {"text": "  Hobbes  ", "alias": "  hobz  "},
        ]
    )

    assert request.entries[0].text == "Hobbes"
    assert request.entries[0].alias == "hobz"


def test_pronunciation_library_schema_rejects_duplicate_text_case_insensitive() -> None:
    with pytest.raises(ValidationError):
        PronunciationLibraryUpdateRequest(
            entries=[
                {"text": "Hobbes", "alias": "hobz"},
                {"text": "hobbes", "alias": "<<həʊbz>>"},
            ]
        )


def test_pronunciation_library_schema_enforces_max_entries() -> None:
    with pytest.raises(ValidationError):
        PronunciationLibraryUpdateRequest(
            entries=[
                {"text": f"word-{idx}", "alias": f"alias-{idx}"}
                for idx in range(MAX_PRONUNCIATION_LIBRARY_ENTRIES + 1)
            ]
        )
