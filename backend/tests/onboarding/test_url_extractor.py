import pytest

from onboarding.services.url_extractor import UrlContentExtractor


class _FakeContentResult:
    def __init__(self, *, title: str, text: str, summary: str):
        self.title = title
        self.text = text
        self.summary = summary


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


@pytest.mark.asyncio
async def test_url_extractor_uses_exa_livecrawl_preferred(monkeypatch):
    extractor = UrlContentExtractor.__new__(UrlContentExtractor)
    extractor.exa = _FakeExa(
        _FakeExaResponse(
            [
                _FakeContentResult(
                    title="Pricing",
                    text="Pricing page content",
                    summary="Pricing summary",
                )
            ]
        )
    )

    async def _fake_extract_facets(text: str, title: str):
        return {"document_type": "landing_page", "summary": "Facet summary", "product": {"name": title}}

    monkeypatch.setattr(extractor, "_extract_facets_from_text", _fake_extract_facets)

    result = await extractor.extract_url_content("https://example.com/pricing")

    assert result["extracted_content"]["title"] == "Pricing"
    assert result["extracted_content"]["summary"] == "Facet summary"
    assert extractor.exa.calls[0]["livecrawl"] == "preferred"
    assert extractor.exa.calls[0]["livecrawl_timeout"] == 15000


@pytest.mark.asyncio
async def test_url_extractor_falls_back_when_exa_missing(monkeypatch):
    extractor = UrlContentExtractor.__new__(UrlContentExtractor)
    extractor.exa = None

    async def _fake_fallback(url: str):
        return {"extracted_content": {"url": url, "text": "fallback"}, "facets": {}}

    monkeypatch.setattr(extractor, "_extract_fallback", _fake_fallback)

    result = await extractor.extract_url_content("https://example.com")

    assert result["extracted_content"]["text"] == "fallback"
