"""
Documentation Service for LLM Context Formatting

Loads documentation from database and formats it for LLM system prompts.
Uses hybrid approach: catalog (all pages) + quick reference (condensed content).
"""

import logging
import re
from typing import List, Dict, Any, Optional
from uuid import UUID

from db.postgres.postgres_session import get_postgres_session, get_postgres_read_session
from db.repositories.documentation_page_repository import DocumentationPageRepository

logger = logging.getLogger(__name__)


def _extract_sections_from_content(content: str) -> List[Dict[str, str]]:
    """
    Extract section anchors from page content.

    Looks for patterns like:
    - "On this page" followed by anchor links
    - [​](#anchor-name) patterns in headings

    Returns: [{"heading": "Configuration", "anchor": "configuration"}, ...]
    """
    if not content:
        return []

    sections = []
    seen_anchors = set()

    # Pattern 1: Look for [​](#anchor) Heading pattern (Mintlify style)
    # Example: ## [​](#using-hyperspell-connect) Using Hyperspell Connect
    heading_pattern = re.compile(r'\[​\]\(#([a-z0-9-]+)\)\s*\n?\s*(.+?)(?:\n|$)', re.IGNORECASE)

    for match in heading_pattern.finditer(content):
        anchor = match.group(1).strip()
        heading = match.group(2).strip()

        # Clean up heading (remove markdown formatting)
        heading = re.sub(r'^#+\s*', '', heading)  # Remove leading #
        heading = heading.strip()

        if anchor and heading and anchor not in seen_anchors and len(heading) > 1:
            sections.append({"heading": heading, "anchor": anchor})
            seen_anchors.add(anchor)

    # Pattern 2: Look for "On this page" section with bullet links
    # Example: * [Using Hyperspell Connect](#using-hyperspell-connect)
    on_this_page_pattern = re.compile(r'\*\s*\[([^\]]+)\]\(#([a-z0-9-]+)\)', re.IGNORECASE)

    for match in on_this_page_pattern.finditer(content):
        heading = match.group(1).strip()
        anchor = match.group(2).strip()

        if anchor and heading and anchor not in seen_anchors and len(heading) > 1:
            sections.append({"heading": heading, "anchor": anchor})
            seen_anchors.add(anchor)

    return sections


