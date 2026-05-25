"""
Build training-friendly snapshots from crawled documentation pages.
"""

from __future__ import annotations

import logging
import math
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from uuid import UUID

from anthropic import AsyncAnthropic
from sqlalchemy.ext.asyncio import AsyncSession

from db.repositories.documentation_page_repository import DocumentationPageRepository
from db.repositories.knowledge_asset_repository import KnowledgeAssetRepository
from db.repositories.organization_documentation_source_repository import (
    OrganizationDocumentationSourceRepository,
)
from onboarding.services.text_facet_extractor import extract_business_facets_from_text

logger = logging.getLogger(__name__)

_TOPIC_LIMIT = 12
_TOPIC_PAGE_LIMIT = 5
_SUMMARY_CHAR_LIMIT = 1200


@dataclass
class CrawlSnapshotStats:
    total_pages_discovered: int
    total_pages_succeeded: int
    total_pages_failed: int


class DocumentationTrainingSnapshotService:
    """Generate training snapshots for documentation-backed knowledge assets."""

    def __init__(self, db_session: AsyncSession):
        self.db_session = db_session
        self.page_repo = DocumentationPageRepository(db_session)
        self.asset_repo = KnowledgeAssetRepository(db_session)
        self.source_repo = OrganizationDocumentationSourceRepository(db_session)
        api_key = os.getenv("ANTHROPIC_API_KEY")
        self._summary_client = AsyncAnthropic(api_key=api_key) if api_key else None
        self._summary_model = os.getenv("DOCS_TRAINING_SUMMARY_MODEL", "claude-sonnet-4-6")

    async def build_training_snapshot_from_documentation_source(
        self,
        documentation_source_id: UUID,
        *,
        crawl_stats: Optional[CrawlSnapshotStats] = None,
    ) -> Dict[str, Any]:
        """Build and persist a training snapshot for every asset linked to a docs source."""
        source = await self.source_repo.get_by_id(documentation_source_id)
        if not source:
            raise ValueError(f"Documentation source {documentation_source_id} not found")

        pages = await self.page_repo.get_by_source_id(documentation_source_id)
        pages_with_content = [page for page in pages if (page.content or "").strip()]
        if not pages_with_content:
            raise ValueError(f"Documentation source {documentation_source_id} has no crawled pages")

        page_inventory = [self._serialize_page(page) for page in pages_with_content]
        topic_summaries = await self._build_topic_summaries(page_inventory)
        site_summary = await self._build_site_summary(source.source_name, topic_summaries, page_inventory)
        facets = await self._build_aggregated_facets(source.source_name, page_inventory)

        if not site_summary:
            site_summary = self._fallback_site_summary(source.source_name, topic_summaries, page_inventory)

        coverage_stats = self._build_coverage_stats(
            page_inventory=page_inventory,
            crawl_stats=crawl_stats,
        )
        extracted_content = {
            "source_type": "documentation_site",
            "document_type": "support_docs",
            "summary": site_summary,
            "topic_summaries": topic_summaries,
            "page_inventory": [
                {
                    "path": page["path"],
                    "title": page["title"],
                    "category": page["category"],
                    "page_type": page["page_type"],
                    "word_count": page["word_count"],
                    "importance_score": page["importance_score"],
                }
                for page in page_inventory
            ],
            "coverage_stats": coverage_stats,
        }

        open_questions = self._derive_open_questions(topic_summaries, facets, coverage_stats)
        if open_questions:
            extracted_content["open_questions"] = open_questions

        top_integrations = [item for item in (facets.get("integrations") or []) if isinstance(item, str)]
        if top_integrations:
            extracted_content["top_integrations"] = top_integrations[:10]

        top_features = [
            item.get("name")
            for item in (facets.get("features") or [])
            if isinstance(item, dict) and item.get("name")
        ]
        if top_features:
            extracted_content["top_features"] = top_features[:10]

        linked_assets = await self.asset_repo.get_by_documentation_source_id(documentation_source_id)
        if not linked_assets:
            logger.warning(
                "Documentation source %s has pages but no linked knowledge assets",
                documentation_source_id,
            )

        for asset in linked_assets:
            await self.asset_repo.update_asset(
                asset.id,
                summary=site_summary,
                extracted_content=extracted_content,
                facets=facets,
            )

        return {
            "summary": site_summary,
            "extracted_content": extracted_content,
            "facets": facets,
            "asset_ids": [str(asset.id) for asset in linked_assets],
        }

    def _serialize_page(self, page) -> Dict[str, Any]:
        path = (page.path or "").strip("/")
        title = (page.title or path or "Untitled").strip()
        description = (page.description or "").strip()
        content = (page.content or "").strip()
        page_type = self._classify_page(title, path)
        importance_score = self._score_page(page_type, path, description or content[:400])
        return {
            "id": str(page.id),
            "path": path,
            "title": title,
            "category": page.category,
            "description": description,
            "content": content,
            "page_type": page_type,
            "word_count": page.word_count or len(content.split()),
            "importance_score": round(importance_score, 3),
        }

    async def _build_topic_summaries(self, page_inventory: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for page in page_inventory:
            topic_name = self._topic_name_for_page(page)
            grouped.setdefault(topic_name, []).append(page)

        scored_topics: List[tuple[float, str, List[Dict[str, Any]]]] = []
        for topic_name, topic_pages in grouped.items():
            sorted_pages = sorted(topic_pages, key=lambda item: item["importance_score"], reverse=True)
            top_scores = [page["importance_score"] for page in sorted_pages[:3]]
            score = (sum(top_scores) / max(1, len(top_scores))) + min(0.2, math.log(len(sorted_pages) + 1) / 10)
            scored_topics.append((score, topic_name, sorted_pages))

        scored_topics.sort(key=lambda item: item[0], reverse=True)
        summaries: List[Dict[str, Any]] = []
        for score, topic_name, topic_pages in scored_topics[:_TOPIC_LIMIT]:
            selected_pages = topic_pages[:_TOPIC_PAGE_LIMIT]
            summary = await self._summarize_topic(topic_name, selected_pages)
            page_type_mix: Dict[str, int] = {}
            for page in topic_pages:
                page_type_mix[page["page_type"]] = page_type_mix.get(page["page_type"], 0) + 1

            summaries.append(
                {
                    "topic_id": self._sanitize_topic_id(topic_name),
                    "topic_name": topic_name,
                    "summary": summary[:_SUMMARY_CHAR_LIMIT],
                    "page_count": len(topic_pages),
                    "representative_paths": [page["path"] for page in selected_pages[:3]],
                    "page_type_mix": page_type_mix,
                    "importance_score": round(score, 3),
                }
            )

        return summaries

    async def _summarize_topic(self, topic_name: str, pages: List[Dict[str, Any]]) -> str:
        llm_summary = await self._summarize_with_llm(
            prompt=self._build_topic_prompt(topic_name, pages),
            fallback=self._fallback_topic_summary(topic_name, pages),
        )
        return llm_summary[:_SUMMARY_CHAR_LIMIT]

    async def _build_site_summary(
        self,
        source_name: str,
        topic_summaries: List[Dict[str, Any]],
        page_inventory: List[Dict[str, Any]],
    ) -> str:
        high_signal_pages = sorted(page_inventory, key=lambda item: item["importance_score"], reverse=True)[:6]
        fallback = self._fallback_site_summary(source_name, topic_summaries, page_inventory)
        return await self._summarize_with_llm(
            prompt=self._build_site_prompt(source_name, topic_summaries, high_signal_pages),
            fallback=fallback,
        )

    async def _build_aggregated_facets(
        self,
        source_name: str,
        page_inventory: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        prioritized_pages = sorted(page_inventory, key=lambda item: item["importance_score"], reverse=True)
        reference_pages = [page for page in prioritized_pages if page["page_type"] == "reference"][:4]
        primary_pages = [page for page in prioritized_pages if page["page_type"] != "reference"][:6]

        selected_pages: List[Dict[str, Any]] = []
        seen_paths = set()
        for page in [*primary_pages, *reference_pages]:
            if page["path"] in seen_paths:
                continue
            seen_paths.add(page["path"])
            selected_pages.append(page)

        combined_text = "\n\n".join(
            f"{page['title']} ({page['path']})\n{page['description'] or page['content'][:2000]}"
            for page in selected_pages
        )
        facets = await extract_business_facets_from_text(
            combined_text,
            source_name,
            source_label="documentation site",
            summary_label="documentation corpus",
        )
        facets.pop("summary", None)
        facets.pop("document_type", None)
        return facets

    def _build_coverage_stats(
        self,
        *,
        page_inventory: List[Dict[str, Any]],
        crawl_stats: Optional[CrawlSnapshotStats],
    ) -> Dict[str, Any]:
        if crawl_stats:
            discovered = crawl_stats.total_pages_discovered
            succeeded = crawl_stats.total_pages_succeeded
            failed = crawl_stats.total_pages_failed
        else:
            discovered = len(page_inventory)
            succeeded = len(page_inventory)
            failed = 0

        return {
            "total_pages_discovered": discovered,
            "total_pages_crawled": succeeded,
            "total_pages_succeeded": succeeded,
            "total_pages_failed": failed,
            "total_words_indexed": sum(page["word_count"] for page in page_inventory),
            "low_coverage": succeeded < 3,
            "generated_at": self._generated_at_iso(),
        }

    def _derive_open_questions(
        self,
        topic_summaries: List[Dict[str, Any]],
        facets: Dict[str, Any],
        coverage_stats: Dict[str, Any],
    ) -> List[str]:
        questions: List[str] = []
        if coverage_stats.get("low_coverage"):
            questions.append("Documentation coverage is limited; confirm the highest-value guides and API references are included.")
        if not facets.get("pricing"):
            questions.append("Pricing and packaging were not clearly documented in the crawled docs.")
        if not facets.get("target_audience"):
            questions.append("Ideal customer and persona details were not explicit in the crawled docs.")
        if len(topic_summaries) < 2:
            questions.append("Only a small number of documentation topics were synthesized; verify discovery and sitemap coverage.")
        return questions[:3]

    async def _summarize_with_llm(self, *, prompt: str, fallback: str) -> str:
        if not self._summary_client:
            return fallback

        try:
            response = await self._summary_client.messages.create(
                model=self._summary_model,
                max_tokens=600,
                messages=[{"role": "user", "content": prompt}],
            )
            for block in response.content:
                if block.type == "text" and block.text.strip():
                    return self._strip_markdown_fence(block.text).strip() or fallback
        except Exception as exc:
            logger.warning("Docs training summary generation fell back to heuristics: %s", exc)

        return fallback

    def _build_topic_prompt(self, topic_name: str, pages: List[Dict[str, Any]]) -> str:
        page_lines = "\n".join(
            f"- {page['title']} ({page['page_type']}, {page['path']}): {self._truncate(page['description'] or page['content'], 500)}"
            for page in pages
        )
        return (
            "Summarize this documentation topic for internal training. "
            "Write 2-4 sentences that explain what the topic covers, the product concepts or workflows it teaches, "
            "and the most important customer-facing details. Avoid boilerplate.\n\n"
            f"Topic: {topic_name}\n"
            f"Pages:\n{page_lines}"
        )

    def _build_site_prompt(
        self,
        source_name: str,
        topic_summaries: List[Dict[str, Any]],
        pages: List[Dict[str, Any]],
    ) -> str:
        topic_lines = "\n".join(
            f"- {topic['topic_name']}: {self._truncate(topic['summary'], 300)}"
            for topic in topic_summaries[:8]
        )
        page_lines = "\n".join(
            f"- {page['title']} ({page['page_type']}): {self._truncate(page['description'] or page['content'], 300)}"
            for page in pages
        )
        return (
            "Summarize this documentation site for internal training. "
            "Write 3-5 sentences describing what the product/docs cover, the main workflows or concepts a strong rep should know, "
            "and the kinds of technical/customer questions the docs can help answer. Avoid mentioning page counts.\n\n"
            f"Documentation source: {source_name}\n\n"
            f"Topic summaries:\n{topic_lines}\n\n"
            f"Representative pages:\n{page_lines}"
        )

    def _fallback_topic_summary(self, topic_name: str, pages: List[Dict[str, Any]]) -> str:
        titles = ", ".join(page["title"] for page in pages[:3])
        details = [page["description"] for page in pages if page["description"]][:2]
        sentences = [f"This documentation topic covers {topic_name.lower()} across pages like {titles}."]
        if details:
            sentences.append(" ".join(self._truncate(detail, 180) for detail in details))
        else:
            page_types = ", ".join(sorted({page["page_type"] for page in pages}))
            sentences.append(f"It focuses on {page_types} guidance that should inform demos and customer answers.")
        return " ".join(sentences)

    def _fallback_site_summary(
        self,
        source_name: str,
        topic_summaries: List[Dict[str, Any]],
        page_inventory: List[Dict[str, Any]],
    ) -> str:
        top_topics = ", ".join(topic["topic_name"] for topic in topic_summaries[:4])
        page_types = ", ".join(sorted({page["page_type"] for page in page_inventory}))
        return (
            f"{source_name} documentation explains the product through {page_types} content. "
            f"The highest-signal areas cover {top_topics or 'core product workflows'}, giving the training workspace "
            "material for product positioning, setup guidance, customer questions, and technical reference."
        )

    def _topic_name_for_page(self, page: Dict[str, Any]) -> str:
        if page.get("category"):
            return str(page["category"]).strip().title()
        path = page.get("path") or ""
        first_segment = path.split("/", 1)[0].strip()
        if first_segment:
            return first_segment.replace("-", " ").replace("_", " ").title()
        return "General"

    def _classify_page(self, title: str, path: str) -> str:
        haystack = f"{title} {path}".lower()
        rules = [
            ("overview", r"(overview|introduction|what[- ]is|concepts?)"),
            ("getting_started", r"(getting[- ]started|quickstart|installation|setup|start)"),
            ("faq", r"(faq|troubleshooting|common[- ]questions)"),
            ("changelog", r"(changelog|release[- ]notes|what'?s[- ]new|whats[- ]new)"),
            ("reference", r"(api|reference|sdk|cli|endpoints?|schema)"),
        ]
        for page_type, pattern in rules:
            if re.search(pattern, haystack):
                return page_type
        if len((path or "").split("/")) > 1 or len(title.split()) > 2:
            return "guide"
        return "other"

    def _score_page(self, page_type: str, path: str, summary_text: str) -> float:
        base_score = {
            "overview": 1.0,
            "getting_started": 0.95,
            "guide": 0.8,
            "faq": 0.7,
            "reference": 0.45,
            "changelog": 0.25,
            "other": 0.2,
        }.get(page_type, 0.2)

        if self._is_near_root(path):
            base_score += 0.15

        if re.search(r"(use case|workflow|persona|teams?|customers?|getting started|build|integrat)", summary_text.lower()):
            base_score += 0.1

        return max(0.0, min(1.25, base_score))

    @staticmethod
    def _is_near_root(path: str) -> bool:
        if not path:
            return True
        return len([segment for segment in path.split("/") if segment]) <= 2

    @staticmethod
    def _sanitize_topic_id(topic_name: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "_", topic_name.lower()).strip("_")
        return slug or "general"

    @staticmethod
    def _generated_at_iso() -> str:
        from datetime import datetime, timezone

        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _truncate(value: str, limit: int) -> str:
        value = (value or "").strip().replace("\n", " ")
        if len(value) <= limit:
            return value
        return value[: limit - 3].rstrip() + "..."

    @staticmethod
    def _strip_markdown_fence(text: str) -> str:
        text = text.strip()
        if text.startswith("```"):
            text = re.sub(r"^```[a-zA-Z0-9_-]*\n?", "", text)
            text = re.sub(r"\n?```$", "", text)
        return text
