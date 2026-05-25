"""
Pydantic models for phone session analytics structured output.
These models define the schema for Gemini's structured output API.
"""

from typing import List, Optional, Literal
from pydantic import BaseModel, Field


class SalesSummary(BaseModel):
    """Sales summary and qualification data."""

    primary_intent: str = Field(
        description="Primary reason for the call in one sentence"
    )
    summary_markdown: str = Field(
        description="2-3 paragraph summary with key highlights in markdown format"
    )
    summary_plaintext: str = Field(
        description="Same summary in plain text"
    )
    summary_bullets: List[str] = Field(
        description="3 concise bullet points (max 100 chars each) capturing the key takeaways"
    )
    email_summary: Optional[str] = Field(
        default=None,
        description="Email-friendly summary for recap email, or null if not applicable"
    )
    qualification_status: Literal["qualified", "unqualified", "unknown"] = Field(
        description="Qualification status based on lead fit and intent"
    )
    qualification_reason: str = Field(
        description="Brief explanation of why this qualification status was chosen"
    )
    qualification_stage: Literal["lead", "mql", "sql", "opportunity"] = Field(
        description="Qualification stage: lead → mql (marketing qualified) → sql (sales qualified) → opportunity"
    )
    budget_range: Optional[str] = Field(
        default=None,
        description="Budget range if discussed, or null"
    )
    timeline: Optional[str] = Field(
        default=None,
        description="Timeline for purchase/decision if mentioned, or null"
    )
    decision_maker_role: str = Field(
        description="Role of the person (e.g., 'VP of Sales', 'Marketing Manager')"
    )
    is_decision_maker: bool = Field(
        description="Whether this person is a decision maker"
    )
    buying_intent: Literal["low", "medium", "high"] = Field(
        description="Buying intent level based on pricing questions, timeline urgency, decision authority"
    )
    engagement_level: Literal["disengaged", "neutral", "engaged", "highly_engaged"] = Field(
        description="How actively they participated"
    )
    sentiment: Literal["positive", "neutral", "negative"] = Field(
        description="Overall sentiment of the conversation"
    )
    confidence_score: float = Field(
        ge=0.0,
        le=1.0,
        description="Confidence score for the analysis (0.0-1.0)"
    )
    next_steps: List[str] = Field(
        description="2-3 concise follow-up actions (max 80 chars each)"
    )


class ConversationTimelineEvent(BaseModel):
    """A key moment in the conversation timeline."""

    sequence_order: int = Field(
        description="Order of this event in the timeline"
    )
    milestone_type: Literal["introduction", "discovery", "demo", "objection", "pricing", "close"] = Field(
        description="Type of milestone: introduction, discovery (asking questions), demo (showing features), objection (concern raised), pricing (cost discussion), close (next steps)"
    )
    description: str = Field(
        description="What happened at this moment"
    )
    timestamp_offset_s: int = Field(
        ge=0,
        description="Timestamp offset in seconds from call start"
    )
    features_mentioned: List[str] = Field(
        default_factory=list,
        description="Features discussed at this point"
    )


class Topic(BaseModel):
    """A topic discussed during the conversation."""

    topic: str = Field(
        description="Topic name (e.g., 'Email Marketing', 'CRM Integration')"
    )
    interest_level: Literal["high", "medium", "low"] = Field(
        description="Interest level based on questions asked and time spent"
    )
    time_discussed_s: int = Field(
        ge=0,
        description="Time discussed in seconds"
    )
    outcome: Literal["needs_shown", "shown", "resolved", "blocker"] = Field(
        description="Outcome: needs_shown (not demoed yet), shown (was demonstrated), resolved (satisfied), blocker (dealbreaker)"
    )


class Objection(BaseModel):
    """An objection or concern raised during the conversation."""

    objection_type: Literal["price", "features", "competition", "timing", "integration", "trust"] = Field(
        description="Type of objection"
    )
    description: str = Field(
        description="Details of the objection or concern"
    )
    severity: Literal["blocker", "concern", "question"] = Field(
        description="Severity: blocker (must resolve), concern (needs addressing), question (informational)"
    )
    handled: bool = Field(
        description="Whether the agent successfully handled it"
    )
    resolution_notes: Optional[str] = Field(
        default=None,
        description="How it was addressed, or null"
    )
    timestamp_offset_s: int = Field(
        ge=0,
        description="Timestamp offset in seconds from call start"
    )


class PhoneSessionAnalytics(BaseModel):
    """Complete phone session analytics data."""

    sales_summary: SalesSummary = Field(
        description="Sales summary and qualification data"
    )
    conversation_timeline: List[ConversationTimelineEvent] = Field(
        description="3-7 key moments in the conversation"
    )
    topics: List[Topic] = Field(
        description="2-5 main topics discussed"
    )
    objections: List[Objection] = Field(
        default_factory=list,
        description="Any concerns, questions, or blockers raised"
    )
