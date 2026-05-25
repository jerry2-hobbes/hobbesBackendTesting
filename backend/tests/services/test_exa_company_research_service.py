import json
from services.exa_company_research_service import ExaCompanyResearchService


class _FakeResult:
    def __init__(self, *, title: str = "", url: str = "", summary=None, highlights=None):
        self.title = title
        self.url = url
        self.summary = summary
        self.highlights = highlights or []


class _FakeResponse:
    def __init__(self, results):
        self.results = results


class _FakeExa:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def search_and_contents(self, query: str, **kwargs):
        self.calls.append((query, kwargs))
        next_response = self._responses.pop(0)
        if isinstance(next_response, Exception):
            raise next_response
        return next_response


def test_research_company_uses_structured_summary_when_available():
    service = ExaCompanyResearchService()
    service.exa = _FakeExa(
        [
            _FakeResponse(
                [
                    _FakeResult(
                        title="OpenAI | API Platform",
                        summary=json.dumps(
                            {
                                "company_name": "OpenAI",
                                "what_they_do": "AI platform for text, vision, and voice products.",
                                "who_they_sell_to": "Developers and enterprises building AI apps.",
                                "industry": "B2B SaaS / AI",
                                "primary_users": "Developers and product teams",
                                "product_type": "API/platform",
                                "tone_hints": "technical, professional",
                            }
                        ),
                    )
                ]
            )
        ]
    )

    result = service.research_company_from_domain("https://www.openai.com/about")

    assert result is not None
    assert result["company_name"] == "OpenAI"
    assert result["domain"] == "openai.com"
    assert result["research_successful"] is True

    _, call_kwargs = service.exa.calls[0]
    assert call_kwargs["type"] == "fast"
    assert call_kwargs["num_results"] == 2
    assert call_kwargs["livecrawl"] == "never"
    assert call_kwargs["include_domains"] == ["openai.com", "www.openai.com"]
    assert "For product_type return exactly one of" in call_kwargs["summary"]["query"]
    assert (
        call_kwargs["summary"]["schema"]["properties"]["product_type"]["enum"]
        == ExaCompanyResearchService.ALLOWED_PRODUCT_TYPES
    )


def test_research_company_falls_back_to_highlights_when_summary_missing():
    service = ExaCompanyResearchService()
    service.exa = _FakeExa(
        [
            _FakeResponse(
                [
                    _FakeResult(
                        title="Acme Platform | Workflow Automation",
                        highlights=[
                            "Acme provides SaaS workflow automation software for enterprise operations teams.",
                            "Built for operations managers and IT leaders at mid-market companies.",
                        ],
                    )
                ]
            )
        ]
    )

    result = service.research_company_from_domain("acme.com")

    assert result is not None
    assert result["company_name"] == "Acme Platform"
    assert result["what_they_do"].startswith("Acme provides SaaS workflow automation")
    assert result["who_they_sell_to"].startswith("Built for operations managers")
    assert result["industry"] == "B2B SaaS"
    assert result["product_type"] == "Not specified"
    assert result["domain"] == "acme.com"


def test_research_company_returns_none_without_api_client():
    service = ExaCompanyResearchService()
    service.exa = None

    assert service.research_company_from_domain("example.com") is None


def test_research_company_uses_fast_even_if_env_requests_instant(monkeypatch):
    monkeypatch.setenv("EXA_COMPANY_RESEARCH_TYPE", "instant")

    service = ExaCompanyResearchService()
    service.exa = _FakeExa(
        [
            _FakeResponse(
                [
                    _FakeResult(
                        title="OpenAI | API Platform",
                        summary=json.dumps(
                            {
                                "company_name": "OpenAI",
                                "what_they_do": "AI platform.",
                                "who_they_sell_to": "Developers and enterprises.",
                                "industry": "B2B SaaS / AI",
                            }
                        ),
                    )
                ]
            ),
        ]
    )

    result = service.research_company_from_domain("openai.com")

    assert result is not None
    assert result["company_name"] == "OpenAI"
    assert service.exa.calls[0][1]["type"] == "fast"


def test_research_company_uses_exa_product_type_verbatim():
    service = ExaCompanyResearchService()
    service.exa = _FakeExa(
        [
            _FakeResponse(
                [
                    _FakeResult(
                        title="Hobbes - On-Demand, Conversational Demos",
                        summary=json.dumps(
                            {
                                "company_name": "Hobbes",
                                "what_they_do": "On-demand product demos.",
                                "who_they_sell_to": "Sales teams and buyers.",
                                "industry": "Technology/SaaS",
                                "product_type": "Conversational demos",
                            }
                        ),
                    )
                ]
            )
        ]
    )

    result = service.research_company_from_domain("hihobbes.com")

    assert result is not None
    assert result["product_type"] == "Conversational demos"


def test_research_company_expands_num_results_when_primary_pass_has_no_candidate():
    service = ExaCompanyResearchService()
    service.exa = _FakeExa(
        [
            _FakeResponse([]),
            _FakeResponse([]),
            _FakeResponse(
                [
                    _FakeResult(
                        title="OpenAI | API Platform",
                        summary=json.dumps(
                            {
                                "company_name": "OpenAI",
                                "what_they_do": "AI platform.",
                                "who_they_sell_to": "Developers and enterprises.",
                                "industry": "B2B SaaS / AI",
                                "product_type": "API/platform",
                            }
                        ),
                    )
                ]
            ),
        ]
    )

    result = service.research_company_from_domain("openai.com")

    assert result is not None
    assert result["company_name"] == "OpenAI"
    assert len(service.exa.calls) == 3
    assert service.exa.calls[0][1]["num_results"] == 2
    assert service.exa.calls[1][1]["num_results"] == 2
    assert service.exa.calls[2][1]["num_results"] == 4


def test_research_company_penalizes_legal_pages_for_brand_identity():
    service = ExaCompanyResearchService()
    service.exa = _FakeExa(
        [
            _FakeResponse(
                [
                    _FakeResult(
                        title="Hobbes - Self-Improving Agents for Demos",
                        url="https://www.hihobbes.com/privacy-policy",
                        summary=json.dumps(
                            {
                                "company_name": "Syra Ventures, Inc.",
                                "what_they_do": "Collects and shares information for website visitors.",
                                "who_they_sell_to": "Website visitors and customers.",
                                "industry": "Not specified",
                                "primary_users": "customers, end users",
                                "product_type": "Not specified",
                                "is_website_owner": True,
                            }
                        ),
                    ),
                    _FakeResult(
                        title="Hobbes - Self-Improving Agents for Demos",
                        url="https://www.hihobbes.com/case-studies/hyperspell",
                        summary=json.dumps(
                            {
                                "company_name": "Hobbes",
                                "what_they_do": "Self-improving agents for demos.",
                                "who_they_sell_to": "B2B software companies.",
                                "industry": "B2B SaaS",
                                "product_type": "SaaS application",
                                "is_website_owner": True,
                            }
                        ),
                    ),
                ]
            )
        ]
    )

    result = service.research_company_from_domain("hihobbes.com")

    assert result is not None
    assert result["company_name"] == "Hobbes"
