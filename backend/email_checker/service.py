import logging
import asyncio
import re
import time
from typing import Optional, Set

import httpx
import dns.asyncresolver

from .schemas import EmailCheckResponse

logger = logging.getLogger(__name__)

EMAIL_REGEX = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")

FREE_PROVIDER_URLS: tuple[str, ...] = (
    "https://raw.githubusercontent.com/Kikobeats/free-email-domains/master/domains.json",
    "https://raw.githubusercontent.com/willwhite/freemail/master/data/free.txt",
)
FREE_PROVIDER_REQUEST_TIMEOUT_SECONDS = 10.0
FREE_PROVIDER_SUCCESS_TTL_SECONDS = 24 * 60 * 60
FREE_PROVIDER_FAILURE_TTL_SECONDS = 60 * 60

DISPOSABLE_DOMAINS: Set[str] = {
    "mailinator.com", "guerrillamail.com", "10minutemail.com", "tempmail.org",
    "yopmail.com", "mailnesia.com", "tempmailo.com", "throwaway.email",
    "trashmail.com", "mailcatch.com", "dispostable.com", "maildrop.cc",
    "fakeinbox.com", "mailforspam.com", "mintemail.com", "sharklasers.com",
    "spam4.me", "tempinbox.com", "trbvm.com",
}

KNOWN_PERSONAL_DOMAINS: Set[str] = {
    "gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "live.com",
    "icloud.com", "yandex.ru", "yandex.com", "ya.ru", "ya.com",
    "mail.ru", "protonmail.com", "pm.me", "zoho.com",
}

FALLBACK_FREE_PROVIDERS: Set[str] = KNOWN_PERSONAL_DOMAINS | {
    "aol.com",
    "gmx.com",
    "gmx.de",
    "icloud.com",
    "me.com",
    "msn.com",
    "proton.me",
    "qq.com",
    "yahoo.co.jp",
    "ymail.com",
}

# Maps domain -> canonical corporate domain
CORPORATE_DOMAINS: dict[str, str] = {
    "google.com": "google.com",
    "microsoft.com": "microsoft.com",
    "apple.com": "apple.com",
    "meta.com": "meta.com",
    "facebook.com": "meta.com",
    "instagram.com": "meta.com",
    "whatsapp.com": "meta.com",
    "amazon.com": "amazon.com",
    "bytedance.com": "bytedance.com",
    "tiktok.com": "bytedance.com",
    "spotify.com": "spotify.com",
    "netflix.com": "netflix.com",
    "adobe.com": "adobe.com",
    "salesforce.com": "salesforce.com",
    "slack.com": "slack.com",
    "zoom.us": "zoom.us",
    "dropbox.com": "dropbox.com",
    "github.com": "github.com",
    "linkedin.com": "linkedin.com",
    "twitter.com": "twitter.com",
    "x.com": "twitter.com",
}

PROVIDER_NAMES: dict[str, str] = {
    "google.com": "Google",
    "microsoft.com": "Microsoft",
    "yahoo.com": "Yahoo",
    "apple.com": "Apple",
    "meta.com": "Meta",
    "amazon.com": "Amazon",
    "yandex-team.ru": "Yandex",
    "bytedance.com": "ByteDance",
    "spotify.com": "Spotify",
    "netflix.com": "Netflix",
    "adobe.com": "Adobe",
    "salesforce.com": "Salesforce",
    "slack.com": "Slack",
    "zoom.us": "Zoom",
    "dropbox.com": "Dropbox",
    "github.com": "GitHub",
    "linkedin.com": "LinkedIn",
    "twitter.com": "Twitter",
    "gmail.com": "Gmail",
    "outlook.com": "Outlook",
    "hotmail.com": "Hotmail",
    "live.com": "Live",
    "icloud.com": "iCloud",
    "facebook.com": "Facebook",
    "instagram.com": "Instagram",
    "whatsapp.com": "WhatsApp",
    "tiktok.com": "TikTok",
    "ya.ru": "Yandex",
    "yandex.ru": "Yandex",
    "yandex.com": "Yandex",
    "x.com": "Twitter",
}

