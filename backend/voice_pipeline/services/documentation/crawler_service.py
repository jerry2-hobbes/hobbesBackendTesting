"""
Documentation Crawler Service with Exa Integration

Crawls documentation sites using:
1. Manifest/sitemap for page discovery
2. Exa API for clean content extraction (works with any site)
3. Stores full content in database for LLM context and search
"""

import logging
import hashlib
import os
from typing import List, Dict, Any, Optional
from uuid import UUID
from dataclasses import dataclass
from urllib.parse import urlparse
import httpx
from exa_py import Exa

from db.postgres.postgres_session import get_postgres_session
from db.repositories.organization_documentation_source_repository import (
    OrganizationDocumentationSourceRepository
)
from db.repositories.documentation_page_repository import DocumentationPageRepository

logger = logging.getLogger(__name__)


@dataclass
class CrawlResult:
    """Result of a documentation crawl operation."""
    success: bool
    total_pages: int
    total_pages_discovered: int
    pages_created: int
    pages_updated: int
    pages_failed: int = 0
    error_message: Optional[str] = None


@dataclass
class PageDiscoveryResult:
    """Result of a documentation page discovery operation."""
    pages: List[Dict[str, Any]]
    strategy: str
    used_base_url_fallback: bool = False


class DocumentationCrawlerService:
    """
    Crawler service for documentation sites.

    Uses Exa API for content extraction - works with any documentation site.
    """

    def __init__(self):
        self.exa_api_key = os.getenv("EXA_API_KEY")
        self.exa = None
        if not self.exa_api_key:
            logger.warning("EXA_API_KEY not found - crawler will fail without it")
        else:
            self.exa = Exa(api_key=self.exa_api_key)

    async def crawl_documentation_source(
        self,
        documentation_source_id: UUID,
        force_full_recrawl: bool = False
    ) -> CrawlResult:
        """
        Crawl a documentation source.

        Args:
            documentation_source_id: ID of the documentation source to crawl
            force_full_recrawl: If True, recrawl all pages even if checksums match

        Returns:
            CrawlResult with success status and statistics
        """
        logger.info(f"[DocCrawler] Starting crawl for source {documentation_source_id}")

        if not self.exa_api_key or not self.exa:
            error_msg = "EXA_API_KEY not configured"
            logger.error(f"[DocCrawler] {error_msg}")
            return CrawlResult(
                success=False,
                total_pages=0,
                total_pages_discovered=0,
                pages_created=0,
                pages_updated=0,
                error_message=error_msg
            )

        try:
            async with get_postgres_session() as db:
                source_repo = OrganizationDocumentationSourceRepository(db)
                page_repo = DocumentationPageRepository(db)

                # Get documentation source
                source = await source_repo.get_by_id(documentation_source_id)
                if not source:
                    error_msg = f"Documentation source {documentation_source_id} not found"
                    logger.error(f"[DocCrawler] {error_msg}")
                    return CrawlResult(
                        success=False,
                        total_pages=0,
                        total_pages_discovered=0,
                        pages_created=0,
                        pages_updated=0,
                        error_message=error_msg
                    )

                # Update status to crawling
                await source_repo.update_crawl_status(documentation_source_id, "crawling")

                # Step 1: Discover pages via manifest or sitemap
                logger.info(f"[DocCrawler] Discovering pages from {source.base_url}")
                discovery_result = await self._discover_pages(source.base_url)
                page_urls = discovery_result.pages

                if not page_urls:
                    error_msg = "No pages discovered"
                    logger.warning(f"[DocCrawler] {error_msg}")
                    await source_repo.update_crawl_status(
                        documentation_source_id,
                        "failed",
                        error_message=error_msg
                    )
                    return CrawlResult(
                        success=False,
                        total_pages=0,
                        total_pages_discovered=0,
                        pages_created=0,
                        pages_updated=0,
                        error_message=error_msg
                    )

                logger.info(f"[DocCrawler] Discovered {len(page_urls)} pages")

                # Step 2: Fetch content via Exa
                pages_created = 0
                pages_updated = 0
                pages_failed = 0
                pages_succeeded = 0
                discovered_paths = [page["path"] for page in page_urls if page.get("path")]

                # Process in batches of 10
                batch_size = 10
                for i in range(0, len(page_urls), batch_size):
                    batch = page_urls[i:i + batch_size]
                    logger.info(f"[DocCrawler] Processing batch {i//batch_size + 1} ({len(batch)} pages)")

                    # Use Exa for content extraction (with retry logic)
                    contents = await self._fetch_contents_with_exa(batch)

                    for page_info, content_result in zip(batch, contents):
                        try:
                            # Check if this page failed to fetch
                            if content_result.get("error"):
                                pages_failed += 1
                                logger.warning(f"[DocCrawler] Skipping {page_info['path']} (fetch failed)")
                                continue

                            content_text = content_result.get("text", "")

                            # Skip empty content
                            if not content_text.strip():
                                pages_failed += 1
                                logger.warning(f"[DocCrawler] Skipping {page_info['path']} (empty content)")
                                continue

                            # Calculate checksum for change detection
                            checksum = self._calculate_checksum(content_text)

                            # Check if update needed
                            existing_page = await page_repo.find_by_source_and_path(
                                documentation_source_id,
                                page_info["path"]
                            )

                            if not force_full_recrawl and existing_page and existing_page.crawl_checksum == checksum:
                                pages_succeeded += 1
                                logger.debug(f"[DocCrawler] Skipping {page_info['path']} (no changes)")
                                continue

                            # Use Exa results
                            title = content_result.get("title") or page_info.get("title", "")
                            description = content_result.get("summary") or ""

                            # Upsert page
                            await page_repo.upsert_page(
                                documentation_source_id=documentation_source_id,
                                path=page_info["path"],
                                title=title,
                                url=page_info["url"],
                                content=content_text,
                                checksum=checksum,
                                category=page_info.get("category"),
                                description=description,
                                word_count=len(content_text.split()) if content_text else 0,
                            )

                            if existing_page:
                                pages_updated += 1
                                logger.debug(f"[DocCrawler] Updated {page_info['path']}")
                            else:
                                pages_created += 1
                                logger.debug(f"[DocCrawler] Created {page_info['path']}")
                            pages_succeeded += 1

                        except Exception as e:
                            pages_failed += 1
                            logger.error(f"[DocCrawler] Error processing {page_info.get('url')}: {e}", exc_info=True)
                            # Continue processing remaining pages
                            continue

                if force_full_recrawl and not discovery_result.used_base_url_fallback and discovered_paths:
                    deleted_pages = await page_repo.delete_missing_paths_for_source(
                        documentation_source_id,
                        discovered_paths,
                    )
                    if deleted_pages:
                        logger.info("[DocCrawler] Deleted %d stale pages for source %s", deleted_pages, documentation_source_id)

                # Update source status
                total_pages = pages_succeeded
                status = "completed" if pages_failed == 0 else "completed_with_errors"
                error_message = f"{pages_failed} pages failed during crawl" if pages_failed > 0 else None
                await source_repo.update_crawl_status(
                    documentation_source_id,
                    status,
                    total_pages=total_pages,
                    error_message=error_message,
                )

                # Log summary including failures
                if pages_failed > 0:
                    logger.warning(
                        f"[DocCrawler] Crawl complete with errors: {total_pages} pages succeeded "
                        f"({pages_created} created, {pages_updated} updated), {pages_failed} failed"
                    )
                else:
                    logger.info(
                        f"[DocCrawler] Crawl complete: {total_pages} pages "
                        f"({pages_created} created, {pages_updated} updated)"
                    )

                return CrawlResult(
                    success=True,  # Partial success is still success
                    total_pages=total_pages,
                    total_pages_discovered=len(page_urls),
                    pages_created=pages_created,
                    pages_updated=pages_updated,
                    pages_failed=pages_failed,
                    error_message=error_message,
                )

        except Exception as e:
            logger.error(f"[DocCrawler] Crawl failed: {e}", exc_info=True)

            # Update source status to failed
            try:
                async with get_postgres_session() as db:
                    source_repo = OrganizationDocumentationSourceRepository(db)
                    await source_repo.update_crawl_status(
                        documentation_source_id,
                        "failed",
                        error_message=str(e)
                    )
            except Exception as update_error:
                logger.error(f"[DocCrawler] Failed to update status: {update_error}")

            return CrawlResult(
                success=False,
                total_pages=0,
                total_pages_discovered=0,
                pages_created=0,
                pages_updated=0,
                error_message=str(e)
            )

    @staticmethod
    def _get_origin(url: str) -> str:
        """Return the scheme + host (origin) of a URL."""
        from urllib.parse import urlparse
        parsed = urlparse(url)
        return f"{parsed.scheme}://{parsed.netloc}"

    def _filter_pages_by_prefix(
        self, pages: List[Dict[str, Any]], base_url: str,
    ) -> List[Dict[str, Any]]:
        """Keep pages under the closest useful documentation prefix for the supplied URL."""
        candidate_prefixes = self._candidate_prefixes(base_url)
        best_filtered: List[Dict[str, Any]] = []
        best_prefix = candidate_prefixes[0] if candidate_prefixes else base_url.rstrip("/")

        for index, prefix in enumerate(candidate_prefixes):
            filtered = [
                self._clone_page_for_prefix(page, prefix)
                for page in pages
                if page["url"].rstrip("/") == prefix or page["url"].startswith(prefix + "/")
            ]
            if not filtered:
                continue

            best_filtered = filtered
            best_prefix = prefix

            if index == 0 and len(filtered) <= 1 and len(candidate_prefixes) > 1:
                continue

            break

        if len(best_filtered) < len(pages):
            logger.info(
                "[DocCrawler] Filtered %d -> %d pages matching prefix %s",
                len(pages), len(best_filtered), best_prefix,
            )
        return best_filtered

    def _candidate_prefixes(self, base_url: str) -> List[str]:
        parsed = urlparse(base_url)
        origin = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
        segments = [segment for segment in parsed.path.split("/") if segment]
        prefixes: List[str] = []
        for length in range(len(segments), 0, -1):
            prefixes.append(f"{origin}/{'/'.join(segments[:length])}")
        prefixes.append(origin)

        deduped: List[str] = []
        for prefix in prefixes:
            normalized = prefix.rstrip("/")
            if normalized not in deduped:
                deduped.append(normalized)
        return deduped

    def _clone_page_for_prefix(self, page: Dict[str, Any], prefix: str) -> Dict[str, Any]:
        cloned = dict(page)
        relative_path = self._relative_path_for_prefix(page["url"], prefix)
        if relative_path:
            cloned["path"] = relative_path
            path_parts = relative_path.split("/")
            cloned["category"] = path_parts[0] if len(path_parts) > 1 else None
        return cloned

    @staticmethod
    def _relative_path_for_prefix(url: str, prefix: str) -> str:
        url_path = urlparse(url).path.strip("/")
        prefix_path = urlparse(prefix).path.strip("/")

        if not prefix_path:
            return url_path
        if url_path == prefix_path:
            return url_path.split("/")[-1]
        if url_path.startswith(prefix_path + "/"):
            return url_path[len(prefix_path) + 1 :]
        return url_path

    async def _discover_pages(self, base_url: str) -> PageDiscoveryResult:
        """
        Discover all pages from manifest API, sitemap.xml, robots.txt, or
        fall back to the base URL itself.

        When ``base_url`` is a sub-path (e.g. ``https://site.com/en/docs``),
        the sitemap and robots.txt typically live at the site origin
        (``https://site.com``).  So after trying the sub-path, we also
        try the origin and filter results to only pages under ``base_url``.

        Discovery order:
        1. ``/api/manifest`` on *base_url*.
        2. ``/sitemap.xml`` on *base_url*, then on the site origin.
        3. ``robots.txt`` ``Sitemap:`` directives on the site origin.
        4. Base URL itself as a single page (last resort).

        Args:
            base_url: Base URL of the documentation site

        Returns:
            List of page info dicts with url, path, title, category
        """
        origin = self._get_origin(base_url)
        is_subpath = base_url.rstrip("/") != origin

        # Try manifest first (works for Mintlify, Docusaurus, etc.)
        pages = await self._try_manifest_api(base_url)
        if pages:
            return PageDiscoveryResult(pages=pages, strategy="manifest")

        # Fallback to sitemap.xml at the base_url path
        logger.info("[DocCrawler] Manifest not found, trying sitemap.xml")
        pages = await self._try_sitemap_xml(base_url)
        if pages:
            return PageDiscoveryResult(pages=pages, strategy="sitemap")

        # If base_url is a sub-path, try sitemap.xml at the site origin
        if is_subpath:
            logger.info(
                "[DocCrawler] Sub-path sitemap not found, trying origin sitemap at %s",
                origin,
            )
            origin_sitemap_url = f"{origin.rstrip('/')}/sitemap.xml"
            pages = await self._parse_sitemap_url(origin_sitemap_url, base_url)
            pages = self._filter_pages_by_prefix(pages, base_url)
            if pages:
                return PageDiscoveryResult(pages=pages, strategy="origin_sitemap")

        # Fallback to robots.txt Sitemap: directives (always at origin)
        logger.info("[DocCrawler] Sitemap not found, checking robots.txt")
        robots_base = origin if is_subpath else base_url
        pages = await self._try_robots_txt(robots_base, base_url)
        if pages:
            return PageDiscoveryResult(pages=pages, strategy="robots")

        # Last resort: treat the base URL itself as a single page
        logger.info("[DocCrawler] No discovery method succeeded, using base URL as single page")
        pages = self._base_url_as_single_page(base_url)
        return PageDiscoveryResult(
            pages=pages,
            strategy="base_url_fallback",
            used_base_url_fallback=True,
        )

    async def _try_manifest_api(self, base_url: str) -> List[Dict[str, Any]]:
        """Try to fetch pages from manifest API."""
        manifest_url = f"{base_url.rstrip('/')}/api/manifest"

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.get(manifest_url)
                response.raise_for_status()

                content_type = response.headers.get("content-type", "")
                if "application/json" not in content_type:
                    return []

                manifest = response.json()

            pages = []
            if "navigation" in manifest:
                pages = self._extract_pages_from_navigation(manifest["navigation"], base_url)
            elif "pages" in manifest:
                pages = self._extract_pages_from_list(manifest["pages"], base_url)

            return pages

        except Exception as e:
            logger.debug(f"[DocCrawler] Manifest not available: {e}")
            return []

    async def _try_sitemap_xml(self, base_url: str) -> List[Dict[str, Any]]:
        """Discover pages from sitemap.xml, handling both regular sitemaps
        and sitemap-index files."""
        sitemap_url = f"{base_url.rstrip('/')}/sitemap.xml"
        return await self._parse_sitemap_url(sitemap_url, base_url)

    async def _parse_sitemap_url(
        self, sitemap_url: str, base_url: str, depth: int = 0,
    ) -> List[Dict[str, Any]]:
        """Fetch and parse a sitemap URL.

        Handles both ``<urlset>`` (regular sitemap) and ``<sitemapindex>``
        (index of sub-sitemaps, recursing up to *depth* 2).
        """
        import xml.etree.ElementTree as ET

        if depth > 2:
            logger.warning("[DocCrawler] Sitemap recursion limit reached at %s", sitemap_url)
            return []

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.get(sitemap_url)
                response.raise_for_status()

            root = ET.fromstring(response.text)

            # Detect namespace (some sitemaps omit the namespace)
            ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}

            # ── Sitemap-index handling ─────────────────────────────────
            # Detect whether this is a <sitemapindex> document.
            root_tag = root.tag.split('}')[-1] if '}' in root.tag else root.tag
            if root_tag.lower() == 'sitemapindex':
                child_locs = self._extract_sitemap_index_locs(root, ns)
                if child_locs:
                    logger.info("[DocCrawler] Found sitemap index with %d sub-sitemaps", len(child_locs))
                    all_pages: List[Dict[str, Any]] = []
                    for child_url in child_locs:
                        child_pages = await self._parse_sitemap_url(child_url, base_url, depth + 1)
                        all_pages.extend(child_pages)
                    logger.info("[DocCrawler] Found %d total pages from sitemap index", len(all_pages))
                    return all_pages

            # ── Regular urlset handling ────────────────────────────────
            pages = self._extract_pages_from_sitemap_root(root, base_url, ns)
            logger.info("[DocCrawler] Found %d pages from %s", len(pages), sitemap_url)
            return pages

        except Exception as e:
            logger.error("[DocCrawler] Sitemap error for %s: %s", sitemap_url, e)
            return []

    @staticmethod
    def _extract_sitemap_index_locs(root, ns: Dict[str, str]) -> List[str]:
        """Extract ``<loc>`` URLs from ``<sitemap>`` children of a sitemapindex."""
        locs: List[str] = []

        # Try with namespace
        for loc in root.findall(".//sm:sitemap/sm:loc", ns):
            if loc.text:
                locs.append(loc.text.strip())

        if locs:
            return locs

        # Fallback: walk the tree without relying on namespace
        for parent in root.iter():
            parent_tag = parent.tag.split('}')[-1] if '}' in parent.tag else parent.tag
            if parent_tag == 'sitemap':
                for child in parent:
                    child_tag = child.tag.split('}')[-1] if '}' in child.tag else child.tag
                    if child_tag == 'loc' and child.text:
                        locs.append(child.text.strip())

        return locs

    def _extract_pages_from_sitemap_root(
        self, root, base_url: str, ns: Dict[str, str],
    ) -> List[Dict[str, Any]]:
        """Extract ``<url>`` entries from a parsed sitemap XML root."""
        pages = []

        url_elems = root.findall(".//sm:url", ns)
        # Fallback: try without namespace
        if not url_elems:
            for elem in root.iter():
                tag_local = elem.tag.split('}')[-1] if '}' in elem.tag else elem.tag
                if tag_local == 'url':
                    url_elems.append(elem)

        for url_elem in url_elems:
            loc_elem = url_elem.find("sm:loc", ns)
            # Fallback without namespace
            if loc_elem is None:
                for child in url_elem:
                    tag_local = child.tag.split('}')[-1] if '}' in child.tag else child.tag
                    if tag_local == 'loc':
                        loc_elem = child
                        break

            if loc_elem is not None and loc_elem.text:
                full_url = loc_elem.text.strip()
                path = self._relative_path_for_prefix(full_url, base_url)

                if not path:
                    continue

                path_parts = path.split('/')
                category = path_parts[0] if len(path_parts) > 1 else None
                title = path_parts[-1].replace('-', ' ').replace('_', ' ').title()

                pages.append({
                    "url": full_url,
                    "path": path,
                    "title": title,
                    "category": category,
                })

        return pages

    async def _try_robots_txt(
        self, robots_base_url: str, filter_base_url: str,
    ) -> List[Dict[str, Any]]:
        """Check robots.txt for ``Sitemap:`` directives and parse any found.

        Args:
            robots_base_url: Origin URL where robots.txt lives.
            filter_base_url: Only pages whose URL starts with this prefix
                are returned (handles sub-path documentation roots).
        """
        robots_url = f"{robots_base_url.rstrip('/')}/robots.txt"

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.get(robots_url)
                response.raise_for_status()

            sitemap_urls = []
            for line in response.text.splitlines():
                stripped = line.strip()
                if stripped.lower().startswith('sitemap:'):
                    # Value is everything after the first "Sitemap:" prefix.
                    # Use len() to preserve the casing of the URL.
                    sitemap_url = stripped[len('sitemap:'):].strip()
                    if sitemap_url:
                        sitemap_urls.append(sitemap_url)

            if not sitemap_urls:
                return []

            logger.info("[DocCrawler] Found %d sitemap(s) in robots.txt", len(sitemap_urls))
            all_pages: List[Dict[str, Any]] = []
            for sm_url in sitemap_urls:
                pages = await self._parse_sitemap_url(sm_url, filter_base_url)
                all_pages.extend(pages)

            # Filter to only include pages under the documentation root
            all_pages = self._filter_pages_by_prefix(all_pages, filter_base_url)
            return all_pages

        except Exception as e:
            logger.debug("[DocCrawler] robots.txt not available: %s", e)
            return []

    def _base_url_as_single_page(self, base_url: str) -> List[Dict[str, Any]]:
        """Last resort: treat the base URL itself as a single page to crawl."""
        parsed = urlparse(base_url)
        path = parsed.path.strip('/') or 'index'
        title = parsed.netloc

        return [{
            "url": base_url,
            "path": path,
            "title": title,
            "category": None,
        }]

    def _extract_pages_from_navigation(
        self,
        navigation: List[Dict],
        base_url: str,
        category: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Recursively extract pages from navigation structure."""
        pages = []

        for item in navigation:
            if "page" in item or "path" in item:
                path = item.get("page") or item.get("path")
                title = item.get("title", path)
                url = f"{base_url.rstrip('/')}/{path.lstrip('/')}"

                pages.append({
                    "url": url,
                    "path": path,
                    "title": title,
                    "category": category,
                })

            elif "group" in item and "pages" in item:
                group_name = item.get("group")
                pages.extend(
                    self._extract_pages_from_navigation(
                        item["pages"],
                        base_url,
                        category=group_name
                    )
                )

        return pages

    def _extract_pages_from_list(
        self,
        pages_list: List[Dict],
        base_url: str
    ) -> List[Dict[str, Any]]:
        """Extract pages from a simple pages list."""
        pages = []

        for page in pages_list:
            path = page.get("path") or page.get("slug")
            if not path:
                continue

            url = f"{base_url.rstrip('/')}/{path.lstrip('/')}"

            pages.append({
                "url": url,
                "path": path,
                "title": page.get("title", path),
                "category": page.get("category"),
            })

        return pages

    async def _fetch_contents_with_exa(
        self,
        page_infos: List[Dict[str, Any]],
        max_retries: int = 3
    ) -> List[Dict[str, Any]]:
        """
        Fetch page contents using Exa get-contents API with retry logic.

        Args:
            page_infos: List of page info dicts with 'url' key
            max_retries: Maximum retry attempts for transient failures

        Returns:
            List of content results with text, summary, title
        """
        import asyncio

        urls = [page["url"] for page in page_infos]

        if self.exa is None:
            logger.error("[DocCrawler] Exa client not initialized")
            return [{"text": "", "summary": "", "title": "", "error": True} for _ in page_infos]

        # Retry with exponential backoff
        last_error = None
        for attempt in range(max_retries):
            try:
                logger.debug(f"[DocCrawler] Fetching {len(urls)} URLs via Exa (attempt {attempt + 1})")

                result = self.exa.get_contents(
                    urls=urls,
                    text=True,
                    summary=True,
                    livecrawl="preferred",
                    livecrawl_timeout=10000
                )

                # Map results back to URLs, handling partial failures
                contents = []
                result_by_url = {res.url: res for res in result.results if hasattr(res, 'url')}

                for page_info in page_infos:
                    url = page_info["url"]
                    if url in result_by_url:
                        res = result_by_url[url]
                        contents.append({
                            "text": res.text if hasattr(res, "text") else "",
                            "summary": res.summary if hasattr(res, "summary") else "",
                            "title": res.title if hasattr(res, "title") else "",
                            "url": url,
                            "error": False
                        })
                    else:
                        # Page failed to fetch but others succeeded - partial failure
                        logger.warning(f"[DocCrawler] No content returned for {url}")
                        contents.append({
                            "text": "",
                            "summary": "",
                            "title": page_info.get("title", ""),
                            "url": url,
                            "error": True
                        })

                return contents

            except Exception as e:
                last_error = e
                if attempt < max_retries - 1:
                    # Exponential backoff: 1s, 2s, 4s
                    wait_time = 2 ** attempt
                    logger.warning(
                        f"[DocCrawler] Exa fetch failed (attempt {attempt + 1}), "
                        f"retrying in {wait_time}s: {e}"
                    )
                    await asyncio.sleep(wait_time)
                else:
                    logger.error(f"[DocCrawler] Exa fetch failed after {max_retries} attempts: {e}", exc_info=True)

        # All retries exhausted - return empty results with error flag
        return [{"text": "", "summary": "", "title": "", "url": p["url"], "error": True} for p in page_infos]

    def _calculate_checksum(self, content: str) -> str:
        """Calculate MD5 checksum for content change detection."""
        return hashlib.md5(content.encode('utf-8')).hexdigest()


# Singleton instance
_crawler_service = None


def get_documentation_crawler_service() -> DocumentationCrawlerService:
    """Get or create singleton DocumentationCrawlerService instance."""
    global _crawler_service
    if _crawler_service is None:
        _crawler_service = DocumentationCrawlerService()
    return _crawler_service
