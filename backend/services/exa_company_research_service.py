"""Company research service powered by Exa search."""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Optional
from urllib.parse import urlparse

from exa_py import Exa

logger = logging.getLogger(__name__)


class ExaCompanyResearchService:
    """Research company context from a domain using Exa search."""

    SEARCH_TYPE = "fast"
    PRIMARY_NUM_RESULTS = 2
    EXPANDED_NUM_RESULTS = 4
    HIGHLIGHTS_PER_URL = 2
    HIGHLIGHT_SENTENCES = 2
    PREVIEW_MAX_CHARS = 220
    ALLOWED_PRODUCT_TYPES = [
        "SaaS application",
        "API/platform",
        "marketplace",
        "agency/services",
        "e-commerce",
        "content/media",
        "hardware",
        "Not specified",
    ]

    def __init__(self) -> None:
        api_key = os.getenv("EXA_API_KEY")
        self.exa: Exa | None = Exa(api_key=api_key) if api_key else None
        self.search_type = self.SEARCH_TYPE
        self.primary_num_results = self.PRIMARY_NUM_RESULTS
        self.expanded_num_results = self.EXPANDED_NUM_RESULTS
        self.highlights_per_url = self.HIGHLIGHTS_PER_URL
        self.highlight_sentences = self.HIGHLIGHT_SENTENCES

        if not api_key:
            logger.warning("EXA_API_KEY not found; Exa company research is disabled")

    def research_company_from_domain(self, domain: str) -> dict[str, Any] | None:
        """Return structured company context for a domain, or None on failure."""
        if not self.exa:
            return None

        normalized_domain = self._normalize_domain(domain)
        include_domains = self._candidate_domains(normalized_domain)
        # Use a focused query that targets the company's own identity pages
        # (homepage, about page) rather than blog posts or case studies that
        # may mention other companies prominently.
        query = (
            f"site:{normalized_domain} about company who we are what we do"
        )

        try:
            logger.info(
                "[EXA_RESEARCH] Starting company research for domain=%s type=%s",
                normalized_domain,
                self.search_type,
            )
            response = self._search(
                query,
                include_domains,
                self.search_type,
                self.primary_num_results,
                domain_hint=normalized_domain,
                allow_unfiltered_fallback=False,
            )
            self._log_full_response(normalized_domain, response)
            self._log_search_results(normalized_domain, response.results)

            candidate = self._extract_best_summary(
                response.results, domain=normalized_domain
            )
            if not candidate:
                logger.info(
                    "[EXA_RESEARCH] No structured summary candidate for %s; falling back to highlights",
                    normalized_domain,
                )
                candidate = self._extract_from_highlights(response.results, normalized_domain)
            if (
                not candidate
                and self.expanded_num_results > self.primary_num_results
            ):
                logger.info(
                    "[EXA_RESEARCH] No candidate in primary pass for %s; expanding num_results to %d",
                    normalized_domain,
                    self.expanded_num_results,
                )
                expanded_response = self._search(
                    query,
                    include_domains,
                    self.search_type,
                    self.expanded_num_results,
                    domain_hint=normalized_domain,
                )
                self._log_full_response(normalized_domain, expanded_response)
                self._log_search_results(normalized_domain, expanded_response.results)
                candidate = self._extract_best_summary(
                    expanded_response.results, domain=normalized_domain
                )
                if not candidate:
                    candidate = self._extract_from_highlights(
                        expanded_response.results,
                        normalized_domain,
                    )
            if not candidate:
                logger.warning("[EXA_RESEARCH] No usable Exa candidate for %s", normalized_domain)
                return None

            candidate["domain"] = normalized_domain
            candidate["research_successful"] = True
            logger.info(
                "[EXA_RESEARCH] Selected candidate for %s: %s",
                normalized_domain,
                self._to_preview(candidate),
            )
            return candidate
        except Exception as exc:
            logger.error("Exa company research failed for %s: %s", normalized_domain, exc)
            return None

    def _search(
        self,
        query: str,
        include_domains: list[str],
        search_type: str,
        num_results: int,
        domain_hint: Optional[str] = None,
        allow_unfiltered_fallback: bool = True,
    ) -> Any:
        logger.info(
            "[EXA_RESEARCH] Search request query=%s include_domains=%s num_results=%d",
            self._truncate(query),
            include_domains,
            num_results,
        )
        response = self._search_and_contents(
            query=query,
            search_type=search_type,
            include_domains=include_domains,
            num_results=num_results,
            domain_hint=domain_hint,
        )
        if not response.results:
            # Fallback: try a simpler homepage-focused query with domain filter.
            logger.info(
                "[EXA_RESEARCH] No results for query=%s; retrying with homepage-focused query",
                self._truncate(query),
            )
            homepage_query = f"{domain_hint or include_domains[0]}"
            response = self._search_and_contents(
                query=homepage_query,
                search_type=search_type,
                include_domains=include_domains,
                num_results=num_results,
                domain_hint=domain_hint,
            )
        if not response.results and allow_unfiltered_fallback:
            # Last resort: unfiltered search.  Results that describe the wrong
            # company will be rejected downstream by the is_website_owner check
            # in _extract_best_summary() / _extract_from_highlights().
            logger.info(
                "[EXA_RESEARCH] No domain-filtered results; trying unfiltered search",
            )
            response = self._search_and_contents(
                query=query,
                search_type=search_type,
                include_domains=None,
                num_results=num_results,
                domain_hint=domain_hint,
            )
        return response

    def _search_and_contents(
        self,
        query: str,
        search_type: str,
        include_domains: Optional[list[str]] = None,
        num_results: int = 2,
        domain_hint: Optional[str] = None,
    ) -> Any:
        # Anchor the summary prompt on the company that OWNS the website,
        # not any partner, customer, or case-study company mentioned on the page.
        domain_anchor = ""
        if domain_hint:
            domain_anchor = (
                f"The website domain is {domain_hint}. "
                "Extract information ONLY about the company that OWNS and "
                "operates this website. Do NOT extract information about "
                "partner companies, customers, case studies, or portfolio "
                "companies mentioned on the page. "
            )
        params: dict[str, Any] = {
            "type": search_type,
            "num_results": num_results,
            "text": False,
            "livecrawl": "never",
            "highlights": {
                "query": (
                    "company name, what they do, target customers, "
                    "primary users, industry"
                ),
                "num_sentences": self.highlight_sentences,
                "highlights_per_url": self.highlights_per_url,
            },
            "summary": {
                "query": (
                    f"{domain_anchor}"
                    "Extract factual company profile fields for the company "
                    "that owns this website: company_name, "
                    "what_they_do, who_they_sell_to, industry, primary_users, "
                    "product_type. For product_type return exactly one of: "
                    "SaaS application, API/platform, marketplace, agency/services, "
                    "e-commerce, content/media, hardware, Not specified. "
                    "Use 'Not specified' when absent."
                ),
                "schema": self._summary_schema(),
            },
        }
        if include_domains:
            params["include_domains"] = include_domains
        return self.exa.search_and_contents(query, **params)

    def _log_search_results(self, domain: str, results: list[Any]) -> None:
        logger.info("[EXA_RESEARCH] Received %d result(s) for %s", len(results), domain)
        for idx, result in enumerate(results):
            summary = self._parse_summary(getattr(result, "summary", None))
            summary_preview = self._to_preview(summary) if summary else None
            highlights = getattr(result, "highlights", []) or []
            first_highlight = highlights[0] if highlights else None
            logger.info(
                "[EXA_RESEARCH] Result %d title=%s url=%s summary=%s first_highlight=%s",
                idx,
                self._truncate(getattr(result, "title", "")),
                self._truncate(getattr(result, "url", "")),
                self._truncate(summary_preview),
                self._truncate(first_highlight),
            )

    def _log_full_response(self, domain: str, response: Any) -> None:
        payload = {
            "autoprompt_string": getattr(response, "autoprompt_string", None),
            "resolved_search_type": getattr(response, "resolved_search_type", None),
            "auto_date": getattr(response, "auto_date", None),
            "context": getattr(response, "context", None),
            "cost_dollars": getattr(response, "cost_dollars", None),
            "results": [],
        }
        for result in getattr(response, "results", []) or []:
            payload["results"].append(
                {
                    "id": getattr(result, "id", None),
                    "url": getattr(result, "url", None),
                    "title": getattr(result, "title", None),
                    "score": getattr(result, "score", None),
                    "published_date": getattr(result, "published_date", None),
                    "author": getattr(result, "author", None),
                    "image": getattr(result, "image", None),
                    "favicon": getattr(result, "favicon", None),
                    "subpages": getattr(result, "subpages", None),
                    "extras": getattr(result, "extras", None),
                    "text": getattr(result, "text", None),
                    "highlights": getattr(result, "highlights", None),
                    "highlight_scores": getattr(result, "highlight_scores", None),
                    "summary": getattr(result, "summary", None),
                }
            )

        logger.info(
            "[EXA_RESEARCH] Full response for %s: %s",
            domain,
            json.dumps(payload, ensure_ascii=True, default=str),
        )

    @classmethod
    def _to_preview(cls, data: Any) -> str:
        try:
            return cls._truncate(json.dumps(data, ensure_ascii=True, sort_keys=True))
        except Exception:
            return cls._truncate(str(data))

    @classmethod
    def _truncate(cls, value: Any, max_chars: Optional[int] = None) -> str:
        text = "" if value is None else str(value)
        limit = max_chars or cls.PREVIEW_MAX_CHARS
        if len(text) <= limit:
            return text
        return f"{text[:limit]}..."

    @staticmethod
    def _summary_schema() -> dict[str, Any]:
        return {
            "description": "Structured company profile extracted from search results",
            "type": "object",
            "properties": {
                "company_name": {"type": "string"},
                "what_they_do": {"type": "string"},
                "who_they_sell_to": {"type": "string"},
                "industry": {"type": "string"},
                "primary_users": {"type": "string"},
                "product_type": {
                    "type": "string",
                    "enum": ExaCompanyResearchService.ALLOWED_PRODUCT_TYPES,
                },
                "is_website_owner": {
                    "type": "boolean",
                    "description": (
                        "True if the extracted company is the owner/operator of "
                        "this website domain. False if the company is a customer, "
                        "partner, case study subject, or portfolio company "
                        "mentioned on the page but does NOT own the website."
                    ),
                },
            },
            "required": [
                "company_name",
                "what_they_do",
                "who_they_sell_to",
                "industry",
                "is_website_owner",
            ],
            "additionalProperties": False,
        }

    @staticmethod
    def _candidate_domains(domain: str) -> list[str]:
        if domain.startswith("www."):
            return [domain, domain[4:]]
        return [domain, f"www.{domain}"]

    @staticmethod
    def _normalize_domain(raw: str) -> str:
        value = (raw or "").strip().lower()
        if not value:
            return value
        if "://" not in value:
            value = f"https://{value}"
        parsed = urlparse(value)
        host = parsed.netloc or parsed.path
        host = host.split("/")[0].split(":")[0]
        return host[4:] if host.startswith("www.") else host

    @staticmethod
    def _clean_text(value: Any, default: Optional[str] = None) -> Optional[str]:
        if value is None:
            return default
        text = str(value).strip()
        if not text:
            return default
        lowered = text.lower()
        if lowered in {"not specified", "n/a", "none", "null", "unknown"}:
            return default
        return text

    def _extract_best_summary(
        self, results: list[Any], domain: Optional[str] = None
    ) -> dict[str, Any] | None:
        best: dict[str, Any] | None = None
        best_score = -1

        for result in results:
            parsed = self._parse_summary(getattr(result, "summary", None))
            if not parsed:
                continue

            # If Exa's LLM says this company doesn't own the website, skip entirely
            if not parsed.get("is_website_owner", True):
                logger.info(
                    "[EXA_RESEARCH] Candidate %r is not website owner for %s — skipping",
                    parsed.get("company_name"),
                    domain,
                )
                continue

            normalized = self._normalize_candidate(parsed)
            score = self._candidate_score(normalized)

            # Boost score for results from homepage or about pages
            url = getattr(result, "url", "") or ""
            score += self._url_relevance_bonus(url)

            if score > best_score:
                best = normalized
                best_score = score

        return best if best_score > 0 else None

    def _normalize_candidate(self, data: dict[str, Any]) -> dict[str, Any]:
        return {
            "company_name": self._clean_text(data.get("company_name"), "Unknown"),
            "what_they_do": self._clean_text(data.get("what_they_do"), "Not specified"),
            "who_they_sell_to": self._clean_text(
                data.get("who_they_sell_to"), "Not specified"
            ),
            "industry": self._clean_text(data.get("industry"), "Not specified"),
            "primary_users": self._clean_text(data.get("primary_users")),
            "product_type": self._clean_text(data.get("product_type"), "Not specified"),
        }

    @staticmethod
    def _candidate_score(data: dict[str, Any]) -> int:
        score = 0
        if data.get("company_name") and data["company_name"] != "Unknown":
            score += 2
        if data.get("what_they_do") and data["what_they_do"] != "Not specified":
            score += 2
        if data.get("who_they_sell_to") and data["who_they_sell_to"] != "Not specified":
            score += 2
        if data.get("industry") and data["industry"] != "Not specified":
            score += 2
        if data.get("primary_users"):
            score += 1
        if data.get("product_type") and data["product_type"] != "Not specified":
            score += 1
        return score

    @staticmethod
    def _url_relevance_bonus(url: str) -> int:
        """Give a score bonus to URLs that are likely identity pages (homepage, about)."""
        if not url:
            return 0
        path = urlparse(url).path.strip("/").lower()
        # Homepage (empty path) is the most authoritative source for company identity
        if not path or path in ("index.html", "index.htm"):
            return 3
        # About pages are highly authoritative
        if re.match(r"^(about|about-us|company|who-we-are)(/.*)?$", path):
            return 2
        # Legal/support pages often surface the registered entity instead of
        # the public product/company identity.
        if re.match(
            r"^(privacy|privacy-policy|terms|terms-of-service|legal|cookie|cookies|security)(/.*)?$",
            path,
        ):
            return -5
        # Blog posts, case studies, news often mention other companies
        if re.match(r"^(blog|news|press|case-stud|customer|portfolio)", path):
            return -2
        return 0

    def _extract_from_highlights(
        self,
        results: list[Any],
        domain: str,
    ) -> dict[str, Any] | None:
        if not results:
            return None

        # Filter results: skip those where Exa's LLM flagged the company as
        # NOT the website owner.  Results with no parseable summary are kept
        # (optimistic — they typically come from domain-filtered searches).
        owner_results: list[Any] = []
        for result in results:
            summary = self._parse_summary(getattr(result, "summary", None))
            if summary and not summary.get("is_website_owner", True):
                logger.info(
                    "[EXA_RESEARCH] Highlights: skipping result %s (not website owner)",
                    self._truncate(getattr(result, "url", "")),
                )
                continue
            owner_results.append(result)

        if not owner_results:
            owner_results = results  # Fall back to all results if everything was filtered

        highlights: list[str] = []
        for result in owner_results:
            for item in getattr(result, "highlights", []) or []:
                text = self._clean_text(item)
                if text:
                    highlights.append(text)

        # Try to get company name from the best result title, preferring
        # homepage/about pages.
        company_name: str | None = None
        for result in sorted(
            owner_results,
            key=lambda r: self._url_relevance_bonus(getattr(r, "url", "") or ""),
            reverse=True,
        ):
            title = self._clean_text(getattr(result, "title", "")) or ""
            candidate_name = self._company_name_from_title(title)
            if candidate_name:
                company_name = candidate_name
                break

        if not company_name:
            # Fallback: derive a readable name from the domain itself
            company_name = self._readable_name_from_domain(domain)

        what_they_do = highlights[0] if highlights else "Not specified"
        who_they_sell_to = self._guess_who_they_sell_to(highlights)
        joined_text = " ".join(highlights).lower()

        return {
            "company_name": company_name,
            "what_they_do": what_they_do,
            "who_they_sell_to": who_they_sell_to,
            "industry": self._guess_industry(joined_text),
            "primary_users": self._guess_primary_users(highlights),
            "product_type": "Not specified",
        }

    @staticmethod
    def _parse_summary(summary: Any) -> dict[str, Any] | None:
        if isinstance(summary, dict):
            return summary
        if isinstance(summary, str):
            stripped = summary.strip()
            if not stripped:
                return None
            try:
                parsed = json.loads(stripped)
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None
        return None

    @staticmethod
    def _company_name_from_title(title: str) -> str | None:
        if not title:
            return None
        for separator in (" | ", " - ", " — ", ": "):
            if separator in title:
                candidate = title.split(separator)[0].strip()
                if candidate:
                    return candidate
        return title

    @staticmethod
    def _readable_name_from_domain(domain: str) -> str:
        """Derive a human-readable company name from a domain.

        Examples:
            sequoiacap.com  -> Sequoiacap
            my-company.io   -> My Company
            openai.com      -> Openai
        """
        base = domain.split(".")[0]
        # Replace hyphens/underscores with spaces and title-case
        readable = re.sub(r"[-_]+", " ", base).strip().title()
        return readable or domain

    @staticmethod
    def _guess_who_they_sell_to(highlights: list[str]) -> str:
        best_snippet: str | None = None
        best_score = -1
        for snippet in highlights:
            lowered = snippet.lower()
            score = 0
            if lowered.startswith(
                ("built for", "designed for", "ideal for", "used by", "for ")
            ):
                score += 3
            if any(
                keyword in lowered
                for keyword in (
                    "customer",
                    "customers",
                    "businesses",
                    "teams",
                    "organizations",
                    "enterprise",
                    "mid-market",
                    "small business",
                    "smb",
                )
            ):
                score += 2
            if any(keyword in lowered for keyword in ("provides", "platform", "software")):
                score -= 1
            if score > best_score:
                best_score = score
                best_snippet = snippet
        if best_snippet and best_score > 0:
            return best_snippet
        return "Not specified"

    @staticmethod
    def _guess_primary_users(highlights: list[str]) -> Optional[str]:
        role_keywords = (
            "sales",
            "marketer",
            "developer",
            "engineer",
            "manager",
            "operator",
            "support",
            "analyst",
        )
        for snippet in highlights:
            lowered = snippet.lower()
            if any(keyword in lowered for keyword in role_keywords):
                return snippet
        return None

    @staticmethod
    def _guess_industry(text: str) -> str:
        if "healthcare" in text:
            return "B2B SaaS / Healthcare"
        if "fintech" in text or "financial" in text:
            return "B2B SaaS / FinTech"
        if "e-commerce" in text or "ecommerce" in text:
            return "E-commerce"
        if "construction" in text:
            return "B2B SaaS / Construction Tech"
        if "education" in text or "edtech" in text:
            return "B2B SaaS / EdTech"
        if "saas" in text or "software" in text:
            return "B2B SaaS"
        return "Not specified"

_EXA_COMPANY_RESEARCH_SERVICE: ExaCompanyResearchService | None = None


def get_exa_company_research_service() -> ExaCompanyResearchService:
    """Get or create singleton ExaCompanyResearchService."""
    global _EXA_COMPANY_RESEARCH_SERVICE
    if _EXA_COMPANY_RESEARCH_SERVICE is None:
        _EXA_COMPANY_RESEARCH_SERVICE = ExaCompanyResearchService()
    return _EXA_COMPANY_RESEARCH_SERVICE
