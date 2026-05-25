"""
Pydantic schemas for People API endpoints.
"""

from typing import List, Optional

from pydantic import BaseModel, Field


class PeopleMetricsResponse(BaseModel):
    total_users: int = 0
    avg_demos_per_user: float = 0.0
    high_intent_users: int = 0
    qualified_leads: int = 0
    total_users_change: Optional[float] = None
    avg_demos_per_user_change: Optional[float] = None
    high_intent_users_change: Optional[float] = None
    qualified_leads_change: Optional[float] = None


class PersonSummary(BaseModel):
    id: str
    email: str
    name: Optional[str] = None
    phone: Optional[str] = None
    business: Optional[str] = None
    total_sessions: int = 0
    last_seen_at: Optional[str] = None
    first_seen_at: Optional[str] = None
    total_time_spent_seconds: int = 0
    first_source: Optional[str] = None
    last_source: Optional[str] = None
    last_location: Optional[str] = None
    qualification_status: Optional[str] = None
    updated_qualification_status: Optional[str] = None
    buying_intent: Optional[str] = None


class PeopleListResponse(BaseModel):
    people: List[PersonSummary]
    total: int
    limit: int
    offset: int


class PersonSessionSummary(BaseModel):
    id: str
    started_at: Optional[str] = None
    duration_seconds: Optional[int] = None
    qualification_status: Optional[str] = None
    updated_qualification_status: Optional[str] = None
    buying_intent: Optional[str] = None
    summary_plaintext: Optional[str] = None
    next_steps: Optional[List[str]] = None
    sentiment: Optional[str] = None
    engagement_level: Optional[str] = None
    source: Optional[str] = None
    location: Optional[str] = None
    device: Optional[str] = None
    audio_recording_url: Optional[str] = None


class PersonDetailResponse(BaseModel):
    person: PersonSummary
    sessions: List[PersonSessionSummary]


class UpdatePersonQualificationRequest(BaseModel):
    email: str = Field(..., description="Person email")
    qualification_status: str = Field(..., description="Qualification status (qualified, unqualified, unknown)")
