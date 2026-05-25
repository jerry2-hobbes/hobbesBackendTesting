import logging

from fastapi import APIRouter, Depends, HTTPException
from auth.dependencies import get_current_user
from users.schemas import UserResponse

from .schemas import EmailCheckRequest, EmailCheckResponse, EmailClassifyRequest, EmailClassifyResponse
from .service import classify_email_fast, validate_email

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/email-checker", tags=["Email Checker"])


@router.post("/classify", response_model=EmailClassifyResponse)
async def classify_email(request: EmailClassifyRequest):
    """Fast email classification for widget UX. No DNS lookups."""
    try:
        result = await classify_email_fast(request.email)
        return EmailClassifyResponse(**result)
    except Exception:
        logger.exception("Email classification failed")
        return EmailClassifyResponse(is_corporate=True, domain=None)


@router.post("/check", response_model=EmailCheckResponse)
async def check_email(
    request: EmailCheckRequest,
    _current_user: UserResponse = Depends(get_current_user),
):
    """Check if an email is corporate, personal, or disposable."""
    try:
        return await validate_email(request.email)
    except Exception:
        logger.exception("Email validation failed")
        raise HTTPException(status_code=500, detail="Email validation failed")
