"""
Utilities for account-domain extraction.

Centralizes the email -> registrable-domain logic used by Accounts. Reuses the
free-provider list from `email_checker.service` so the two modules can never
drift, and applies the corporate alias map (e.g. facebook.com -> meta.com) so
sibling brands collapse into one account.

The tldextract instance is configured to use the bundled Public Suffix List
snapshot only — no network access — so request-path calls are deterministic.
"""
from __future__ import annotations

import logging
import re
from typing import Optional

import tldextract

# Reuse static constants only. We deliberately do NOT call validate_email() —
# that path performs DNS lookups and is not safe on the request hot path.
from email_checker.service import FALLBACK_FREE_PROVIDERS, CORPORATE_DOMAINS

logger = logging.getLogger(__name__)

# Module-level tldextract singleton.
#   suffix_list_urls=()      -> never fetch PSL from network
#   fallback_to_snapshot=True -> always use the bundled PSL snapshot
#   cache_dir=False           -> do not write cache files at runtime
_TLD_EXTRACT = tldextract.TLDExtract(
    suffix_list_urls=(),
    fallback_to_snapshot=True,
    cache_dir=False,
)


# Loose syntactic check; we do NOT do DNS validation here. Strict-enough to
# reject obvious garbage, lenient-enough not to reject international addresses
# we can still parse.
_EMAIL_SHAPE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def extract_account_domain(email: Optional[str]) -> Optional[str]:
    """
    Compute the registrable account domain from an email address.

    Returns None when the email cannot be mapped to a corporate account:
      - Email is missing / malformed
      - Domain is missing (no `@`, or no TLD)
      - Domain is a free email provider (gmail.com, outlook.com, etc.) — those
        people stay in `people_profiles` but do not roll up to any account.

    Subdomain rollup:
      - emea.salesforce.com  -> salesforce.com
      - mail.support.acme.io -> acme.io

    Corporate alias collapse:
      - facebook.com / instagram.com / whatsapp.com -> meta.com
      - tiktok.com -> bytedance.com
      (See email_checker.service.CORPORATE_DOMAINS for the full map.)
    """
    if not email:
        return None

    candidate = email.strip().lower()
    if not candidate or not _EMAIL_SHAPE.match(candidate):
        return None

    try:
        extracted = _TLD_EXTRACT(candidate.split("@", 1)[1])
    except Exception as exc:
        # tldextract should never raise with the offline config, but guard
        # defensively so a malformed input cannot break the upsert path.
        logger.warning("tldextract failed for email %r: %s", email, exc)
        return None

    # `registered_domain` returns "" when the input has no recognized suffix
    # (e.g. localhost, raw IPs, completely garbage strings). Treat as None.
    registrable = (extracted.registered_domain or "").lower()
    if not registrable:
        return None

    # Free providers do not form accounts.
    if registrable in FALLBACK_FREE_PROVIDERS:
        return None

    # Corporate alias collapse — preserve any explicit canonical mapping.
    canonical = CORPORATE_DOMAINS.get(registrable)
    if canonical:
        return canonical

    return registrable
