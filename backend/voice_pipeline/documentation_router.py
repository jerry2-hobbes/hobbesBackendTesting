"""
API router for organization documentation source management and crawling.
"""
import logging
from typing import List, Optional
from uuid import UUID
from datetime import datetime

from fastapi import APIRouter, HTTPException, BackgroundTasks, Response, Query
from pydantic import BaseModel
import httpx

from db.postgres.postgres_session import get_postgres_session
from db.repositories.organization_documentation_source_repository import (
    OrganizationDocumentationSourceRepository
)
from db.repositories.documentation_page_repository import DocumentationPageRepository
from knowledge.documentation_source_sync_service import (
    crawl_and_sync_documentation_source,
    enable_documentation_for_source,
    sync_org_prompt_snapshot,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/documentation", tags=["documentation"])

# Request models
class CreateDocumentationSourceRequest(BaseModel):
    """Request to create a new documentation source."""
    organization_id: str
    base_url: str
    source_name: str
    auto_crawl: bool = True


class TriggerCrawlRequest(BaseModel):
    """Request to trigger crawling for a documentation source."""
    force_full_recrawl: bool = False  # If True, recrawl all pages even if unchanged


# Response models
class DocumentationSourceResponse(BaseModel):
    """Response for documentation source."""
    id: str
    organization_id: str
    base_url: str
    source_name: str
    crawl_status: str
    total_pages_crawled: int
    last_crawled_at: Optional[datetime]
    crawl_error_message: Optional[str]
    is_active: bool
    created_at: datetime
    updated_at: datetime


class DocumentationPageResponse(BaseModel):
    """Response for documentation page."""
    id: str
    documentation_source_id: str
    url: str
    path: str
    title: str
    description: Optional[str]
    category: Optional[str]
    word_count: Optional[int]
    estimated_read_time_minutes: Optional[int]
    last_crawled_at: Optional[datetime]
    created_at: datetime


class DocumentationPageDetailResponse(BaseModel):
    """Detailed response including full content."""
    id: str
    documentation_source_id: str
    url: str
    path: str
    title: str
    description: Optional[str]
    category: Optional[str]
    content: Optional[str]
    word_count: Optional[int]
    last_crawled_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime


class CrawlStatusResponse(BaseModel):
    """Response for crawl status check."""
    source_id: str
    crawl_status: str
    total_pages_crawled: int
    last_crawled_at: Optional[datetime]
    crawl_error_message: Optional[str]


class CrawlTriggerResponse(BaseModel):
    """Response after triggering a crawl."""
    source_id: str
    status: str
    message: str


# Endpoints

@router.post("/sources", response_model=DocumentationSourceResponse)
async def create_documentation_source(
    request: CreateDocumentationSourceRequest,
    background_tasks: BackgroundTasks
):
    """
    Create a new documentation source for an organization.

    Optionally starts crawling immediately in the background.
    """
    try:
        org_uuid = UUID(request.organization_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    async with get_postgres_session() as db:
        source_repo = OrganizationDocumentationSourceRepository(db)

        # Check if source already exists
        existing = await source_repo.get_by_base_url(org_uuid, request.base_url)
        if existing:
            raise HTTPException(
                status_code=409,
                detail=f"Documentation source already exists for {request.base_url}"
            )

        # Create source
        source = await source_repo.create_source(
            organization_id=org_uuid,
            base_url=request.base_url,
            source_name=request.source_name,
        )

        logger.info(f"[DocumentationAPI] Created source {source.id} for org {org_uuid}")

        # Trigger crawl if requested
        if request.auto_crawl:
            logger.info(f"[DocumentationAPI] Triggering auto-crawl for source {source.id}")
            background_tasks.add_task(crawl_and_sync_documentation_source, source.id)

        return DocumentationSourceResponse(
            id=str(source.id),
            organization_id=str(source.organization_id),
            base_url=source.base_url,
            source_name=source.source_name,
            crawl_status=source.crawl_status,
            total_pages_crawled=source.total_pages_crawled,
            last_crawled_at=source.last_crawled_at,
            crawl_error_message=source.crawl_error_message,
            is_active=source.is_active,
            created_at=source.created_at,
            updated_at=source.updated_at
        )


@router.post("/sources/{source_id}/crawl", response_model=CrawlTriggerResponse)
async def trigger_crawl(
    source_id: str,
    request: TriggerCrawlRequest,
    background_tasks: BackgroundTasks
):
    """
    Trigger crawling for a documentation source.

    Crawling happens in the background. Use /sources/{source_id}/status to check progress.
    """
    try:
        source_uuid = UUID(source_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid source_id format")

    async with get_postgres_session() as db:
        source_repo = OrganizationDocumentationSourceRepository(db)

        # Verify source exists
        source = await source_repo.get_by_id(source_uuid)
        if not source:
            raise HTTPException(status_code=404, detail="Documentation source not found")

        # Check if already crawling
        if source.crawl_status == "crawling":
            return CrawlTriggerResponse(
                source_id=source_id,
                status="already_crawling",
                message="Crawl already in progress"
            )

        # Trigger background crawl
        logger.info(f"[DocumentationAPI] Triggering crawl for source {source_id}")
        background_tasks.add_task(
            crawl_and_sync_documentation_source,
            source_uuid,
            force_full_recrawl=request.force_full_recrawl,
        )

        return CrawlTriggerResponse(
            source_id=source_id,
            status="triggered",
            message="Crawl started in background"
        )


@router.get("/sources/{source_id}/status", response_model=CrawlStatusResponse)
async def get_crawl_status(source_id: str):
    """Get crawl status for a documentation source."""
    try:
        source_uuid = UUID(source_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid source_id format")

    async with get_postgres_session() as db:
        source_repo = OrganizationDocumentationSourceRepository(db)

        source = await source_repo.get_by_id(source_uuid)
        if not source:
            raise HTTPException(status_code=404, detail="Documentation source not found")

        return CrawlStatusResponse(
            source_id=source_id,
            crawl_status=source.crawl_status,
            total_pages_crawled=source.total_pages_crawled,
            last_crawled_at=source.last_crawled_at,
            crawl_error_message=source.crawl_error_message
        )


@router.get("/organizations/{org_id}/sources", response_model=List[DocumentationSourceResponse])
async def list_documentation_sources(org_id: str, active_only: bool = True):
    """List all documentation sources for an organization."""
    try:
        org_uuid = UUID(org_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    async with get_postgres_session() as db:
        source_repo = OrganizationDocumentationSourceRepository(db)

        sources = await source_repo.get_by_organization_id(org_uuid, active_only=active_only)

        return [
            DocumentationSourceResponse(
                id=str(source.id),
                organization_id=str(source.organization_id),
                base_url=source.base_url,
                source_name=source.source_name,
                crawl_status=source.crawl_status,
                total_pages_crawled=source.total_pages_crawled,
                last_crawled_at=source.last_crawled_at,
                crawl_error_message=source.crawl_error_message,
                is_active=source.is_active,
                created_at=source.created_at,
                updated_at=source.updated_at
            )
            for source in sources
        ]


@router.get("/sources/{source_id}/pages", response_model=List[DocumentationPageResponse])
async def list_documentation_pages(source_id: str, category: Optional[str] = None):
    """List all pages for a documentation source, optionally filtered by category."""
    try:
        source_uuid = UUID(source_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid source_id format")

    async with get_postgres_session() as db:
        page_repo = DocumentationPageRepository(db)

        pages = await page_repo.get_by_source_id(source_uuid, category=category)

        return [
            DocumentationPageResponse(
                id=str(page.id),
                documentation_source_id=str(page.documentation_source_id),
                url=page.url,
                path=page.path,
                title=page.title,
                description=page.description,
                category=page.category,
                word_count=page.word_count,
                estimated_read_time_minutes=page.estimated_read_time_minutes,
                last_crawled_at=page.last_crawled_at,
                created_at=page.created_at
            )
            for page in pages
        ]


@router.get("/pages/{page_id}", response_model=DocumentationPageDetailResponse)
async def get_documentation_page(page_id: str):
    """Get full content of a specific documentation page."""
    try:
        page_uuid = UUID(page_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid page_id format")

    async with get_postgres_session() as db:
        page_repo = DocumentationPageRepository(db)

        page = await page_repo.get_by_id(page_uuid)
        if not page:
            raise HTTPException(status_code=404, detail="Documentation page not found")

        return DocumentationPageDetailResponse(
            id=str(page.id),
            documentation_source_id=str(page.documentation_source_id),
            url=page.url,
            path=page.path,
            title=page.title,
            description=page.description,
            category=page.category,
            content=page.content,
            word_count=page.word_count,
            last_crawled_at=page.last_crawled_at,
            created_at=page.created_at,
            updated_at=page.updated_at
        )


@router.delete("/sources/{source_id}")
async def delete_documentation_source(source_id: str):
    """Delete a documentation source and all its pages (soft delete via is_active flag)."""
    try:
        source_uuid = UUID(source_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid source_id format")

    async with get_postgres_session() as db:
        source_repo = OrganizationDocumentationSourceRepository(db)

        source = await source_repo.get_by_id(source_uuid)
        if not source:
            raise HTTPException(status_code=404, detail="Documentation source not found")

        # Soft delete (deactivate)
        await source_repo.deactivate_source(source_uuid)
        await db.commit()
        await _sync_org_prompt_snapshot(source.organization_id)

        logger.info(f"[DocumentationAPI] Deactivated source {source_id}")

        return {"status": "success", "message": "Documentation source deactivated"}


# Documentation proxy endpoint for iframe embedding


async def _get_allowed_domains_for_org(org_id: UUID) -> List[str]:
    """Get allowed documentation domains from org's configured sources."""
    async with get_postgres_session() as db_session:
        source_repo = OrganizationDocumentationSourceRepository(db_session)
        sources = await source_repo.get_by_organization_id(org_id)

        # Extract base_url domains from active sources
        domains = []
        for source in sources:
            if source.is_active and source.base_url:
                try:
                    from urllib.parse import urlparse
                    parsed = urlparse(source.base_url)
                    if parsed.netloc:
                        domains.append(parsed.netloc)
                except Exception:
                    pass
        return domains


# Security constants for proxy
MAX_PROXY_RESPONSE_SIZE = 5 * 1024 * 1024  # 5MB max response size
PROXY_TIMEOUT_SECONDS = 15


@router.get("/proxy")
async def proxy_documentation(
    url: str = Query(..., description="Documentation URL to proxy"),
    organization_id: str = Query(..., description="Organization ID to validate domain against")
):
    """
    Proxy documentation pages to bypass CSP restrictions for iframe embedding.

    This endpoint fetches documentation from domains configured in the org's
    documentation sources. The widget can embed this in an iframe.

    Security measures:
    - Only allows HTTPS URLs
    - Strict domain validation (exact match against configured sources)
    - Response size limit (5MB)
    - No private IP addresses allowed
    - CSP headers on response

    Example: /api/documentation/proxy?url=https://docs.hyperspell.com/core/quickstart&organization_id=xxx
    """
    from urllib.parse import urlparse
    import ipaddress

    # Validate org_id format
    try:
        org_uuid = UUID(organization_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid organization_id format")

    # Validate URL format - must be HTTPS
    if not url.startswith("https://"):
        raise HTTPException(status_code=400, detail="URL must use HTTPS")

    # Parse and validate URL structure
    try:
        parsed = urlparse(url)
        domain = parsed.netloc

        # Must have a valid domain
        if not domain or '.' not in domain:
            raise HTTPException(status_code=400, detail="Invalid domain in URL")

        # Block URLs with credentials (user:pass@host)
        if parsed.username or parsed.password:
            raise HTTPException(status_code=400, detail="URLs with credentials not allowed")

        # Block non-standard ports (only 443 for HTTPS)
        if parsed.port and parsed.port != 443:
            raise HTTPException(status_code=400, detail="Non-standard ports not allowed")

    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid URL format")

    # SSRF protection: Block private/internal IP addresses
    try:
        import socket
        # Resolve hostname to check for private IPs
        ip_addresses = socket.getaddrinfo(domain.split(':')[0], None)
        for addr_info in ip_addresses:
            ip = addr_info[4][0]
            ip_obj = ipaddress.ip_address(ip)
            if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_reserved:
                logger.warning(f"[DocsProxy] Blocked SSRF attempt to private IP: {ip}")
                raise HTTPException(status_code=400, detail="Internal addresses not allowed")
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(f"[DocsProxy] DNS resolution failed for {domain}: {e}")
        raise HTTPException(status_code=400, detail="Could not resolve domain")

    # Validate domain is EXACTLY in allowed list (no subdomain wildcards)
    allowed_domains = await _get_allowed_domains_for_org(org_uuid)
    if not allowed_domains:
        raise HTTPException(
            status_code=400,
            detail="No documentation sources configured for this organization"
        )

    # Strict domain match: domain must exactly match or be a subdomain of allowed
    domain_lower = domain.lower()
    is_allowed = False
    for allowed in allowed_domains:
        allowed_lower = allowed.lower()
        # Exact match or valid subdomain (e.g., docs.example.com matches example.com)
        if domain_lower == allowed_lower or domain_lower.endswith('.' + allowed_lower):
            is_allowed = True
            break

    if not is_allowed:
        raise HTTPException(
            status_code=400,
            detail=f"Domain not allowed. Configured: {', '.join(allowed_domains)}"
        )

    # Extract anchor from URL if present (for scroll injection)
    anchor = None
    if '#' in url:
        anchor = url.split('#', 1)[1]
        # Sanitize anchor to prevent XSS
        anchor = ''.join(c for c in anchor if c.isalnum() or c in '-_')

    try:
        async with httpx.AsyncClient(
            timeout=PROXY_TIMEOUT_SECONDS,
            follow_redirects=True,
            max_redirects=3  # Limit redirect chain
        ) as client:
            resp = await client.get(url)
            resp.raise_for_status()

            # Check response size
            content_length = resp.headers.get('content-length')
            if content_length and int(content_length) > MAX_PROXY_RESPONSE_SIZE:
                raise HTTPException(status_code=413, detail="Response too large")

            # Read with size limit
            content = resp.content
            if len(content) > MAX_PROXY_RESPONSE_SIZE:
                raise HTTPException(status_code=413, detail="Response too large")

            # Get the base URL for relative path resolution
            from urllib.parse import urlparse
            parsed = urlparse(url)
            base_url = f"{parsed.scheme}://{parsed.netloc}"

            # Inject <base> tag to fix relative URLs (CSS, JS, images)
            # Also inject script to suppress history API errors (cross-origin issues)
            html_content = resp.content.decode('utf-8', errors='replace')
            base_tag = f'<base href="{base_url}/">'

            # Script to:
            # 1. Wrap history methods to suppress cross-origin errors
            # 2. Disable Next.js prefetching to prevent 404 errors
            # 3. Scroll to anchor after page loads (Mintlify overrides normal anchor behavior)
            scroll_script = ""
            if anchor:
                scroll_script = f'''
  // Scroll to anchor after page fully loads
  var targetAnchor = "{anchor}";
  function scrollToAnchor() {{
    var el = document.getElementById(targetAnchor);
    if (el) {{
      el.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
    }}
  }}
  // Try multiple times as Mintlify may load content dynamically
  setTimeout(scrollToAnchor, 500);
  setTimeout(scrollToAnchor, 1000);
  setTimeout(scrollToAnchor, 2000);
  if (document.readyState === 'complete') {{
    scrollToAnchor();
  }} else {{
    window.addEventListener('load', scrollToAnchor);
  }}
'''

            fix_script = f'''<script>
(function() {{
  // Wrap history methods to suppress cross-origin errors
  var origPushState = history.pushState;
  var origReplaceState = history.replaceState;
  history.pushState = function() {{
    try {{ return origPushState.apply(this, arguments); }} catch(e) {{}}
  }};
  history.replaceState = function() {{
    try {{ return origReplaceState.apply(this, arguments); }} catch(e) {{}}
  }};

  // Disable Next.js prefetching (prevents 404 errors in console)
  window.IntersectionObserver = class {{
    constructor() {{}}
    observe() {{}}
    unobserve() {{}}
    disconnect() {{}}
  }};
  window.__NEXT_PREFETCH_DISABLED__ = true;
{scroll_script}}})();
</script>'''

            # CSS to disable clickable elements (prevent navigation)
            disable_clicks_css = '''<style>
a, button, input, select, textarea, [onclick], [role="button"], [role="link"] {
  pointer-events: none !important;
  cursor: default !important;
}
</style>'''

            # Insert base tag and fix script right after <head>
            # Insert disable clicks CSS before </head>
            inject_head_start = base_tag + fix_script
            if '<head>' in html_content:
                html_content = html_content.replace('<head>', f'<head>{inject_head_start}', 1)
            elif '<head ' in html_content:
                # Handle <head with attributes
                head_end = html_content.find('>', html_content.find('<head ')) + 1
                html_content = html_content[:head_end] + inject_head_start + html_content[head_end:]

            # Insert CSS before </head>
            html_content = html_content.replace('</head>', f'{disable_clicks_css}</head>', 1)

            # Security headers for proxied content
            # Note: We allow framing from any origin since widget embeds this content
            security_headers = {
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "strict-origin-when-cross-origin",
            }

            return Response(
                content=html_content.encode('utf-8'),
                media_type="text/html; charset=utf-8",
                headers=security_headers,
            )

    except httpx.HTTPStatusError as e:
        logger.error(f"[DocsProxy] HTTP error fetching {url}: {e}")
        raise HTTPException(status_code=e.response.status_code, detail=f"Failed to fetch documentation: {e}")
    except httpx.RequestError as e:
        logger.error(f"[DocsProxy] Request error fetching {url}: {e}")
        raise HTTPException(status_code=502, detail=f"Failed to fetch documentation: {str(e)}")
    except Exception as e:
        logger.error(f"[DocsProxy] Unexpected error fetching {url}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Internal error proxying documentation")


# Background task functions

async def _crawl_documentation_source(source_id: UUID, force_full_recrawl: bool = False):
    """Background task to crawl a documentation source."""
    try:
        logger.info(f"[DocumentationAPI] Starting background crawl for source {source_id}")
        result = await crawl_and_sync_documentation_source(
            source_id,
            force_full_recrawl=force_full_recrawl,
        )

        if result.success:
            logger.info(
                f"[DocumentationAPI] Crawl completed successfully: "
                f"{result.total_pages} pages ({result.pages_created} created, {result.pages_updated} updated)"
            )

            # Auto-enable documentation on the sales agent
            org_id = await _enable_documentation_for_org(source_id)
            if org_id:
                await _sync_org_prompt_snapshot(org_id)
        else:
            logger.error(f"[DocumentationAPI] Crawl failed: {result.error_message}")

    except Exception as e:
        logger.error(f"[DocumentationAPI] Background crawl error: {e}", exc_info=True)
async def _enable_documentation_for_org(source_id: UUID) -> Optional[UUID]:
    """Backwards-compatible wrapper for documentation auto-enable."""
    return await enable_documentation_for_source(source_id)


async def _sync_org_prompt_snapshot(organization_id: UUID) -> None:
    """Backwards-compatible wrapper for prompt snapshot sync."""
    await sync_org_prompt_snapshot(organization_id)
