"""
Helpers for expanding composite knowledge assets into synthesis documents.
"""

from __future__ import annotations

from typing import Any, Dict


def build_knowledge_asset_content_entries(asset: Any, index: int) -> Dict[str, Dict[str, Any]]:
    """
    Return one or more extracted-content entries for a knowledge asset.

    Simple assets return a single entry. Documentation assets with topic
    summaries return an overview entry plus one entry per topic summary.
    """
    extracted_content = dict(getattr(asset, "extracted_content", None) or {})
    if not extracted_content:
        return {}

    asset_label = getattr(asset, "title", None) or getattr(asset, "filename", None) or getattr(asset, "url", None) or f"asset_{index}"
    base_key = f"knowledge_asset_{getattr(asset, 'id', index)}"
    topic_summaries = extracted_content.get("topic_summaries")

    if getattr(asset, "url_type", None) != "documentation" or not isinstance(topic_summaries, list) or not topic_summaries:
        return {
            f"{base_key}_{index}": extracted_content,
        }

    entries: Dict[str, Dict[str, Any]] = {
        f"{base_key}_overview": {
            "source_type": "documentation_site",
            "document_type": extracted_content.get("document_type", "support_docs"),
            "title": asset_label,
            "summary": (extracted_content.get("summary") or "")[:1200],
            "url": getattr(asset, "url", None),
        }
    }

    for topic in topic_summaries[:12]:
        if not isinstance(topic, dict):
            continue
        topic_id = str(topic.get("topic_id") or f"topic_{len(entries)}")
        topic_name = str(topic.get("topic_name") or topic_id).strip()
        summary = str(topic.get("summary") or "").strip()
        if not summary:
            continue

        entries[f"{base_key}_topic_{topic_id}"] = {
            "source_type": "documentation_topic",
            "document_type": extracted_content.get("document_type", "support_docs"),
            "title": f"{asset_label} · {topic_name}",
            "summary": summary[:1200],
            "topic_id": topic_id,
            "topic_name": topic_name,
            "representative_paths": topic.get("representative_paths") or [],
            "page_count": topic.get("page_count"),
        }

    if len(entries) == 1:
        return {
            f"{base_key}_{index}": extracted_content,
        }

    return entries
