"""
SessionSalesSummary repository with sales analytics operations.
"""

from typing import Optional, Dict, Any, List
from sqlalchemy import select
from .base_repository import BaseRepository
from ..models.session_sales_summary import SessionSalesSummary

class SessionSalesSummaryRepository(BaseRepository[SessionSalesSummary]):
    """Repository for SessionSalesSummary operations."""

    def __init__(self, session):
        super().__init__(session, SessionSalesSummary)

    async def get_by_session_id(self, session_id: str) -> Optional[SessionSalesSummary]:
        """Get sales summary for a session."""
        return await self.find_one({"session_recording_id": session_id})

    async def create_sales_summary(self, session_id: str, organization_id: str, summary_data: Dict[str, Any]) -> SessionSalesSummary:
        """
        Create new sales summary for a session.

        Args:
            session_id: Session recording UUID
            organization_id: Organization UUID
            summary_data: Dictionary containing sales summary data:
                - email: Customer/prospect email address
                - primary_intent: Main intent of the session
                - summary_markdown: Markdown formatted summary
                - summary_plaintext: Plain text summary
                - qualification_reason: Reason for the qualification status
                - qualification_status: qualified | unqualified | unknown
                - booked_status: booked | not_booked
                - session_status: active | inactive
                - qualification_stage: lead | mql | sql | opportunity
                - budget_range: Budget range if discussed
                - timeline: Timeline for purchase/decision
                - decision_maker_role: Role of the person on the call
                - is_decision_maker: Boolean if they can make decisions
                - buying_intent: low | medium | high
                - engagement_level: disengaged | neutral | engaged | highly_engaged
                - sentiment: positive | neutral | negative
                - confidence_score: 0.0-1.0 confidence in the analysis
                - next_steps: Array of next step items

        Returns:
            SessionSalesSummary: The created sales summary record
        """
        try:
            # Check if summary already exists
            existing_summary = await self.get_by_session_id(session_id)
            if existing_summary:
                # Update existing summary
                return await self.update_sales_summary(session_id, summary_data)

            # Create new summary
            summary = SessionSalesSummary(
                session_recording_id=session_id,
                organization_id=organization_id,
                email=summary_data.get('email'),
                primary_intent=summary_data.get('primary_intent'),
                summary_markdown=summary_data.get('summary_markdown'),
                summary_plaintext=summary_data.get('summary_plaintext'),
                summary_bullets=summary_data.get('summary_bullets'),
                qualification_reason=summary_data.get('qualification_reason'),
                qualification_status=summary_data.get('qualification_status'),
                booked_status=summary_data.get('booked_status'),
                session_status=summary_data.get('session_status'),
                classification_source=summary_data.get('classification_source'),
                classification_version=summary_data.get('classification_version'),
                classified_at=summary_data.get('classified_at'),
                langfuse_synced_at=summary_data.get('langfuse_synced_at'),
                langfuse_sync_error=summary_data.get('langfuse_sync_error'),
                qualification_stage=summary_data.get('qualification_stage'),
                budget_range=summary_data.get('budget_range'),
                timeline=summary_data.get('timeline'),
                decision_maker_role=summary_data.get('decision_maker_role'),
                is_decision_maker=summary_data.get('is_decision_maker'),
                buying_intent=summary_data.get('buying_intent'),
                engagement_level=summary_data.get('engagement_level'),
                sentiment=summary_data.get('sentiment'),
                confidence_score=summary_data.get('confidence_score'),
                next_steps=summary_data.get('next_steps')
            )

            created_summary = await self.create(summary)
            return created_summary

        except Exception as e:
            print(f"Error in create_sales_summary: {e}")
            raise

    async def update_sales_summary(self, session_id: str, summary_data: Dict[str, Any]) -> Optional[SessionSalesSummary]:
        """
        Update sales summary for a session.

        Args:
            session_id: Session recording UUID
            summary_data: Dictionary containing updated summary data

        Returns:
            SessionSalesSummary: The updated summary record or None if not found
        """
        try:
            existing_summary = await self.get_by_session_id(session_id)
            if not existing_summary:
                return None

            # Update fields
            for field, value in summary_data.items():
                if hasattr(existing_summary, field) and value is not None:
                    setattr(existing_summary, field, value)

            await self.session.commit()
            await self.session.refresh(existing_summary)
            return existing_summary

        except Exception as e:
            await self.session.rollback()
            print(f"Error in update_sales_summary: {e}")
            raise

    async def create_or_update_sales_summary(self, session_id: str, organization_id: str, summary_data: Dict[str, Any]) -> SessionSalesSummary:
        """
        Create new sales summary or update existing one for a session.

        Args:
            session_id: Session recording UUID
            organization_id: Organization UUID
            summary_data: Dictionary containing summary data

        Returns:
            SessionSalesSummary: The created or updated summary record
        """
        try:
            existing_summary = await self.get_by_session_id(session_id)

            if existing_summary:
                # Update existing summary
                return await self.update_sales_summary(session_id, summary_data)
            else:
                # Create new summary
                return await self.create_sales_summary(session_id, organization_id, summary_data)

        except Exception as e:
            print(f"Error in create_or_update_sales_summary: {e}")
            raise

    async def get_by_organization(self, organization_id: str, limit: Optional[int] = None) -> List[SessionSalesSummary]:
        """
        Get all sales summaries for an organization.

        Args:
            organization_id: Organization UUID
            limit: Optional limit on number of results

        Returns:
            List of SessionSalesSummary records
        """
        return await self.find_many({"organization_id": organization_id}, limit=limit)

    async def get_by_qualification_status(self, organization_id: str, qualification_status: str) -> List[SessionSalesSummary]:
        """
        Get all sales summaries with a specific qualification status.

        Args:
            organization_id: Organization UUID
            qualification_status: Status value (qualified, unqualified, unknown)

        Returns:
            List of SessionSalesSummary records
        """
        return await self.find_many({
            "organization_id": organization_id,
            "qualification_status": qualification_status
        })

    async def get_qualified_sessions(self, organization_id: str) -> List[SessionSalesSummary]:
        """
        Get all qualified sessions for an organization.

        Args:
            organization_id: Organization UUID

        Returns:
            List of qualified SessionSalesSummary records
        """
        return await self.get_by_qualification_status(organization_id, "qualified")
