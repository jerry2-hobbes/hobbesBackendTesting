"""
Pydantic schemas for sales agent API requests and responses.
"""

from typing import Optional, Dict, Any, List, Literal
from uuid import UUID
from pydantic import BaseModel, Field, field_validator, ConfigDict
from datetime import datetime


StickyTriggerPlacement = Literal[
    "top-left",
    "top-center",
    "top-right",
    "bottom-left",
    "bottom-center",
    "bottom-right",
]
PhoneTransport = Literal["websocket", "realtime-pipecat"]
StandaloneContainerType = Literal["none", "gtm"]

from voice_pipeline.conversation_control import (
    CONVERSATION_CONTROL_MODE_BALANCED,
    CONVERSATION_CONTROL_MODE_DIRECTIVE,
    CONVERSATION_CONTROL_MODE_EXPLORATORY,
)

# Source: https://docs.cartesia.ai/build-with-cartesia/sonic-3/volume-speed-emotion
SUPPORTED_VOICE_EMOTIONS = {
    "affectionate",
    "agitated",
    "alarmed",
    "amazed",
    "angry",
    "anxious",
    "anticipation",
    "apologetic",
    "bored",
    "calm",
    "confident",
    "confused",
    "contempt",
    "content",
    "contemplative",
    "curious",
    "dejected",
    "determined",
    "disappointed",
    "disgusted",
    "distant",
    "elated",
    "envious",
    "euphoric",
    "happy",
    "hesitant",
    "frustrated",
    "flirtatious",
    "grateful",
    "guilty",
    "hurt",
    "insecure",
    "ironic",
    "joking/comedic",
    "mad",
    "melancholic",
    "mysterious",
    "neutral",
    "nostalgic",
    "outraged",
    "panicked",
    "peaceful",
    "proud",
    "rejected",
    "resigned",
    "sad",
    "sarcastic",
    "scared",
    "skeptical",
    "sympathetic",
    "surprised",
    "serene",
    "threatened",
    "tired",
    "triumphant",
    "trust",
    "wistful",
    "enthusiastic",
    "excited",
}

LeadCaptureFieldState = Literal["hidden", "optional", "required"]
ConversationControlMode = Literal[
    CONVERSATION_CONTROL_MODE_EXPLORATORY,
    CONVERSATION_CONTROL_MODE_BALANCED,
    CONVERSATION_CONTROL_MODE_DIRECTIVE,
]


