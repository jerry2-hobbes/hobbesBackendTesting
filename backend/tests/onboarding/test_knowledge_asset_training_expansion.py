from types import SimpleNamespace

from onboarding.services.knowledge_asset_training_expansion import (
    build_knowledge_asset_content_entries,
)


def test_non_docs_asset_returns_single_entry():
    asset = SimpleNamespace(
        id="asset-1",
        url_type="landing_page",
        extracted_content={"summary": "Landing page summary", "document_type": "landing_page"},
        title="Site",
        filename=None,
        url="https://example.com",
    )

    entries = build_knowledge_asset_content_entries(asset, 0)

    assert len(entries) == 1
    assert next(iter(entries.values()))["summary"] == "Landing page summary"


def test_docs_asset_with_topic_summaries_expands_into_overview_and_topics():
    asset = SimpleNamespace(
        id="asset-2",
        url_type="documentation",
        extracted_content={
            "summary": "Docs overview",
            "document_type": "support_docs",
            "topic_summaries": [
                {
                    "topic_id": "getting_started",
                    "topic_name": "Getting Started",
                    "summary": "Setup and installation guidance.",
                    "representative_paths": ["quickstart", "installation"],
                    "page_count": 4,
                },
                {
                    "topic_id": "api_reference",
                    "topic_name": "API Reference",
                    "summary": "Endpoints and authentication details.",
                    "representative_paths": ["api/auth", "api/endpoints"],
                    "page_count": 7,
                },
            ],
        },
        title="Product Docs",
        filename=None,
        url="https://docs.example.com",
    )

    entries = build_knowledge_asset_content_entries(asset, 0)

    assert f"knowledge_asset_{asset.id}_overview" in entries
    assert f"knowledge_asset_{asset.id}_topic_getting_started" in entries
    assert f"knowledge_asset_{asset.id}_topic_api_reference" in entries
    assert entries[f"knowledge_asset_{asset.id}_overview"]["summary"] == "Docs overview"
    assert entries[f"knowledge_asset_{asset.id}_topic_api_reference"]["source_type"] == "documentation_topic"
