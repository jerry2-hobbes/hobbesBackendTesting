"""
URL normalization and safety checks for Demo Studio browser navigation.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse


DISALLOWED_HOSTNAMES = {
    "localhost",
    "metadata",
    "metadata.google.internal",
}

DISALLOWED_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
)


def normalize_public_browser_url(url: str | None) -> str | None:
    if url is None:
        return None

    normalized = url.strip()
    if not normalized:
        return None
    if "://" not in normalized:
        normalized = f"https://{normalized}"

    parsed = urlparse(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("URL must be a valid http or https URL.")

    hostname = parsed.hostname
    if not hostname:
        raise ValueError("URL must include a hostname.")

    lowered_hostname = hostname.lower()
    if lowered_hostname in DISALLOWED_HOSTNAMES or lowered_hostname.endswith(DISALLOWED_SUFFIXES):
        raise ValueError("URL must target a public host.")

    try:
        host_ip = ipaddress.ip_address(lowered_hostname)
    except ValueError:
        return normalized

    if (
        host_ip.is_private
        or host_ip.is_loopback
        or host_ip.is_link_local
        or host_ip.is_multicast
        or host_ip.is_reserved
        or host_ip.is_unspecified
    ):
        raise ValueError("URL must target a public host.")

    return normalized