class VoiceSettings(BaseModel):
    """Per-agent Cartesia voice configuration."""

    voice_id: str = Field(..., min_length=1, description="Cartesia voice identifier")
    speed: Optional[float] = Field(None, description="Cartesia Sonic 3 speed multiplier (0.6-1.5)")
    emotion: Optional[str] = Field(None, description="Single Cartesia emotion tag")

    model_config = ConfigDict(extra="forbid")

    @field_validator("voice_id")
    @classmethod
    def validate_voice_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("voice_id is required")
        return cleaned

    @field_validator("speed")
    @classmethod
    def validate_speed(cls, value: Optional[float]) -> Optional[float]:
        if value is None:
            return value
        if value < 0.6 or value > 1.5:
            raise ValueError("speed must be between 0.6 and 1.5")
        return round(float(value), 2)

    @field_validator("emotion")
    @classmethod
    def validate_emotion(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        cleaned = value.strip().lower()
        if cleaned not in SUPPORTED_VOICE_EMOTIONS:
            raise ValueError("emotion is not supported")
        return cleaned


class TerminologyEntry(BaseModel):
    """A single term in the terminology bank."""

    term: str = Field(..., min_length=1, description="The terminology word or phrase")
    context: Optional[str] = Field(None, description="When/how to use this term")


class SalesAgentBase(BaseModel):
    """Base schema for sales agent."""

    name: str = Field(..., min_length=1, max_length=255, description="Agent display name")
    description: Optional[str] = Field(None, description="Agent description")
    is_active: bool = Field(default=True, description="Whether the agent is active")

    # Agent personality (maps to personality section)
    tone: str = Field(default="professional", description="Agent tone (professional, friendly, casual)")
    response_style: str = Field(default="detailed", description="Response style (detailed, concise, conversational)")
    language: str = Field(default="en", description="Language code (en, es, fr, etc.)")
    conversation_control_mode: ConversationControlMode = Field(
        default=CONVERSATION_CONTROL_MODE_BALANCED,
        description="How strongly the agent should lead the demo (exploratory, balanced, directive)",
    )

    # Content strategy
    use_active_deck: bool = Field(default=True, description="Use active presentation deck")
    use_all_videos: bool = Field(default=True, description="Use all organization videos")
    use_documentation: bool = Field(default=False, description="Whether documentation browsing/showing is enabled")
    auto_suggestions_enabled: bool = Field(default=True, description="Whether follow-up suggestion pills are generated during live sessions")

    # White-label identity fields
    agent_name: Optional[str] = Field(None, description="Agent persona name (default: Hobbes)")
    company_name: Optional[str] = Field(None, description="Organization display name override for white-label experiences")
    contact_email: Optional[str] = Field(None, description="Support contact email (default: team@hihobbes.com)")

    # Additional white-label fields
    calendar_link: Optional[str] = Field(None, description="Cal.com or other booking calendar URL")
    suggestion_instructions: Optional[str] = Field(
        None,
        max_length=2000,
        description="Company-specific rules for how follow-up suggestion pills should guide the conversation",
    )
    company_prompt_body: Optional[str] = Field(
        None,
        description="Editable company/coaching prompt block body without the top-level wrapper heading",
    )
    tools_policy_prompt: Optional[str] = Field(
        None,
        description="Org-specific tool-preference block body without the top-level tools wrapper heading",
    )
    recap_email: Optional[str] = Field(None, description="Email address for sending session recap emails (if not set, recap emails are disabled)")

    # Company-specific dynamic fields (auto-populated via web research)
    pricing_summary: Optional[str] = Field(None, description="Brief pricing model summary from public info")
    pricing_disclosure_status: Optional[str] = Field(None, description="One of: publicly_available, contact_sales, not_disclosed")
    competitor_positioning: Optional[str] = Field(None, description="Comma-separated key competitor names")
    icp_criteria: Optional[str] = Field(None, description="Ideal customer profile criteria")
    features: Optional[str] = Field(None, description="Key product features from web research")
    use_cases: Optional[str] = Field(None, description="Primary use cases and scenarios from web research")
    partners: Optional[str] = Field(None, description="Partners, sponsors, or strategic alliances")
    clients: Optional[str] = Field(None, description="Notable customers or case study references")
    privacy_compliance: Optional[str] = Field(None, description="Specific certifications (SOC2, ISO27001) and compliance standards (GDPR, HIPAA, CCPA)")

    # Entry modal customization
    entry_modal_logo_url: Optional[str] = Field(None, description="URL to wordmark overlaid on the entry modal cover image")
    header_logo_url: Optional[str] = Field(None, description="URL to light wordmark shown in the launcher header (top-left); falls back to entry_modal_logo_url when null")
    entry_modal_title: Optional[str] = Field(None, description="Custom title for email capture modal (e.g., 'Experience Acme Corp')")
    entry_modal_description: Optional[str] = Field(None, description="Custom description for email capture modal")
    entry_modal_button_text: Optional[str] = Field(None, description="Custom button text (default: 'Start Your Personalized Demo')")
    lead_capture_name: LeadCaptureFieldState = Field("hidden", description="Whether the widget should collect the visitor's name")
    lead_capture_email: LeadCaptureFieldState = Field("required", description="Whether the widget should collect the visitor's email")
    lead_capture_phone: LeadCaptureFieldState = Field("hidden", description="Whether the widget should collect the visitor's phone number")
    lead_capture_business: LeadCaptureFieldState = Field("hidden", description="Whether the widget should collect the visitor's company")
    background_screenshot_url: Optional[str] = Field(None, description="URL to background screenshot in Supabase storage")

    # Sticky trigger customization
    sticky_trigger_icon_url: Optional[str] = Field(None, description="Favicon-sized square icon URL for sticky widget trigger pill")
    sticky_trigger_text: Optional[str] = Field(None, description="Custom CTA text for sticky trigger pill (default: Start Demo)")
    sticky_trigger_bg_color: Optional[str] = Field(None, description="Background color hex for sticky trigger pill (default: #FFFFFF)")
    sticky_trigger_text_color: Optional[str] = Field(None, description="Text color hex for sticky trigger pill (default: #111827)")
    sticky_trigger_font_family: Optional[str] = Field(None, description="Google Font family name for trigger pill text")
    sticky_trigger_placement: Optional[StickyTriggerPlacement] = Field(
        None,
        description="Launcher placement; one of top-left/top-center/top-right/bottom-left/bottom-center/bottom-right. NULL falls back to bottom-center on the widget.",
    )
    sticky_trigger_thumbnail_url: Optional[str] = Field(
        None,
        description="16:9 thumbnail URL shown when the trigger pill is hovered. NULL disables the hover preview.",
    )
    launcher_icon_bg_color: Optional[str] = Field(
        None,
        description="CSS color (hex/rgba) for the small circle behind the launcher icon. NULL falls back to the widget default.",
    )
    browser_analytics_enabled: bool = Field(
        True,
        description="Whether the public widget emits browser analytics events to the host page",
    )
    standalone_container_type: StandaloneContainerType = Field(
        "none",
        description="Tracking container type loaded on Hobbes standalone demo pages",
    )
    standalone_container_id: Optional[str] = Field(
        None,
        description="Tracking container ID for Hobbes standalone demo pages",
    )

    demo_slug: Optional[str] = Field(None, description="Public demo URL slug")
    staging_slug: Optional[str] = Field(None, description="Staging preview URL slug")
    phone_transport: PhoneTransport = Field(
        default="websocket",
        description="Voice transport used by public widget sessions",
    )
    voice_settings: Optional[VoiceSettings] = Field(None, description="Per-agent Cartesia voice settings")

    # Localization terminology bank
    terminology_bank: Optional[Dict[str, List[TerminologyEntry]]] = Field(
        None,
        description="Region-keyed terminology bank. Keys are ISO country codes (e.g. AU, GB, US), values are lists of terminology entries.",
    )


class SalesAgentCreate(SalesAgentBase):
    """Schema for creating a sales agent."""
    pass


class SalesAgentUpdate(BaseModel):
    """Schema for updating a sales agent (all fields optional)."""

    model_config = ConfigDict(extra="ignore")

    name: Optional[str] = Field(None, min_length=1, max_length=255)
    description: Optional[str] = None
    is_active: Optional[bool] = None

    conversation_control_mode: Optional[ConversationControlMode] = None

    use_active_deck: Optional[bool] = None
    use_all_videos: Optional[bool] = None
    use_documentation: Optional[bool] = None

    contact_email: Optional[str] = None
    company_name: Optional[str] = None
    agent_name: Optional[str] = None

    calendar_link: Optional[str] = None
    suggestion_instructions: Optional[str] = Field(None, max_length=2000)
    company_prompt_body: Optional[str] = None
    tools_policy_prompt: Optional[str] = None
    auto_suggestions_enabled: Optional[bool] = None

    # Entry modal customization
    entry_modal_logo_url: Optional[str] = None
    header_logo_url: Optional[str] = None
    entry_modal_title: Optional[str] = None
    entry_modal_description: Optional[str] = None
    entry_modal_button_text: Optional[str] = None
    lead_capture_name: Optional[LeadCaptureFieldState] = None
    lead_capture_email: Optional[LeadCaptureFieldState] = None
    lead_capture_phone: Optional[LeadCaptureFieldState] = None
    lead_capture_business: Optional[LeadCaptureFieldState] = None
    background_screenshot_url: Optional[str] = None

    # Sticky trigger customization
    sticky_trigger_icon_url: Optional[str] = None
    sticky_trigger_text: Optional[str] = None
    sticky_trigger_bg_color: Optional[str] = None
    sticky_trigger_text_color: Optional[str] = None
    sticky_trigger_font_family: Optional[str] = None
    sticky_trigger_placement: Optional[StickyTriggerPlacement] = None
    sticky_trigger_thumbnail_url: Optional[str] = None
    launcher_icon_bg_color: Optional[str] = None
    browser_analytics_enabled: Optional[bool] = None
    standalone_container_type: Optional[StandaloneContainerType] = None
    standalone_container_id: Optional[str] = None

    demo_slug: Optional[str] = None
    staging_slug: Optional[str] = None
    phone_transport: Optional[PhoneTransport] = None
    voice_settings: Optional[VoiceSettings] = None

    # Localization terminology bank
    terminology_bank: Optional[Dict[str, List[TerminologyEntry]]] = None


class SalesAgentResponse(SalesAgentBase):
    """Schema for sales agent response."""

    id: UUID
    organization_id: UUID
    created_by_user_id: Optional[UUID]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class SalesAgentDeleteResponse(BaseModel):
    """Response for sales agent deletion."""

    success: bool
    message: str


# Config Generation Schemas

class StartConfigGenerationRequest(BaseModel):
    """Request to start a config generation job."""

    company_website_url: str = Field(
        ...,
        min_length=1,
        description="Primary company website URL for Gemini search grounding"
    )
    presentation_deck_id: Optional[UUID] = Field(
        None,
        description="Optional presentation deck ID to include as context"
    )


class StartConfigGenerationResponse(BaseModel):
    """Response for starting a config generation job."""

    job_id: str = Field(..., description="Job ID for status polling")
    status: str = Field(..., description="Initial job status (pending)")


class ConfigGenerationStatusResponse(BaseModel):
    """Response for config generation job status."""

    job_id: str
    status: str = Field(
        ...,
        description="Job status: pending, generating, applying, completed, failed"
    )
    company_website_url: str
    generated_config: Optional[Dict[str, Any]] = Field(
        None,
        description="Generated configuration (only present when completed)"
    )
    applied_to_agent_id: Optional[str] = Field(
        None,
        description="SalesAgent ID that was updated (if applicable)"
    )
    error_message: Optional[str] = Field(
        None,
        description="Error message (only present when failed)"
    )
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    created_at: Optional[str] = None


class ConfigGenerationJobResponse(BaseModel):
    """Full response for a config generation job."""

    id: UUID
    organization_id: UUID
    status: str
    company_website_url: str
    presentation_deck_id: Optional[UUID] = None
    generated_config: Optional[Dict[str, Any]] = None
    applied_to_agent_id: Optional[UUID] = None
    token_usage: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}