# Module-level cache for downloaded free providers
_free_providers: Optional[Set[str]] = None
_free_providers_loaded_at: float = 0.0
_free_providers_load_succeeded: bool = False
_free_providers_lock = asyncio.Lock()


def _normalize_domains(domains: Set[str]) -> Set[str]:
    return {domain.strip().lower() for domain in domains if isinstance(domain, str) and domain.strip()}


def _parse_provider_payload(response: httpx.Response) -> Set[str]:
    content_type = response.headers.get("content-type", "").lower()
    payload_text = response.text.strip()

    if "json" in content_type or payload_text.startswith("[") or payload_text.startswith("{"):
        payload = response.json()
        if isinstance(payload, list):
            return _normalize_domains({item for item in payload if isinstance(item, str)})
        if isinstance(payload, dict):
            for key in ("domains", "providers", "data"):
                value = payload.get(key)
                if isinstance(value, list):
                    return _normalize_domains({item for item in value if isinstance(item, str)})
        raise ValueError("Unsupported JSON provider format")

    lines = set()
    for line in response.text.splitlines():
        domain = line.strip().lower()
        if not domain or domain.startswith("#"):
            continue
        lines.add(domain)
    return lines


async def _download_provider_domains(client: httpx.AsyncClient, url: str) -> Set[str]:
    response = await client.get(url)
    response.raise_for_status()
    providers = _parse_provider_payload(response)
    if not providers:
        raise ValueError("Provider source returned an empty domain list")
    return providers


def _cached_free_providers_is_fresh(now: float) -> bool:
    if _free_providers is None:
        return False
    ttl = (
        FREE_PROVIDER_SUCCESS_TTL_SECONDS
        if _free_providers_load_succeeded
        else FREE_PROVIDER_FAILURE_TTL_SECONDS
    )
    return (now - _free_providers_loaded_at) < ttl


async def _load_free_providers() -> Set[str]:
    global _free_providers, _free_providers_loaded_at, _free_providers_load_succeeded

    now = time.monotonic()
    if _cached_free_providers_is_fresh(now):
        return _free_providers

    async with _free_providers_lock:
        now = time.monotonic()
        if _cached_free_providers_is_fresh(now):
            return _free_providers

        async with httpx.AsyncClient(timeout=FREE_PROVIDER_REQUEST_TIMEOUT_SECONDS) as client:
            for url in FREE_PROVIDER_URLS:
                try:
                    providers = await _download_provider_domains(client, url)
                    _free_providers = providers
                    _free_providers_loaded_at = time.monotonic()
                    _free_providers_load_succeeded = True
                    logger.info("Loaded %d free email providers from %s", len(_free_providers), url)
                    return _free_providers
                except Exception as exc:
                    logger.warning("Failed to load free providers from %s: %s", url, exc)

        _free_providers = set(FALLBACK_FREE_PROVIDERS)
        _free_providers_loaded_at = time.monotonic()
        _free_providers_load_succeeded = False
        logger.warning(
            "Using fallback free provider list (%d domains) after all sources failed",
            len(_free_providers),
        )
        return _free_providers


def _get_provider_name(domain: str) -> str:
    if domain in PROVIDER_NAMES:
        return PROVIDER_NAMES[domain]
    if domain:
        return domain[0].upper() + domain[1:]
    return domain


def _get_provider_from_mx(mx_records: list[str]) -> str:
    for host in mx_records:
        host = host.lower()
        if "google" in host or "gmail" in host:
            return "Google"
        if any(k in host for k in ("outlook", "hotmail", "live", "microsoft")):
            return "Microsoft"
        if "yahoo" in host:
            return "Yahoo"
        if "yandex" in host:
            return "Yandex"
        if "apple" in host or "icloud" in host:
            return "Apple"
    return "Unknown"


def _build_dns_resolver() -> dns.asyncresolver.Resolver:
    resolver = dns.asyncresolver.Resolver()
    resolver.timeout = 2.0
    resolver.lifetime = 4.0
    return resolver


