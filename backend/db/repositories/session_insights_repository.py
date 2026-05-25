"""
SessionInsights repository with insights-specific operations.
"""

from typing import Optional, Dict, Any
from datetime import datetime
from sqlalchemy import select
from .base_repository import BaseRepository
from ..models.session_insights import SessionInsights

class SessionInsightsRepository(BaseRepository[SessionInsights]):
    """Repository for SessionInsights operations."""
    
    def __init__(self, session):
        super().__init__(session, SessionInsights)
    
    async def get_by_session_id(self, session_id: str) -> Optional[SessionInsights]:
        """Get insights for a session."""
        return await self.find_one({"session_recording_id": session_id})
    
    async def create_insights(self, session_id: str, insights_data: Dict[str, Any]) -> SessionInsights:
        """
        Create new insights for a session.
        
        Args:
            session_id: Session recording UUID
            insights_data: Dictionary containing insights data:
                - churn_risk: Low, Medium, High
                - conversation_title: Title of the conversation
                - core_objective: Main objective of the session
                - effort_score: 1-5 rating
                - escalation_recommended: boolean
                - feature_request: feature request description
                - key_frustration: main frustration identified
                - resolution_status: Resolved, Unresolved, Escalated
                - sentiment_label: Positive, Neutral, Negative, Mixed
                - sentiment_summary: Summary of sentiment analysis
                
        Returns:
            SessionInsights: The created insights record
        """
        try:
            # Check if insights already exist
            existing_insights = await self.get_by_session_id(session_id)
            if existing_insights:
                # Update existing insights
                return await self.update_insights(session_id, insights_data)
            
            # Create new insights
            insights = SessionInsights(
                session_recording_id=session_id,
                churn_risk=insights_data.get('churn_risk'),
                conversation_title=insights_data.get('conversation_title'),
                core_objective=insights_data.get('core_objective'),
                effort_score=insights_data.get('effort_score'),
                escalation_recommended=insights_data.get('escalation_recommended', False),
                feature_request=insights_data.get('feature_request'),
                key_frustration=insights_data.get('key_frustration'),
                resolution_status=insights_data.get('resolution_status'),
                sentiment_label=insights_data.get('sentiment_label'),
                sentiment_summary=insights_data.get('sentiment_summary')
            )
            
            created_insights = await self.create(insights)
            return created_insights
            
        except Exception as e:
            print(f"Error in create_insights: {e}")
            raise
    
    async def update_insights(self, session_id: str, insights_data: Dict[str, Any]) -> Optional[SessionInsights]:
        """
        Update insights for a session.
        
        Args:
            session_id: Session recording UUID
            insights_data: Dictionary containing updated insights data
            
        Returns:
            SessionInsights: The updated insights record or None if not found
        """
        try:
            existing_insights = await self.get_by_session_id(session_id)
            if not existing_insights:
                return None
            
            # Update fields
            for field, value in insights_data.items():
                if hasattr(existing_insights, field) and value is not None:
                    setattr(existing_insights, field, value)
            
            await self.session.commit()
            await self.session.refresh(existing_insights)
            return existing_insights
            
        except Exception as e:
            await self.session.rollback()
            print(f"Error in update_insights: {e}")
            raise
    
    async def create_or_update_insights(self, session_id: str, insights_data: Dict[str, Any]) -> SessionInsights:
        """
        Create new insights or update existing ones for a session.
        
        Args:
            session_id: Session recording UUID
            insights_data: Dictionary containing insights data
            
        Returns:
            SessionInsights: The created or updated insights record
        """
        try:
            existing_insights = await self.get_by_session_id(session_id)
            
            if existing_insights:
                # Update existing insights
                updated_insights = await self.update_insights(session_id, insights_data)
                return updated_insights
            else:
                # Create new insights
                return await self.create_insights(session_id, insights_data)
                
        except Exception as e:
            print(f"Error in create_or_update_insights: {e}")
            raise
    
    async def delete_by_session_id(self, session_id: str) -> bool:
        """
        Delete insights for a session.
        
        Args:
            session_id: Session recording UUID
            
        Returns:
            True if deletion was successful, False if insights not found
        """
        try:
            existing_insights = await self.get_by_session_id(session_id)
            
            if existing_insights:
                await self.session.delete(existing_insights)
                await self.session.commit()
                return True
            
            return False
            
        except Exception as e:
            await self.session.rollback()
            print(f"Error in delete_by_session_id: {e}")
            raise
    
    async def get_insights_summary(self, session_id: str) -> Optional[Dict[str, Any]]:
        """
        Get a summary of insights for a session.
        
        Args:
            session_id: Session recording UUID
            
        Returns:
            Dictionary with key insights or None if not found
        """
        try:
            insights = await self.get_by_session_id(session_id)
            
            if not insights:
                return None
            
            return {
                "churn_risk": insights.churn_risk,
                "conversation_title": insights.conversation_title,
                "resolution_status": insights.resolution_status,
                "sentiment_label": insights.sentiment_label,
                "effort_score": insights.effort_score,
                "escalation_recommended": insights.escalation_recommended
            }
            
        except Exception as e:
            print(f"Error in get_insights_summary: {e}")
            raise