class DocumentationService:
    """
    Service for loading and formatting documentation for LLM context.

    Provides documentation catalog and quick reference for system prompts.
    """

    async def get_documentation_catalog_for_organization(
        self,
        organization_id: UUID
    ) -> List[Dict[str, Any]]:
        """
        Fetch all documentation pages for an organization.

        Returns lightweight catalog with:
        - page_id, title, path, category, description, url, tags, keywords

        Args:
            organization_id: Organization UUID

        Returns:
            List of documentation page info dicts
        """
        try:
            async with get_postgres_read_session() as db:
                page_repo = DocumentationPageRepository(db)
                pages = await page_repo.get_by_organization_id(organization_id)

                catalog = []
                for page in pages:
                    # Extract sections from content for anchor links
                    sections = _extract_sections_from_content(page.content) if page.content else []

                    catalog.append({
                        "page_id": str(page.id),
                        "title": page.title,
                        "path": page.path,
                        "url": page.url,
                        "category": page.category or "General",
                        "description": page.description or "",
                        "word_count": page.word_count or 0,
                        "sections": sections,  # Available section anchors
                        "content_preview": self._create_content_preview(
                            page.content
                        ) if page.content else None
                    })

                logger.info(f"[DocService] Loaded {len(catalog)} pages for org {organization_id}")
                return catalog

        except Exception as e:
            logger.error(f"[DocService] Error loading catalog: {e}", exc_info=True)
            return []

    def format_documentation_catalog_for_prompt(
        self,
        pages: List[Dict[str, Any]],
        include_quick_reference: bool = True,
        max_quick_ref_pages: int = 5
    ) -> str:
        """
        Format documentation catalog for LLM system prompt.

        Hybrid format:
        - Catalog: Ultra-compact list of all pages (1 line each)
        - Quick Reference: Condensed content for top N pages

        Args:
            pages: List of page info dicts from get_documentation_catalog_for_organization
            include_quick_reference: If True, include quick reference section
            max_quick_ref_pages: Maximum pages to include in quick reference

        Returns:
            Formatted documentation string for LLM prompt
        """
        if not pages:
            return ""

        lines = ["# Documentation Knowledge", ""]

        # Group pages by category
        by_category = {}
        for page in pages:
            category = page.get("category", "General")
            if category not in by_category:
                by_category[category] = []
            by_category[category].append(page)

        # Catalog section (always included)
        lines.append("## Available Pages")
        lines.append("Format: Title `path` → sections (use section parameter to jump to specific content)")
        lines.append("")
        for category, category_pages in by_category.items():
            lines.append(f"### {category}")
            for page in category_pages:
                title = page["title"]
                path = page["path"]

                # Include section anchors if available
                sections = page.get("sections", [])
                if sections:
                    # Show section anchors (up to 5)
                    section_list = ", ".join([f"#{s['anchor']}" for s in sections[:5]])
                    if len(sections) > 5:
                        section_list += f" (+{len(sections) - 5} more)"
                    lines.append(f"- {title} `{path}` → {section_list}")
                else:
                    lines.append(f"- {title} `{path}`")
            lines.append("")

        # Quick reference section (conditional)
        if include_quick_reference:
            pages_with_content = [p for p in pages if p.get("content_preview")]

            if pages_with_content:
                lines.append("\n## Quick Reference")
                lines.append("(Use this to answer common questions without calling tools)")
                lines.append("")

                # Include top N pages (prioritize pages with good previews)
                for page in pages_with_content[:max_quick_ref_pages]:
                    lines.append(f"### {page['title']}")
                    lines.append(page["content_preview"])
                    lines.append("")

        # Footer
        lines.append(f"\nTotal: {len(pages)} pages")
        lines.append("→ For detailed documentation, use show_documentation(page_path)")

        return "\n".join(lines)

    async def search_documentation_content(
        self,
        organization_id: UUID,
        query: str,
        limit: int = 5
    ) -> List[Dict[str, Any]]:
        """
        Full-text search across documentation content.

        Uses PostgreSQL full-text search on content.

        Args:
            organization_id: Organization UUID
            query: Search query string
            limit: Maximum results to return

        Returns:
            List of matching pages with snippets
        """
        try:
            async with get_postgres_read_session() as db:
                page_repo = DocumentationPageRepository(db)
                pages = await page_repo.full_text_search(organization_id, query, limit)

                results = []
                for page in pages:
                    # Extract snippet around query terms
                    snippet = self._extract_snippet(page.content, query)

                    results.append({
                        "page_id": str(page.id),
                        "title": page.title,
                        "path": page.path,
                        "url": page.url,
                        "category": page.category,
                        "snippet": snippet,
                        "word_count": page.word_count,
                        "estimated_read_time_minutes": page.estimated_read_time_minutes
                    })

                logger.info(f"[DocService] Search '{query}' returned {len(results)} results")
                return results

        except Exception as e:
            logger.error(f"[DocService] Error searching docs: {e}", exc_info=True)
            return []

    def _create_content_preview(self, content: str, max_length: int = 300) -> str:
        """
        Create a condensed preview of page content for quick reference.

        Extracts key information from content (first paragraph, important lines).

        Args:
            content: Full page content (plaintext)
            max_length: Maximum preview length in characters

        Returns:
            Condensed preview string
        """
        if not content:
            return ""

        # Split into lines
        lines = content.split("\n")

        # Extract first paragraph (non-empty lines until first blank line)
        first_paragraph = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                if first_paragraph:
                    break  # End of first paragraph
                continue
            first_paragraph.append(stripped)
            if len(" ".join(first_paragraph)) > max_length:
                break

        preview = " ".join(first_paragraph)

        # Truncate to max_length
        if len(preview) > max_length:
            preview = preview[:max_length].rsplit(" ", 1)[0] + "..."

        return preview

    def _extract_snippet(
        self,
        content: str,
        query: str,
        context_chars: int = 150
    ) -> str:
        """
        Extract snippet from content around query terms.

        Args:
            content: Full page content
            query: Search query
            context_chars: Characters to show before/after match

        Returns:
            Snippet string with "..." markers
        """
        if not content:
            return ""

        # Find first occurrence of query (case-insensitive)
        lower_content = content.lower()
        lower_query = query.lower()

        idx = lower_content.find(lower_query)
        if idx == -1:
            # Query not found, return first N chars
            return content[:context_chars * 2] + "..."

        # Extract context around match
        start = max(0, idx - context_chars)
        end = min(len(content), idx + len(query) + context_chars)

        snippet = content[start:end].strip()

        # Add ellipsis markers
        if start > 0:
            snippet = "..." + snippet
        if end < len(content):
            snippet = snippet + "..."

        return snippet


# Singleton instance
_documentation_service = None


def get_documentation_service() -> DocumentationService:
    """Get or create singleton DocumentationService instance."""
    global _documentation_service
    if _documentation_service is None:
        _documentation_service = DocumentationService()
    return _documentation_service
