import hashlib
import logging
import os
from typing import Optional

from fastapi import Header, HTTPException, status, Depends
from sqlalchemy import select, update, func
from sqlalchemy.ext.asyncio import AsyncSession

from auth.session_dependency import get_session
from db.models import ApiKey as DBApiKey

logger = logging.getLogger(__name__)


def _hash_api_key(raw: str) -> str:
    salt = os.getenv("API_KEY_SALT", "")
    h = hashlib.sha256()
    h.update((salt + raw).encode("utf-8"))
    return h.hexdigest()


class ApiKeyContext:
    def __init__(self, org_id: str, key_id: str):
        self.organization_id = org_id
        self.key_id = key_id


async def get_api_key_context(
    authorization: Optional[str] = Header(None),
    x_api_key: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_session),
) -> ApiKeyContext:
    # Extract token from Authorization: Bearer <token> or x-api-key
    token: Optional[str] = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
    elif x_api_key:
        token = x_api_key.strip()

    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="API key required")

    key_hash = _hash_api_key(token)
    res = await db.execute(select(DBApiKey).where(DBApiKey.key_hash == key_hash, DBApiKey.active == True))
    apikey = res.scalar_one_or_none()
    if not apikey:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")

    scopes = apikey.scopes or []
    if "org_ask:read" not in scopes:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient scope")

    # Update last_used_at (best-effort)
    try:
        await db.execute(update(DBApiKey).where(DBApiKey.id == apikey.id).values(last_used_at=func.now()))
        await db.commit()
    except Exception:
        pass
    ctx = ApiKeyContext(str(apikey.organization_id), str(apikey.id))
    try:
        logger.info("[ApiKey] validated key=%s org=%s", ctx.key_id, ctx.organization_id)
    except Exception:
        pass
    return ctx
