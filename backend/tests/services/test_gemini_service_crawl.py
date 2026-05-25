from services.gemini_service import GeminiService


def test_select_best_candidate_prefers_real_pricing_page():
    urls = [
        "https://gem.com",
        "https://gem.com/product",
        "https://gem.com/pricing",
        "https://gem.com/customers",
    ]

    selected = GeminiService._select_best_candidate(urls, ["pricing", "plans"])

    assert selected == "https://gem.com/pricing"


def test_discover_company_pages_uses_discovered_links_over_hash_fallback(monkeypatch):
    service = GeminiService.__new__(GeminiService)

    monkeypatch.setattr(
        service,
        "_discover_sitemap_urls",
        lambda base_url: [
            "https://gem.com/pricing",
            "https://gem.com/security",
            "https://gem.com/customers",
        ],
    )
    monkeypatch.setattr(service, "_fetch_html", lambda url: "<html></html>")
    monkeypatch.setattr(
        service,
        "_extract_internal_links",
        lambda html, base_url: [
            "https://gem.com/about",
            "https://gem.com/integrations",
        ],
    )

    selected = service._discover_company_pages("https://gem.com")

    assert selected["homepage"] == "https://gem.com"
    assert selected["pricing"] == "https://gem.com/pricing"
    assert selected["security"] == "https://gem.com/security"
    assert selected["integrations"] == "https://gem.com/integrations"
    assert all("#pricing" not in url for url in selected.values())


class _FakeExaResult:
    def __init__(self, url: str, text: str, subpages=None):
        self.url = url
        self.text = text
        self.subpages = subpages or []


class _FakeExaResponse:
    def __init__(self, results):
        self.results = results


class _FakeExa:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get_contents(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def test_crawl_company_pages_prefers_exa_when_coverage_is_sufficient(monkeypatch):
    service = GeminiService.__new__(GeminiService)
    service.exa = _FakeExa(
        _FakeExaResponse(
            [
                _FakeExaResult(
                    url="https://gem.com",
                    text="Homepage " * 100,
                    subpages=[
                        {"url": "https://gem.com/pricing", "text": "Pricing " * 100, "title": "Pricing"},
                        {"url": "https://gem.com/product/platform-overview", "text": "Product " * 100, "title": "Platform Overview"},
                    ],
                )
            ]
        )
    )
    monkeypatch.setattr(service, "_discover_company_pages", lambda base_url: {"homepage": base_url})
    monkeypatch.setattr(service, "_fetch_visible_page_text", lambda url: "")
    monkeypatch.setattr(service, "_extract_page_text_with_gemini", lambda url: "")

    result = service.crawl_company_pages("gem.com")

    assert "homepage" in result
    assert "pricing" in result
    assert "product" in result
    assert service.exa.calls[0]["subpages"] == service.EXA_SUBPAGES
    assert service.exa.calls[0]["subpage_target"] == service.EXA_SUBPAGE_TARGET


def test_crawl_company_pages_falls_back_when_exa_coverage_is_weak(monkeypatch):
    service = GeminiService.__new__(GeminiService)
    service.exa = _FakeExa(
        _FakeExaResponse(
            [
                _FakeExaResult(
                    url="https://gem.com",
                    text="short",
                    subpages=[],
                )
            ]
        )
    )
    monkeypatch.setattr(service, "_discover_company_pages", lambda base_url: {"homepage": base_url, "pricing": f"{base_url}/pricing"})
    monkeypatch.setattr(service, "_fetch_visible_page_text", lambda url: "Fetched " * 100)
    monkeypatch.setattr(service, "_extract_page_text_with_gemini", lambda url: "")

    result = service.crawl_company_pages("gem.com")

    assert result["homepage"].startswith("Fetched")
    assert result["pricing"].startswith("Fetched")
