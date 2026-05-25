import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from .deps import get_api_key_context, ApiKeyContext
from auth.session_dependency import get_session
from session_analytics.models.org import OrgAskResponse
from session_analytics.services.public_org_ask_service import run_public_org_ask

router = APIRouter(prefix="/api/public", tags=["Public API"])
logger = logging.getLogger(__name__)


class PublicOrgAskRequest(BaseModel):
    prompt: str = Field(..., min_length=1)


@router.post("/org-ask", response_model=OrgAskResponse)
async def public_org_ask(
    req: PublicOrgAskRequest,
    key: ApiKeyContext = Depends(get_api_key_context),
    db: AsyncSession = Depends(get_session),
) -> OrgAskResponse:
    try:
        logger.info(
            "[PublicOrgAsk] start org=%s key=%s prompt_len=%s",
            key.organization_id,
            key.key_id,
            len(req.prompt or ""),
        )
        resp = await run_public_org_ask(key.organization_id, req.prompt, db)
        logger.info(
            "[PublicOrgAsk] done org=%s key=%s content_len=%s evidence_count=%s",
            key.organization_id,
            key.key_id,
            len(resp.content or ""),
            len(resp.evidence or []),
        )
        return resp
    except HTTPException:
        raise
    except Exception as e:
        logger.error("[PublicOrgAsk] error org=%s key=%s err=%s", key.organization_id if key else None, key.key_id if key else None, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to process org ask")
