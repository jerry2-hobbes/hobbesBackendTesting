"""
Localization terminology service.

Builds a prompt section that instructs the agent to use region-appropriate
terminology based on the caller's detected location.
"""

from typing import Any, Dict, List, Optional
import logging
import re

logger = logging.getLogger(__name__)

# ISO 3166-1 alpha-2 country code → display name (for prompt readability)
COUNTRY_DISPLAY_NAMES: Dict[str, str] = {
    "AU": "Australia",
    "GB": "United Kingdom",
    "US": "United States",
    "CA": "Canada",
    "NZ": "New Zealand",
    "IE": "Ireland",
    "ZA": "South Africa",
    "IN": "India",
    "SG": "Singapore",
}

# BCP-47 locale prefix → ISO country code
_LOCALE_TO_COUNTRY: Dict[str, str] = {
    "en-au": "AU",
    "en-gb": "GB",
    "en-us": "US",
    "en-ca": "CA",
    "en-nz": "NZ",
    "en-ie": "IE",
    "en-za": "ZA",
    "en-in": "IN",
    "en-sg": "SG",
}


def resolve_country_code(
    user_locale: Optional[str] = None,
    geo_country: Optional[str] = None,
) -> Optional[str]:
    """Resolve the best country code from available signals.

    Preference order:
    1. Explicit locale from the browser (e.g. ``en-AU`` → ``AU``)
    2. IP-based geo country code
    """
    if user_locale:
        normalized = user_locale.strip().lower()
        # Try full match first (e.g. en-AU)
        country = _LOCALE_TO_COUNTRY.get(normalized)
        if country:
            return country
        # Try extracting the region subtag (e.g. en-AU → AU)
        match = re.match(r"^[a-z]{2,3}-([a-z]{2})$", normalized, re.IGNORECASE)
        if match:
            return match.group(1).upper()

    if geo_country:
        return geo_country.strip().upper()

    return None


def build_localization_terminology_section(
    geo_country: Optional[str] = None,
    user_locale: Optional[str] = None,
    terminology_bank: Optional[Dict[str, Any]] = None,
) -> str:
    """Build a prompt section with region-specific terminology guidance.

    Args:
        geo_country: ISO country code from IP geolocation (e.g. ``"AU"``).
        user_locale: BCP-47 locale from the browser (e.g. ``"en-AU"``).
        terminology_bank: The org's terminology bank (country → entries list).

    Returns:
        Formatted prompt section string, or empty string if no relevant
        terminology is found.
    """
    country_code = resolve_country_code(user_locale, geo_country)
    if not country_code:
        return ""

    if not terminology_bank:
        return ""

    entries: Optional[List[Dict[str, Any]]] = terminology_bank.get(country_code)
    if not entries:
        return ""

    country_name = COUNTRY_DISPLAY_NAMES.get(country_code, country_code)

    lines = [
        f"\n\n## 🌏 Regional Terminology ({country_name})",
        f"The user is located in **{country_name}**. Use the following regional terminology:",
        "",
    ]

    for entry in entries:
        term = entry.get("term", "").strip()
        if not term:
            continue
        context = entry.get("context", "")
        if context:
            lines.append(f"- **{term}** — {context}")
        else:
            lines.append(f"- **{term}**")

    return "\n".join(lines)
