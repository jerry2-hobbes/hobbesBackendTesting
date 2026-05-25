"""Unit tests for accounts.schemas validation."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from accounts.schemas import (
    AccountsListQuery,
    HealthBand,
    SortBy,
    SortDirection,
    normalize_account_domain,
)


def test_accounts_list_query_defaults():
    q = AccountsListQuery()
    assert q.limit == 50
    assert q.offset == 0
    assert q.sort_by == SortBy.LAST_SEEN_AT
    assert q.sort_direction == SortDirection.DESC


def test_accounts_list_query_rejects_limit_above_200():
    with pytest.raises(ValueError):
        AccountsListQuery(limit=201)


def test_accounts_list_query_rejects_min_users_below_one():
    with pytest.raises(ValueError):
        AccountsListQuery(min_users=0)


def test_accounts_list_query_rejects_invalid_health_value():
    with pytest.raises(ValueError):
        AccountsListQuery(health="hot,frozen")


def test_accounts_list_query_accepts_valid_health_csv():
    q = AccountsListQuery(health="hot,warm")
    assert q.health == "hot,warm"


def test_accounts_list_query_rejects_inverted_date_range():
    now = datetime.now(timezone.utc)
    earlier = now - timedelta(days=7)
    with pytest.raises(ValueError):
        AccountsListQuery(date_from=now, date_to=earlier)


def test_accounts_list_query_accepts_equal_dates():
    now = datetime.now(timezone.utc)
    q = AccountsListQuery(date_from=now, date_to=now)
    assert q.date_from == q.date_to


def test_normalize_account_domain_valid():
    assert normalize_account_domain("Salesforce.com") == "salesforce.com"
    assert normalize_account_domain("emea.salesforce.com") == "emea.salesforce.com"
    assert normalize_account_domain("  acme.io  ") == "acme.io"


@pytest.mark.parametrize(
    "raw",
    ["", "  ", "no-tld", ".starts-with-dot.com", "ends-with-dot.com.", "bad space.com"],
)
def test_normalize_account_domain_rejects_invalid(raw):
    with pytest.raises(ValueError):
        normalize_account_domain(raw)


def test_health_band_enum_values():
    assert {b.value for b in HealthBand} == {"hot", "warm", "neutral"}