async def classify_email_fast(email: str) -> dict:
    """Fast email classification — no DNS lookups.

    For widget UX decisions only. Full validation happens during startCall.
    Returns: {"is_corporate": bool, "domain": str | None}
    """
    if not EMAIL_REGEX.match(email):
        return {"is_corporate": False, "domain": None}

    parts = email.split("@")
    if len(parts) != 2:
        return {"is_corporate": False, "domain": None}
    domain = parts[1].lower()

    # Disposable → not corporate
    if domain in DISPOSABLE_DOMAINS:
        return {"is_corporate": False, "domain": domain}

    # Personal (from cached GitHub lists + hardcoded fallback) → not corporate
    free_providers = await _load_free_providers()
    if domain in free_providers or domain in KNOWN_PERSONAL_DOMAINS:
        return {"is_corporate": False, "domain": domain}

    # Everything else → treat as corporate for UX purposes
    return {"is_corporate": True, "domain": domain}


async def validate_email(email: str) -> EmailCheckResponse:
    result = {
        "email": email,
        "valid": False,
        "syntax_valid": False,
        "domain_valid": False,
        "mx_records_found": False,
        "provider_name": "",
        "provider_type": "unknown",
        "is_disposable": False,
        "is_corporate": False,
        "is_personal": False,
        "corporate_domain": None,
        "message": "",
    }

    # Step 1: Syntax validation
    if not EMAIL_REGEX.match(email):
        result["message"] = "Invalid email syntax"
        return EmailCheckResponse(**result)
    result["syntax_valid"] = True

    # Extract domain
    parts = email.split("@")
    if len(parts) != 2:
        result["message"] = "Invalid email format"
        return EmailCheckResponse(**result)
    domain = parts[1].lower()

    # Step 2: Disposable check
    if domain in DISPOSABLE_DOMAINS:
        result["is_disposable"] = True
        result["provider_type"] = "disposable"
        result["message"] = "Disposable email detected"
        return EmailCheckResponse(**result)

    # Step 3: Personal check
    free_providers = await _load_free_providers()
    if domain in free_providers or domain in KNOWN_PERSONAL_DOMAINS:
        result["is_personal"] = True
        result["provider_type"] = "personal"
        result["provider_name"] = _get_provider_name(domain)
        result["message"] = "Personal email detected"

    # Step 4: Corporate check
    if domain in CORPORATE_DOMAINS and not result["is_personal"]:
        result["is_corporate"] = True
        result["provider_type"] = "corporate"
        result["corporate_domain"] = CORPORATE_DOMAINS[domain]
        if not result["provider_name"]:
            result["provider_name"] = _get_provider_name(CORPORATE_DOMAINS[domain])
        if not result["message"]:
            result["message"] = "Corporate email detected"

    # Step 5: DNS MX/A record lookup
    mx_hosts: list[str] = []
    resolver = _build_dns_resolver()
    try:
        mx_answers = await resolver.resolve(domain, "MX")
        mx_hosts = [str(r.exchange) for r in mx_answers]
        result["mx_records_found"] = True
        result["domain_valid"] = True
    except Exception:
        try:
            await resolver.resolve(domain, "A")
            result["domain_valid"] = True
        except Exception:
            result["message"] = "Domain has no MX or A records"

    # Step 6: Provider name from MX records
    if not result["provider_name"] and mx_hosts:
        result["provider_name"] = _get_provider_from_mx(mx_hosts)
    if not result["provider_name"] or result["provider_name"] == "Unknown":
        result["provider_name"] = domain

    # Step 7: Final classification
    if result["provider_type"] == "unknown":
        if result["is_personal"]:
            result["provider_type"] = "personal"
        elif result["is_disposable"]:
            result["provider_type"] = "disposable"
        elif (
            domain not in free_providers
            and domain not in KNOWN_PERSONAL_DOMAINS
            and not result["is_disposable"]
            and result["domain_valid"]
        ):
            result["provider_type"] = "corporate"
            result["is_corporate"] = True
        else:
            result["provider_type"] = "unknown"

    result["valid"] = (
        result["syntax_valid"] and result["domain_valid"] and not result["is_disposable"]
    )
    if not result["message"]:
        if result["is_corporate"]:
            result["message"] = "Corporate email detected"
        elif result["is_personal"]:
            result["message"] = "Personal email detected"
        else:
            result["message"] = "Email validation successful"

    return EmailCheckResponse(**result)
