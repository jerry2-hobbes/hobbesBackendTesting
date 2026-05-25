"""Tests for the interviewer context service."""

from __future__ import annotations

import pytest

from video_segmentation.services.interviewer_context_service import (
    build_metadata_context,
    build_segmentation_context,
    merge_instructions,
)


# ---------------------------------------------------------------------------
# build_segmentation_context
# ---------------------------------------------------------------------------


def test_build_segmentation_context_empty_data():
    """Returns empty string when no useful data present."""
    assert build_segmentation_context({}) == ""
    assert build_segmentation_context({"facets": {}, "synthesis": {}}) == ""


def test_build_segmentation_context_product_info():
    data = {
        "facets": {
            "product": {
                "name": "Acme Widget",
                "description": "Best widget on the market",
            },
            "features": [
                {"name": "Dashboard"},
                {"name": "Analytics"},
                "Reporting",
            ],
        },
    }
    result = build_segmentation_context(data)
    assert "Acme Widget" in result
    assert "Best widget on the market" in result
    assert "Dashboard" in result
    assert "Analytics" in result
    assert "Reporting" in result
    assert "PRODUCT & BUSINESS CONTEXT" in result


def test_build_segmentation_context_value_props_and_use_cases():
    data = {
        "facets": {
            "value_propositions": [
                {"text": "Save 50% on costs"},
                "Increase productivity",
            ],
            "use_cases": [
                {"title": "Enterprise onboarding"},
                {"description": "SMB self-serve"},
            ],
        },
    }
    result = build_segmentation_context(data)
    assert "Save 50% on costs" in result
    assert "Increase productivity" in result
    assert "Enterprise onboarding" in result
    assert "SMB self-serve" in result


def test_build_segmentation_context_synthesis():
    data = {
        "synthesis": {
            "summary": "Acme is a B2B SaaS platform for enterprise sales.",
        },
    }
    result = build_segmentation_context(data)
    assert "Acme is a B2B SaaS platform" in result


def test_build_segmentation_context_knowledge_profile():
    data = {
        "knowledge_profile": {
            "pricing": {"summary": "Three tiers: Starter, Pro, Enterprise"},
            "security": {"summary": "SOC2 compliant"},
        },
    }
    result = build_segmentation_context(data)
    assert "pricing" in result
    assert "Three tiers" in result
    assert "SOC2 compliant" in result


def test_build_segmentation_context_video_overview():
    data = {
        "video_overview": {
            "overview": "Product walkthrough covering dashboard and reporting",
        },
    }
    result = build_segmentation_context(data)
    assert "Product walkthrough" in result


def test_build_segmentation_context_truncates_long_output():
    """Ensure output is capped at the max char limit."""
    data = {
        "synthesis": {
            "summary": "A" * 10000,
        },
        "facets": {
            "product": {"name": "TestProduct", "description": "B" * 3000},
            "features": [{"name": f"Feature{i}"} for i in range(50)],
            "value_propositions": [{"text": f"Prop {i} " + "C" * 200} for i in range(20)],
            "use_cases": [{"title": f"UseCase {i} " + "D" * 200} for i in range(20)],
        },
        "knowledge_profile": {
            f"topic_{i}": {"summary": "E" * 200} for i in range(20)
        },
        "video_overview": {
            "overview": "F" * 1000,
        },
    }
    result = build_segmentation_context(data)
    assert len(result) <= 6000
    assert result.endswith("...")


# ---------------------------------------------------------------------------
# build_metadata_context
# ---------------------------------------------------------------------------


def test_build_metadata_context_empty():
    assert build_metadata_context({}) == ""


def test_build_metadata_context_includes_product_and_features():
    data = {
        "facets": {
            "product": {"name": "Acme"},
            "features": [{"name": "Dashboard"}, {"title": "Reports"}],
            "messaging": {"tone": "Professional and friendly"},
        },
    }
    result = build_metadata_context(data)
    assert "Acme" in result
    assert "Dashboard" in result
    assert "Reports" in result
    assert "Professional and friendly" in result
    assert "terminology" in result.lower()


# ---------------------------------------------------------------------------
# merge_instructions
# ---------------------------------------------------------------------------


def test_merge_instructions_both_present():
    result = merge_instructions("context from interviewer", "user wants short labels")
    assert "context from interviewer" in result
    assert "user wants short labels" in result


def test_merge_instructions_only_context():
    result = merge_instructions("context", None)
    assert result == "context"


def test_merge_instructions_only_user():
    result = merge_instructions("", "user instructions")
    assert result == "user instructions"


def test_merge_instructions_neither():
    assert merge_instructions("", None) is None
    assert merge_instructions("", "") is None


def test_merge_instructions_whitespace_only_user():
    result = merge_instructions("context", "   ")
    assert result == "context"
