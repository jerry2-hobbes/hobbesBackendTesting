"""Unit tests for accounts.utils.extract_account_domain."""
from __future__ import annotations

import pytest

from accounts.utils import extract_account_domain


@pytest.mark.parametrize(
    "email,expected",
    [
        # Plain corporate domain
        ("alice@salesforce.com", "salesforce.com"),
        # Subdomain rollup
        ("bob@emea.salesforce.com", "salesforce.com"),
        ("carol@mail.support.salesforce.com", "salesforce.com"),
        # Multi-part TLD (PSL)
        ("dave@bbc.co.uk", "bbc.co.uk"),
        ("erin@team.example.com.au", "example.com.au"),
        # Corporate alias collapse (CORPORATE_DOMAINS map)
        ("frank@facebook.com", "meta.com"),
        ("grace@instagram.com", "meta.com"),
        ("heidi@whatsapp.com", "meta.com"),
        ("ivan@tiktok.com", "bytedance.com"),
        # Whitespace + casing
        ("  Judy@Acme.IO  ", "acme.io"),
    ],
)
def test_returns_registrable_domain_for_corporate_emails(email, expected):
    assert extract_account_domain(email) == expected


@pytest.mark.parametrize(
    "email",
    [
        "user@gmail.com",
        "user@yahoo.com",
        "user@outlook.com",
        "user@hotmail.com",
        "user@icloud.com",
        "user@proton.me",
        "user@aol.com",
    ],
)
def test_returns_none_for_free_providers(email):
    assert extract_account_domain(email) is None


@pytest.mark.parametrize(
    "email",
    [
        None,
        "",
        "   ",
        "no-at-sign",
        "missing-tld@localhost",
        "@no-local.com",
        "two@@at-signs.com",
    ],
)
def test_returns_none_for_malformed_input(email):
    assert extract_account_domain(email) is None
