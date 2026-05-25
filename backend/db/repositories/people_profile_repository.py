"""
PeopleProfile repository with person-level analytics operations.
"""

from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any, List
from sqlalchemy import select, func, and_, or_
from .base_repository import BaseRepository
from ..models.people_profile import PeopleProfile

# Lazy import inside the function so this module stays loadable in test
# environments that don't have the accounts module on the path. See
# upsert_after_session().


# Intent ranking for "keep highest" logic
_INTENT_RANK = {"high": 1, "medium": 2, "low": 3, "none": 4}


class PeopleProfileRepository(BaseRepository[PeopleProfile]):
    """Repository for PeopleProfile operations."""

    def __init__(self, session):
        super().__init__(session, PeopleProfile)

    async def get_by_org_and_email(self, org_id: str, email: str) -> Optional[PeopleProfile]:
        """Get a people profile by organization and email."""
        normalized = email.strip().lower()
        return await self.find_one({"organization_id": org_id, "email": normalized})

    async def upsert_after_session(
        self,
        org_id: str,
        email: str,
        session_data: Dict[str, Any],
    ) -> PeopleProfile:
        """
        Create or update a people profile after session analysis completes.

        Args:
            org_id: Organization UUID string
            email: Already-normalized email address
            session_data: Dict with keys:
                - last_seen_at: datetime
                - duration_seconds: int or None
                - source: utm_source string or None
                - location: "City, Country" or None
                - qualification_status: str or None
                - buying_intent: str or None
        """
        normalized = email.strip().lower()
        existing = await self.get_by_org_and_email(org_id, normalized)

        last_seen = session_data.get("last_seen_at")
        duration = session_data.get("duration_seconds") or 0
        source = session_data.get("source")
        location = session_data.get("location")
        qual_status = session_data.get("qualification_status")
        intent = session_data.get("buying_intent")
        name = session_data.get("name")
        phone = session_data.get("phone")
        business = session_data.get("business")

        # Compute the registrable account domain for this email. Returns None
        # for free providers (gmail/outlook/etc.) — those people stay in
        # people_profiles but do not roll up to any account. Lazy import to
        # avoid creating a hard dependency from this repo on the accounts
        # module (also keeps existing test fixtures unchanged).
        try:
            from accounts.utils import extract_account_domain  # type: ignore
            account_domain = extract_account_domain(normalized)
        except Exception:
            account_domain = None

        if existing:
            # Update existing profile
            existing.total_sessions = (existing.total_sessions or 0) + 1
            existing.total_time_spent_seconds = (existing.total_time_spent_seconds or 0) + duration

            if last_seen and (not existing.last_seen_at or last_seen > existing.last_seen_at):
                existing.last_seen_at = last_seen

            if source:
                existing.last_source = source
            if location:
                existing.last_location = location
            if qual_status:
                existing.qualification_status = qual_status
            if name and not existing.name:
                existing.name = name
            if phone and not existing.phone:
                existing.phone = phone
            if business and not existing.business:
                existing.business = business

            # Keep highest intent
            if intent:
                current_rank = _INTENT_RANK.get(existing.buying_intent, 99)
                new_rank = _INTENT_RANK.get(intent, 99)
                if new_rank < current_rank:
                    existing.buying_intent = intent

            # Populate account_domain on existing rows that don't have it
            # yet (e.g. created before the Accounts feature shipped). Once
            # set, leave it alone — the domain is deterministic from email.
            if account_domain and not getattr(existing, "account_domain", None):
                existing.account_domain = account_domain

            await self.session.flush()
            return existing
        else:
            # Create new profile
            profile = PeopleProfile(
                organization_id=org_id,
                email=normalized,
                name=name,
                phone=phone,
                business=business,
                total_sessions=1,
                first_seen_at=last_seen,
                last_seen_at=last_seen,
                total_time_spent_seconds=duration,
                first_source=source,
                last_source=source,
                last_location=location,
                qualification_status=qual_status,
                buying_intent=intent,
                account_domain=account_domain,
            )
            self.session.add(profile)
            await self.session.flush()
            return profile

    def _build_filters(self, org_id: str, filters: Optional[Dict[str, Any]] = None):
        """Build SQLAlchemy filter conditions from a filters dict."""
        conditions = [PeopleProfile.organization_id == org_id]

        if not filters:
            return conditions

        if filters.get("search"):
            conditions.append(PeopleProfile.email.ilike(f"%{filters['search']}%"))

        if filters.get("buying_intent"):
            values = [v.strip() for v in filters["buying_intent"].split(",") if v.strip()]
            if values:
                conditions.append(PeopleProfile.buying_intent.in_(values))

        if filters.get("qualification_status"):
            values = [v.strip() for v in filters["qualification_status"].split(",") if v.strip()]
            if values:
                conditions.append(
                    func.coalesce(
                        PeopleProfile.updated_qualification_status,
                        PeopleProfile.qualification_status,
                    ).in_(values)
                )

        if filters.get("source"):
            conditions.append(PeopleProfile.last_source.ilike(f"%{filters['source']}%"))

        if filters.get("date_from"):
            conditions.append(PeopleProfile.last_seen_at >= filters["date_from"])

        if filters.get("date_to"):
            conditions.append(PeopleProfile.last_seen_at <= filters["date_to"])

        return conditions

    async def get_people_list(
        self,
        org_id: str,
        filters: Optional[Dict[str, Any]] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[PeopleProfile]:
        """Get paginated list of people profiles with filters."""
        conditions = self._build_filters(org_id, filters)
        query = (
            select(PeopleProfile)
            .where(and_(*conditions))
            .order_by(PeopleProfile.last_seen_at.desc().nullslast())
            .limit(limit)
            .offset(offset)
        )
        result = await self.session.execute(query)
        return result.scalars().all()

    async def get_people_count(
        self,
        org_id: str,
        filters: Optional[Dict[str, Any]] = None,
    ) -> int:
        """Get total count of people profiles matching filters."""
        conditions = self._build_filters(org_id, filters)
        query = select(func.count()).select_from(PeopleProfile).where(and_(*conditions))
        result = await self.session.execute(query)
        return result.scalar_one()

    def _metrics_query(self, org_id: str, date_from=None, date_to=None):
        """Build the aggregate metrics query for a given period."""
        conditions = [PeopleProfile.organization_id == org_id]
        if date_from:
            conditions.append(PeopleProfile.last_seen_at >= date_from)
        if date_to:
            conditions.append(PeopleProfile.last_seen_at <= date_to)

        return select(
            func.count().label("total_users"),
            func.coalesce(func.avg(PeopleProfile.total_sessions), 0).label("avg_demos_per_user"),
            func.count().filter(PeopleProfile.buying_intent == "high").label("high_intent_users"),
            func.count().filter(
                func.coalesce(
                    PeopleProfile.updated_qualification_status,
                    PeopleProfile.qualification_status,
                ) == "qualified"
            ).label("qualified_leads"),
        ).where(and_(*conditions))

    @staticmethod
    def _pct_change(current: float, previous: float) -> Optional[float]:
        """Calculate percentage change. Returns 100.0 for 0→N growth, None only for 0→0."""
        if previous == 0:
            return 100.0 if current > 0 else None
        return round(((current - previous) / previous) * 100, 1)

    async def get_metrics(
        self,
        org_id: str,
        date_from=None,
        date_to=None,
    ) -> Dict[str, Any]:
        """Get aggregate metrics for the People section cards, with period-over-period change."""
        # Current period
        result = await self.session.execute(self._metrics_query(org_id, date_from, date_to))
        row = result.one()

        metrics = {
            "total_users": row.total_users or 0,
            "avg_demos_per_user": round(float(row.avg_demos_per_user), 1),
            "high_intent_users": row.high_intent_users or 0,
            "qualified_leads": row.qualified_leads or 0,
            "total_users_change": None,
            "avg_demos_per_user_change": None,
            "high_intent_users_change": None,
            "qualified_leads_change": None,
        }

        # Compute previous period of equal length
        now = datetime.now(timezone.utc)
        if date_from and date_to:
            delta = date_to - date_from
            prev_from = date_from - delta
            prev_to = date_from
        elif date_from:
            delta = now - date_from
            prev_from = date_from - delta
            prev_to = date_from
        else:
            # Default: last 30 days vs previous 30 days
            prev_to = now - timedelta(days=30)
            prev_from = prev_to - timedelta(days=30)
            date_from = prev_to
            date_to = now

        prev_result = await self.session.execute(
            self._metrics_query(org_id, prev_from, prev_to)
        )
        prev_row = prev_result.one()

        prev_total = prev_row.total_users or 0
        prev_avg = round(float(prev_row.avg_demos_per_user), 1)
        prev_high = prev_row.high_intent_users or 0
        prev_qual = prev_row.qualified_leads or 0

        metrics["total_users_change"] = self._pct_change(metrics["total_users"], prev_total)
        metrics["avg_demos_per_user_change"] = self._pct_change(metrics["avg_demos_per_user"], prev_avg)
        metrics["high_intent_users_change"] = self._pct_change(metrics["high_intent_users"], prev_high)
        metrics["qualified_leads_change"] = self._pct_change(metrics["qualified_leads"], prev_qual)

        return metrics

    async def update_qualification(
        self,
        org_id: str,
        email: str,
        status: str,
    ) -> Optional[PeopleProfile]:
        """Set the manual qualification override for a person."""
        normalized = email.strip().lower()
        profile = await self.get_by_org_and_email(org_id, normalized)
        if not profile:
            return None

        profile.updated_qualification_status = status
        await self.session.commit()
        await self.session.refresh(profile)
        return profile
