"""Tests for the localization terminology service."""

from voice_pipeline.services.localization import (
    build_localization_terminology_section,
    resolve_country_code,
)


class TestResolveCountryCode:
    def test_locale_preferred_over_geo(self):
        assert resolve_country_code(user_locale="en-AU", geo_country="US") == "AU"

    def test_geo_fallback(self):
        assert resolve_country_code(user_locale=None, geo_country="GB") == "GB"

    def test_none_when_nothing(self):
        assert resolve_country_code(user_locale=None, geo_country=None) is None

    def test_locale_case_insensitive(self):
        assert resolve_country_code(user_locale="en-au") == "AU"

    def test_unknown_locale_extracts_region(self):
        assert resolve_country_code(user_locale="fr-FR") == "FR"

    def test_bare_language_no_region(self):
        assert resolve_country_code(user_locale="en", geo_country=None) is None


class TestBuildLocalizationTerminologySection:
    BANK = {
        "AU": [
            {"term": "organisation", "context": "Use -isation/-ise spelling"},
            {"term": "mobile", "context": "Use instead of 'cell phone'"},
        ],
        "GB": [
            {"term": "colour"},
        ],
    }

    def test_returns_empty_when_no_country(self):
        assert build_localization_terminology_section(terminology_bank=self.BANK) == ""

    def test_returns_empty_when_no_bank(self):
        assert build_localization_terminology_section(geo_country="AU") == ""

    def test_returns_empty_when_country_not_in_bank(self):
        assert build_localization_terminology_section(
            geo_country="US", terminology_bank=self.BANK
        ) == ""

    def test_builds_section_for_au(self):
        section = build_localization_terminology_section(
            geo_country="AU", terminology_bank=self.BANK
        )
        assert "Australia" in section
        assert "**organisation**" in section
        assert "-isation/-ise spelling" in section
        assert "**mobile**" in section

    def test_builds_section_for_gb(self):
        section = build_localization_terminology_section(
            geo_country="GB", terminology_bank=self.BANK
        )
        assert "United Kingdom" in section
        assert "**colour**" in section

    def test_locale_overrides_geo(self):
        section = build_localization_terminology_section(
            geo_country="US",
            user_locale="en-AU",
            terminology_bank=self.BANK,
        )
        assert "Australia" in section

    def test_skips_empty_terms(self):
        bank = {"AU": [{"term": "", "context": "ignored"}, {"term": "mate"}]}
        section = build_localization_terminology_section(
            geo_country="AU", terminology_bank=bank
        )
        assert "mate" in section
        assert "ignored" not in section

    def test_term_without_context(self):
        bank = {"AU": [{"term": "arvo"}]}
        section = build_localization_terminology_section(
            geo_country="AU", terminology_bank=bank
        )
        assert "**arvo**" in section
        assert "—" not in section
