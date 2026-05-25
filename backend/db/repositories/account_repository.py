"""
AccountRepository — account-level analytics operations.

Aggregates are recomputed from source-of-truth tables (people_profiles,
session_sales_summary -> session_recordings) on every upsert. No hand-
maintained counters; no drift.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import and_, case, func, select, text

from ..models.account import Account
from ..models.people_profile import PeopleProfile
from ..models.session_recording import SessionRecording
from ..models.session_sales_summary import SessionSalesSummary
from .base_repository import BaseRepository


# ─── Health computation (SQL CASE expressions) ────────────────────────────────
#
# Bands derive from a weighted score. Score is internal-only (never returned
# from the API); only the band string is exposed. Total weight = 100.
#   Recency:   35   (last_seen_at recency)
#   Intent:    25   (high_intent_users / total_users)
#   Engagement:20   (total_sessions / total_users)
#   Coverage:  10   (total_users)
#   Outcome:   10   (booked + qualified ratios)
#
# Hard override: last_seen_at NULL -> neutral. The 30-day staleness is
# already baked into the score (recency component drops to 0 past 30
# days), so no extra cliff is needed.

def _build_health_band_expr(now_expr=None):
    """Return a SQLAlchemy expression that computes the health_band for the Account row."""
    now_expr = now_expr if now_expr is not None else func.now()

    # Recency (35)
    recency = case(
        (Account.last_seen_at.is_(None), 0),
        (Account.last_seen_at >= now_expr - text("interval '7 days'"), 35),
        (Account.last_seen_at >= now_expr - text("interval '14 days'"), 25),
        (Account.last_seen_at >= now_expr - text("interval '30 days'"), 10),
        else_=0,
    )

    # Intent ratio (25). Cast to float to avoid integer division.
    intent_ratio = func.coalesce(
        Account.high_intent_users * 1.0 / func.nullif(Account.total_users, 0), 0.0
    )
    intent = case(
        (Account.total_users == 0, 0),
        (intent_ratio >= 0.40, 25),
        (intent_ratio >= 0.20, 15),
        (intent_ratio >= 0.05, 8),
        else_=0,
    )

    # Engagement depth (20)
    engagement_ratio = func.coalesce(
        Account.total_sessions * 1.0 / func.nullif(Account.total_users, 0), 0.0
    )
    engagement = case(
        (Account.total_users == 0, 0),
        (engagement_ratio >= 5, 20),
        (engagement_ratio >= 3, 14),
        (engagement_ratio >= 2, 8),
        (engagement_ratio >= 1, 4),
        else_=0,
    )

    # Coverage (10)
    coverage = case(
        (Account.total_users >= 5, 10),
        (Account.total_users >= 3, 7),
        (Account.total_users == 2, 4),
        (Account.total_users == 1, 1),
        else_=0,
    )

    # Outcome — booked component (up to 6)
    booked_ratio = func.coalesce(
        Account.booked_sessions * 1.0 / func.nullif(Account.total_sessions, 0), 0.0
    )
    booked_pts = case(
        (Account.total_sessions == 0, 0),
        (booked_ratio >= 0.20, 6),
        (booked_ratio >= 0.05, 4),
        (Account.booked_sessions > 0, 2),
        else_=0,
    )

    # Outcome — qualified component (up to 4)
    qualified_ratio = func.coalesce(
        Account.qualified_users * 1.0 / func.nullif(Account.total_users, 0), 0.0
    )
    qualified_pts = case(
        (Account.total_users == 0, 0),
        (qualified_ratio >= 0.30, 4),
        (qualified_ratio >= 0.10, 2),
        else_=0,
    )

    score = recency + intent + engagement + coverage + booked_pts + qualified_pts

    # Hard override: empty accounts -> neutral. Score-only banding past that.
    return case(
        (Account.last_seen_at.is_(None), "neutral"),
        (score >= 60, "hot"),
        (score >= 30, "warm"),
        else_="neutral",
    ).label("health_band")


# Sortable columns expressed in SQL. Health uses the same expression we add to
# the SELECT clause; everything else is a direct Account column.
def _sort_column(sort_by: str, health_band_expr):
    if sort_by == "health_band":
        # We sort by the *score-aware* ordering. Map each band to a numeric
        # rank so DESC = healthiest first.
        rank = case(
            (health_band_expr == "hot", 3),
            (health_band_expr == "warm", 2),
            else_=1,  # neutral
        )
        return rank
    if sort_by == "total_users":
        return Account.total_users
    if sort_by == "total_sessions":
        return Account.total_sessions
    if sort_by == "high_intent_users":
        return Account.high_intent_users
    # default
    return Account.last_seen_at


class AccountRepository(BaseRepository[Account]):
    """Repository for Account operations."""

    def __init__(self, session):
        super().__init__(session, Account)

    # ─── Lookups ──────────────────────────────────────────────────────────────

    async def get_by_org_and_domain(
        self, org_id: str, account_domain: str
    ) -> Optional[Account]:
        normalized = (account_domain or "").strip().lower()
        if not normalized:
            return None
        return await self.find_one(
            {"organization_id": org_id, "account_domain": normalized}
        )

    # ─── Aggregate recompute ─────────────────────────────────────────────────

    async def _compute_people_aggregates(
        self, org_id: str, account_domain: str
    ) -> Dict[str, Any]:
        """Aggregate from people_profiles for this (org, domain)."""
        query = select(
            func.count().label("total_users"),
            func.coalesce(func.sum(PeopleProfile.total_sessions), 0).label("total_sessions"),
            func.coalesce(func.sum(PeopleProfile.total_time_spent_seconds), 0).label("total_time"),
            func.count().filter(PeopleProfile.buying_intent == "high").label("high_intent_users"),
            func.count().filter(
                func.coalesce(
                    PeopleProfile.updated_qualification_status,
                    PeopleProfile.qualification_status,
                )
                == "qualified"
            ).label("qualified_users"),
            func.max(PeopleProfile.last_seen_at).label("last_seen_at"),
        ).where(
            and_(
                PeopleProfile.organization_id == org_id,
                PeopleProfile.account_domain == account_domain,
            )
        )
        result = await self.session.execute(query)
        row = result.one()
        return {
            "total_users": int(row.total_users or 0),
            "total_sessions": int(row.total_sessions or 0),
            "total_time_spent_seconds": int(row.total_time or 0),
            "high_intent_users": int(row.high_intent_users or 0),
            "qualified_users": int(row.qualified_users or 0),
            "last_seen_at": row.last_seen_at,
        }

    async def _compute_booked_sessions(
        self, org_id: str, account_domain: str
    ) -> int:
        """
        Booked sessions for this account.

        Join chain: session_sales_summary -> session_recordings -> people_profiles
        joined by (organization_id, normalized email), filtered by
        people_profiles.account_domain. The application populates
        people_profiles.account_domain with the registrable domain via
        tldextract, so SQL never needs to do PSL extraction.
        """
        query = (
            select(func.count())
            .select_from(SessionSalesSummary)
            .join(
                SessionRecording,
                SessionSalesSummary.session_recording_id == SessionRecording.id,
            )
            .join(
                PeopleProfile,
                and_(
                    PeopleProfile.organization_id == SessionRecording.organization_id,
                    func.lower(func.trim(SessionRecording.email)) == PeopleProfile.email,
                ),
            )
            .where(
                and_(
                    SessionRecording.organization_id == org_id,
                    PeopleProfile.account_domain == account_domain,
                    SessionSalesSummary.booked_status == "booked",
                )
            )
        )
        result = await self.session.execute(query)
        return int(result.scalar_one() or 0)

    async def upsert_after_session(
        self, org_id: str, account_domain: str
    ) -> Account:
        """
        Find-or-create an account row, recompute its denormalized aggregates
        from source, and return the row. Idempotent.
        """
        normalized_domain = (account_domain or "").strip().lower()
        if not normalized_domain:
            raise ValueError("account_domain cannot be empty")

        # Recompute aggregates BEFORE writing, so a failure leaves the row in
        # its prior state instead of half-updated.
        people_agg = await self._compute_people_aggregates(org_id, normalized_domain)
        booked = await self._compute_booked_sessions(org_id, normalized_domain)

        existing = await self.get_by_org_and_domain(org_id, normalized_domain)
        if existing is None:
            # Insert. enrichment_status defaults to 'pending'.
            account = Account(
                organization_id=org_id,
                account_domain=normalized_domain,
                total_users=people_agg["total_users"],
                total_sessions=people_agg["total_sessions"],
                booked_sessions=booked,
                total_time_spent_seconds=people_agg["total_time_spent_seconds"],
                high_intent_users=people_agg["high_intent_users"],
                qualified_users=people_agg["qualified_users"],
                last_seen_at=people_agg["last_seen_at"],
            )
            self.session.add(account)
            await self.session.flush()
            return account

        # Update aggregates only — never overwrite enrichment fields here.
        existing.total_users = people_agg["total_users"]
        existing.total_sessions = people_agg["total_sessions"]
        existing.booked_sessions = booked
        existing.total_time_spent_seconds = people_agg["total_time_spent_seconds"]
        existing.high_intent_users = people_agg["high_intent_users"]
        existing.qualified_users = people_agg["qualified_users"]
        if people_agg["last_seen_at"]:
            # Source-of-truth recompute can only move forward; if max() comes
            # back NULL (no people rows yet) preserve the prior value.
            existing.last_seen_at = people_agg["last_seen_at"]
        await self.session.flush()
        return existing

    # ─── Filters / list / count ──────────────────────────────────────────────

    def _build_filter_conditions(
        self, org_id: str, filters: Optional[Dict[str, Any]] = None
    ):
        conditions = [Account.organization_id == org_id]
        if not filters:
            return conditions

        if filters.get("search"):
            term = f"%{filters['search']}%"
            conditions.append(
                func.coalesce(Account.company_name, "").ilike(term)
                | Account.account_domain.ilike(term)
            )

        if filters.get("min_users") is not None:
            try:
                min_users = int(filters["min_users"])
                conditions.append(Account.total_users >= min_users)
            except (TypeError, ValueError):
                # Boundary already validates; this is defensive only.
                pass

        if filters.get("date_from"):
            conditions.append(Account.last_seen_at >= filters["date_from"])
        if filters.get("date_to"):
            conditions.append(Account.last_seen_at <= filters["date_to"])

        return conditions

    async def get_accounts_list(
        self,
        org_id: str,
        filters: Optional[Dict[str, Any]] = None,
        sort_by: str = "last_seen_at",
        sort_direction: str = "desc",
        limit: int = 50,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        """
        Return a list of dicts (account row + computed health_band).
        We return dicts, not ORM rows, because the response includes the
        SQL-computed health_band that doesn't live on the model.
        """
        conditions = self._build_filter_conditions(org_id, filters)
        health_expr = _build_health_band_expr()

        # Apply health filter at the outer level (it depends on the computed
        # expression, so we wrap the base select in a subquery).
        base = (
            select(Account, health_expr.label("health_band"))
            .where(and_(*conditions))
        )

        if filters and filters.get("health"):
            health_values = [v.strip() for v in filters["health"].split(",") if v.strip()]
            if health_values:
                base = base.where(_build_health_band_expr().in_(health_values))

        sort_col = _sort_column(sort_by, _build_health_band_expr())
        if (sort_direction or "desc").lower() == "asc":
            base = base.order_by(sort_col.asc().nullslast())
        else:
            base = base.order_by(sort_col.desc().nullslast())

        base = base.limit(limit).offset(offset)

        result = await self.session.execute(base)
        rows = result.all()

        out: List[Dict[str, Any]] = []
        for row in rows:
            account: Account = row[0]
            band: str = row[1]
            d = account.to_dict()
            d["health_band"] = band
            out.append(d)
        return out

    async def get_account_with_health(
        self,
        org_id: str,
        account_domain: str,
    ) -> Optional[Dict[str, Any]]:
        """Return one account row + computed health_band (or None if missing)."""
        normalized = (account_domain or "").strip().lower()
        if not normalized:
            return None

        health_expr = _build_health_band_expr()
        query = (
            select(Account, health_expr.label("health_band"))
            .where(
                and_(
                    Account.organization_id == org_id,
                    Account.account_domain == normalized,
                )
            )
            .limit(1)
        )
        result = await self.session.execute(query)
        row = result.first()
        if row is None:
            return None
        account: Account = row[0]
        d = account.to_dict()
        d["health_band"] = row[1]
        return d

    async def get_accounts_count(
        self,
        org_id: str,
        filters: Optional[Dict[str, Any]] = None,
    ) -> int:
        conditions = self._build_filter_conditions(org_id, filters)

        if filters and filters.get("health"):
            # Need the computed expression to filter on health, so count from
            # a subquery that includes it.
            health_values = [v.strip() for v in filters["health"].split(",") if v.strip()]
            if health_values:
                inner = (
                    select(Account.id, _build_health_band_expr().label("hb"))
                    .where(and_(*conditions))
                    .subquery()
                )
                query = select(func.count()).select_from(inner).where(
                    inner.c.hb.in_(health_values)
                )
                result = await self.session.execute(query)
                return int(result.scalar_one() or 0)

        query = (
            select(func.count())
            .select_from(Account)
            .where(and_(*conditions))
        )
        result = await self.session.execute(query)
        return int(result.scalar_one() or 0)

    # ─── Metrics ─────────────────────────────────────────────────────────────

    def _metrics_query(self, org_id: str, date_from=None, date_to=None):
        conditions = [Account.organization_id == org_id]
        if date_from:
            conditions.append(Account.last_seen_at >= date_from)
        if date_to:
            conditions.append(Account.last_seen_at <= date_to)

        return select(
            func.count().label("total_accounts"),
            func.coalesce(func.avg(Account.total_users), 0).label("avg_users_per_account"),
            func.coalesce(func.sum(Account.high_intent_users), 0).label("total_high_intent_users"),
            func.coalesce(func.sum(Account.qualified_users), 0).label("total_qualified_users"),
        ).where(and_(*conditions))

    @staticmethod
    def _pct_change(current: float, previous: float) -> Optional[float]:
        if previous == 0:
            return 100.0 if current > 0 else None
        return round(((current - previous) / previous) * 100, 1)

    async def get_metrics(
        self,
        org_id: str,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Return current-period metrics with period-over-period % change."""
        # Normalise date bounds so the current and previous windows are
        # always the same width — avoids comparing all-time totals against
        # a narrow 30-day slice.
        now = datetime.now(timezone.utc)
        if date_from and date_to:
            pass  # both provided — use as-is
        elif date_from:
            date_to = now
        elif date_to:
            date_from = date_to - timedelta(days=30)
        else:
            date_to = now
            date_from = now - timedelta(days=30)

        delta = date_to - date_from
        prev_to = date_from
        prev_from = date_from - delta

        result = await self.session.execute(self._metrics_query(org_id, date_from, date_to))
        row = result.one()

        metrics: Dict[str, Any] = {
            "total_accounts": int(row.total_accounts or 0),
            "avg_users_per_account": round(float(row.avg_users_per_account or 0.0), 1),
            "total_high_intent_users": int(row.total_high_intent_users or 0),
            "total_qualified_users": int(row.total_qualified_users or 0),
            "total_accounts_change": None,
            "avg_users_per_account_change": None,
            "total_high_intent_users_change": None,
            "total_qualified_users_change": None,
        }

        prev_result = await self.session.execute(
            self._metrics_query(org_id, prev_from, prev_to)
        )
        prev = prev_result.one()

        metrics["total_accounts_change"] = self._pct_change(
            metrics["total_accounts"], int(prev.total_accounts or 0)
        )
        metrics["avg_users_per_account_change"] = self._pct_change(
            metrics["avg_users_per_account"], round(float(prev.avg_users_per_account or 0.0), 1)
        )
        metrics["total_high_intent_users_change"] = self._pct_change(
            metrics["total_high_intent_users"], int(prev.total_high_intent_users or 0)
        )
        metrics["total_qualified_users_change"] = self._pct_change(
            metrics["total_qualified_users"], int(prev.total_qualified_users or 0)
        )
        return metrics

    # ─── Per-account user list ───────────────────────────────────────────────

    async def get_users_for_account(
        self,
        org_id: str,
        account_domain: str,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[PeopleProfile], int]:
        """Return PeopleProfile rows for this account (engagement-ordered) + total."""
        normalized_domain = (account_domain or "").strip().lower()

        base_conditions = [
            PeopleProfile.organization_id == org_id,
            PeopleProfile.account_domain == normalized_domain,
        ]

        list_q = (
            select(PeopleProfile)
            .where(and_(*base_conditions))
            .order_by(
                PeopleProfile.total_sessions.desc().nullslast(),
                PeopleProfile.last_seen_at.desc().nullslast(),
            )
            .limit(limit)
            .offset(offset)
        )
        list_result = await self.session.execute(list_q)
        users = list(list_result.scalars().all())

        count_q = (
            select(func.count())
            .select_from(PeopleProfile)
            .where(and_(*base_conditions))
        )
        count_result = await self.session.execute(count_q)
        total = int(count_result.scalar_one() or 0)

        return users, total

    # ─── Backfill helpers (used by scripts/backfill_account_domain.py) ───────

    async def list_distinct_org_domain_pairs(
        self,
        organization_id: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Tuple[str, str]]:
        """
        List all distinct (organization_id, account_domain) pairs from
        people_profiles where account_domain is populated. Used by the backfill
        script's "create accounts" pass.
        """
        conditions = [PeopleProfile.account_domain.isnot(None)]
        if organization_id:
            conditions.append(PeopleProfile.organization_id == organization_id)

        query = (
            select(PeopleProfile.organization_id, PeopleProfile.account_domain)
            .where(and_(*conditions))
            .group_by(PeopleProfile.organization_id, PeopleProfile.account_domain)
            .order_by(PeopleProfile.organization_id, PeopleProfile.account_domain)
        )
        if limit is not None:
            query = query.limit(limit)

        result = await self.session.execute(query)
        return [(str(org_id), domain) for org_id, domain in result.all()]
