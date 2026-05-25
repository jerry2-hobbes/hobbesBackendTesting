from __future__ import annotations

import logging
from typing import List

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.session_recording import SessionRecording
from session_analytics.models.org import EvidenceItem, OrgAskResponse
from session_analytics.services.claude_org_ask_service import claude_org_ask

logger = logging.getLogger(__name__)


async def run_public_org_ask(
    organization_id: str,
    prompt: str,
    db: AsyncSession,
) -> OrgAskResponse:
    """Execute the org-ask flow and hydrate evidence for public API consumers."""
    logger.info(
        "[PublicOrgAskService] start org=%s prompt_len=%s",
        organization_id,
        len(prompt or ""),
    )
    content, raw_evidence, _ = await claude_org_ask(organization_id, prompt)
    logger.info(
        "[PublicOrgAskService] claude done org=%s content_len=%s raw_evidence=%s",
        organization_id,
        len(content or ""),
        len(raw_evidence or []),
    )

    # Normalize evidence entries
    raw_list: List[dict] = []
    try:
        for item in raw_evidence or []:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("sessions"), list) and item.get("sessions"):
                raw_list.append(
                    {
                        "type": "aggregate",
                        "sessions": [str(x) for x in item.get("sessions") if x],
                        "content": (
                            item.get("content")
                            or item.get("description")
                            or item.get("text")
                            or ""
                        ),
                    }
                )
            else:
                session_id = item.get("session") or item.get("session_id")
                content_value = (
                    item.get("content")
                    or item.get("description")
                    or item.get("text")
                )
                if session_id:
                    raw_list.append(
                        {
                            "type": "session",
                            "session": str(session_id),
                            "content": content_value or "",
                        }
                    )
    except Exception:
        logger.exception("[PublicOrgAskService] failed to normalize evidence")
        raw_list = []

    # Hydrate session metadata when available
    if raw_list:
        try:
            session_ids = [entry.get("session") for entry in raw_list if entry.get("session")][:5]
            if session_ids:
                # Use session_recordings table (phone analytics) instead of session_rows (DOM analytics)
                result = await db.execute(
                    select(
                        SessionRecording.id,
                        SessionRecording.start_time,
                        SessionRecording.end_time,
                        SessionRecording.status,
                        SessionRecording.display_id,
                    )
                    .where(SessionRecording.organization_id == organization_id)
                    .where(SessionRecording.id.in_(session_ids))
                )
                metadata = {
                    str(row[0]): {
                        "started_at": row[1].isoformat() if row[1] else None,
                        "ended_at": row[2].isoformat() if row[2] else None,
                        "status": row[3],
                        "display_id": row[4],
                    }
                    for row in result.all()
                }
                for entry in raw_list:
                    session_id = str(entry.get("session"))
                    if session_id and not entry.get("content"):
                        session_meta = metadata.get(session_id, {})
                        if session_meta:
                            entry["content"] = (
                                f"{session_meta.get('outcome') or 'unknown'}; "
                                f"intent={session_meta.get('primary_intent') or 'n/a'}; "
                                f"friction={session_meta.get('friction_score') or 0}; "
                                f"rage={session_meta.get('rage_clicks') or 0}"
                            )
        except Exception:
            logger.exception("[PublicOrgAskService] failed to hydrate session metadata")

    # Limit evidence to five items and coerce into typed models
    evidence_items: List[EvidenceItem] = []
    for entry in raw_list[:5]:
        if entry.get("type") == "session":
            evidence_items.append(
                EvidenceItem(
                    type="session",
                    session=entry.get("session"),
                    content=entry.get("content") or "",
                )
            )
        else:
            evidence_items.append(
                EvidenceItem(
                    type="aggregate",
                    sessions=entry.get("sessions"),
                    content=entry.get("content") or "",
                )
            )

    response = OrgAskResponse(content=content, evidence=evidence_items)
    logger.info(
        "[PublicOrgAskService] done org=%s evidence_count=%s",
        organization_id,
        len(response.evidence or []),
    )
    return response
