from typing import Any, Optional, List, Literal
from pydantic import BaseModel, Field


class ConversationMessage(BaseModel):
    """A single message in the conversation history."""
    role: Literal["user", "assistant"]
    content: Any  # str for user messages; str or list of content blocks for assistant


class OrgAskRequest(BaseModel):
    organizationId: str
    prompt: str
    chatId: Optional[str] = None
    includeThinking: bool = False  # Enable Claude extended thinking for complex queries
    conversationHistory: List[ConversationMessage] = Field(
        default_factory=list,
        description="Previous conversation turns for multi-turn context (e.g. confirmation flows).",
    )
    system_prompt: Optional[str] = None
    allowed_tools: List[str] = Field(default_factory=list)
    mcp_config: Optional[str] = None
    # None means: use service defaults (disabled for main agent; subagent handles execution)
    use_supabase_mcp: Optional[bool] = None
    supabase_access_token: Optional[str] = None
    supabase_server_name: Optional[str] = None
    supabase_project_ref: Optional[str] = None
    supabase_read_only: bool = True
    permission_mode: Optional[str] = None
    cwd: Optional[str] = None
    settings: Optional[str] = None

class EvidenceItem(BaseModel):
    type: Literal["session", "aggregate"]
    content: str
    session: Optional[str] = None
    sessions: Optional[List[str]] = None


class OrgAskResponse(BaseModel):
    content: str
    evidence: List[EvidenceItem] = Field(default_factory=list)


class AskHobbesHistoryItem(BaseModel):
    """Single persisted Ask Hobbes Q&A entry."""
    id: str
    organization_id: str
    user_id: str
    prompt: str
    response_content: Optional[str] = None
    evidence: Optional[list] = None
    created_at: str
    chat_id: Optional[str] = None
    turn_index: Optional[int] = None


class AskHobbesHistoryListResponse(BaseModel):
    """Paginated list of Ask Hobbes history entries."""
    items: List[AskHobbesHistoryItem]
    total: int


class AskHobbesChatItem(BaseModel):
    """Single private Ask Hobbes chat thread."""
    id: str
    organization_id: str
    user_id: str
    title: str
    created_at: str
    updated_at: str
    message_count: int = 0
    latest_prompt: Optional[str] = None


class AskHobbesChatListResponse(BaseModel):
    """Paginated list of private Ask Hobbes chat threads."""
    items: List[AskHobbesChatItem]
    total: int


class AskHobbesChatDetailResponse(BaseModel):
    """Ask Hobbes chat metadata with ordered turns."""
    chat: AskHobbesChatItem
    turns: List[AskHobbesHistoryItem]


class AskHobbesChatUpdateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=160)
