"""
Session Analytics API - Ask Hobbes endpoint
"""
import json
import logging
import os as _os
from typing import Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import select, func as sa_func, delete as sa_delete, update as sa_update

from .models.org import (
    OrgAskRequest,
    AskHobbesHistoryItem,
    AskHobbesHistoryListResponse,
    AskHobbesChatDetailResponse,
    AskHobbesChatItem,
    AskHobbesChatListResponse,
    AskHobbesChatUpdateRequest,
)
from .services.claude_org_ask_service import (
    _anthropic_client,
    _build_system_prompt,
    _execute_sql_readonly,
    _validate_sql,
    _infer_evidence_mode_from_prompt,
    _json_safe,
    TOOLS as CLAUDE_TOOLS,
    DEFAULT_MODEL as CLAUDE_DEFAULT_MODEL,
)
from .utils.text import extract_json_segment
from auth.dependencies import get_current_user, ensure_user_org_access
from auth.schemas import UserResponse
from db.models.ask_hobbes_chat import AskHobbesChat
from db.models.ask_hobbes_history import AskHobbesHistory
from db.postgres.postgres_session import get_postgres_session

router = APIRouter(prefix="/api/session-analytics", tags=["Session Analytics"])

logger = logging.getLogger(__name__)


def _build_chat_title(prompt: str) -> str:
    title = " ".join((prompt or "").strip().split())
    if not title:
        return "Untitled chat"
    if len(title) <= 120:
        return title
    return f"{title[:117].rstrip()}..."


def _parse_uuid(value: str, field_name: str) -> UUID:
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"Invalid {field_name}")


def _serialize_history_item(row: AskHobbesHistory) -> AskHobbesHistoryItem:
    return AskHobbesHistoryItem(
        id=str(row.id),
        organization_id=str(row.organization_id),
        user_id=str(row.user_id),
        prompt=row.prompt,
        response_content=row.response_content,
        evidence=row.evidence,
        created_at=row.created_at.isoformat() if row.created_at else "",
        chat_id=str(row.chat_id) if row.chat_id else None,
        turn_index=row.turn_index,
    )


def _serialize_chat_item(
    row: AskHobbesChat,
    message_count: int = 0,
    latest_prompt: Optional[str] = None,
) -> AskHobbesChatItem:
    return AskHobbesChatItem(
        id=str(row.id),
        organization_id=str(row.organization_id),
        user_id=str(row.user_id),
        title=row.title,
        created_at=row.created_at.isoformat() if row.created_at else "",
        updated_at=row.updated_at.isoformat() if row.updated_at else "",
        message_count=message_count,
        latest_prompt=latest_prompt,
    )


def _user_has_org_access(user: UserResponse, organization_id: str) -> bool:
    """Check if user has access to organization."""
    org_str = str(organization_id)
    try:
        memberships = user.organizations or []
    except Exception:
        memberships = []
    for membership in memberships:
        if (membership or {}).get("organization_id") == org_str:
            return True
    return False


@router.post("/org/ask-stream")
async def ask_org_stream(
    req: OrgAskRequest,
    current_user: UserResponse = Depends(get_current_user),
):
    """SSE streaming endpoint using Claude Messages API with tool execution.
    Event protocol: content, tool_use, tool_result, thinking, evidence, done.
    """
    try:
        if not _user_has_org_access(current_user, req.organizationId):
            raise HTTPException(status_code=403, detail="You do not have access to this organization")

        current_user_id = UUID(str(current_user.id))
        organization_id = _parse_uuid(req.organizationId, "organizationId")
        chat_id = _parse_uuid(req.chatId, "chatId") if req.chatId else uuid4()
        is_new_chat = req.chatId is None
        chat_title = _build_chat_title(req.prompt)
        existing_chat_title = None
        persisted_turns = []
        next_turn_index = 0

        async with get_postgres_session() as db_sess:
            if req.chatId:
                chat = (
                    await db_sess.execute(
                        select(AskHobbesChat)
                        .where(AskHobbesChat.id == chat_id)
                        .where(AskHobbesChat.organization_id == organization_id)
                        .where(AskHobbesChat.user_id == current_user_id)
                    )
                ).scalar_one_or_none()
                if not chat:
                    raise HTTPException(status_code=404, detail="Ask Hobbes chat not found")
                existing_chat_title = chat.title

                persisted_turns = (
                    (
                        await db_sess.execute(
                            select(AskHobbesHistory)
                            .where(AskHobbesHistory.chat_id == chat_id)
                            .order_by(AskHobbesHistory.turn_index.asc(), AskHobbesHistory.created_at.asc())
                        )
                    )
                    .scalars()
                    .all()
                )
                max_turn_index = (
                    await db_sess.execute(
                        select(sa_func.max(AskHobbesHistory.turn_index))
                        .where(AskHobbesHistory.chat_id == chat_id)
                    )
                ).scalar()
                next_turn_index = (max_turn_index if max_turn_index is not None else -1) + 1
        effective_chat_title = existing_chat_title if not is_new_chat and existing_chat_title else chat_title

        conversation_history = []
        for turn in persisted_turns:
            if not turn.response_content:
                continue
            conversation_history.append({"role": "user", "content": turn.prompt})
            conversation_history.append({"role": "assistant", "content": turn.response_content})

        client = _anthropic_client()
        evidence_mode = _infer_evidence_mode_from_prompt(req.prompt)
        system_prompt = _build_system_prompt(req.organizationId, evidence_mode)
        model_name = _os.getenv("CLAUDE_ORG_ASK_MODEL", CLAUDE_DEFAULT_MODEL)
        include_thinking = req.includeThinking

        async def event_stream():
            # SSE helper
            def sse(event: str, data: str) -> bytes:
                lines = [f"event: {event}"]
                ds = data if isinstance(data, str) else str(data)
                for ln in ds.splitlines() or [""]:
                    lines.append(f"data: {ln}")
                lines.append("")
                lines.append("")
                return ("\n".join(lines)).encode("utf-8")

            logger.info("[Claude Stream] start org=%s prompt_len=%s thinking=%s", req.organizationId, len(req.prompt or ""), include_thinking)

            # Seed with server-owned conversation history for this chat only
            # (enables multi-turn flows without leaking context across threads).
            # Ensure the history ends with an assistant turn before we append the
            # new user prompt — the Anthropic API requires strictly alternating roles.
            messages = []
            for hist_msg in conversation_history:
                messages.append({"role": hist_msg["role"], "content": hist_msg["content"]})
            # Drop a trailing user message so we don't create consecutive user turns.
            if messages and messages[-1]["role"] == "user":
                messages.pop()
            # Drop leading assistant messages — Anthropic requires the first
            # message to have role="user".
            while messages and messages[0]["role"] != "user":
                messages.pop(0)
            messages.append({"role": "user", "content": req.prompt})

            # Build request kwargs
            request_kwargs = {
                "model": model_name,
                "max_tokens": 16000,
                "system": system_prompt,
                "messages": messages,
                "tools": CLAUDE_TOOLS,
            }

            # Add extended thinking if requested
            if include_thinking:
                request_kwargs["thinking"] = {
                    "type": "enabled",
                    "budget_tokens": 10000
                }

            thinking_text = None
            final_text = ""
            _collected_evidence = []

            # Up to 8 tool iterations (allows for error retries)
            for iteration in range(8):
                try:
                    response = await client.messages.create(**request_kwargs)
                except Exception as e:
                    logger.error("[Claude Stream] API call failed: %s", e)
                    yield sse("error", json.dumps({"message": str(e)}))
                    yield sse("done", "{}")
                    return

                # Check for tool use blocks
                tool_use_blocks = [block for block in response.content if block.type == "tool_use"]

                if not tool_use_blocks:
                    # No more tool calls - extract final text and thinking
                    for block in response.content:
                        if block.type == "thinking":
                            thinking_text = block.thinking
                            # Emit thinking event if extended thinking was enabled
                            yield sse("thinking", json.dumps({"content": thinking_text}))
                        elif block.type == "text":
                            final_text += block.text
                    break

                # Process tool calls - first add assistant's response to messages
                assistant_content = []
                for block in response.content:
                    if block.type == "thinking":
                        thinking_text = block.thinking
                        yield sse("thinking", json.dumps({"content": thinking_text}))
                    elif block.type == "text":
                        # Don't emit content events during tool loop - only accumulate
                        assistant_content.append({"type": "text", "text": block.text})
                    elif block.type == "tool_use":
                        assistant_content.append({
                            "type": "tool_use",
                            "id": block.id,
                            "name": block.name,
                            "input": block.input
                        })
                        yield sse("tool_use", json.dumps({
                            "id": block.id,
                            "name": block.name,
                            "input": block.input
                        }))

                messages.append({"role": "assistant", "content": assistant_content})

                # Execute tools
                tool_results = []
                for tool_block in tool_use_blocks:
                    tool_name = tool_block.name
                    tool_input = tool_block.input
                    logger.info("[Claude Stream] tool_use: %s input=%s", tool_name, tool_input)

                    if tool_name == "execute_sql_readonly":
                        sql_query = tool_input.get("sql", "")
                        ok, msg = _validate_sql(sql_query, req.organizationId)
                        if not ok:
                            result_dict = {"error": f"SQL validation failed: {msg}"}
                            is_error = True
                        else:
                            result_dict = await _execute_sql_readonly(sql_query)
                            is_error = "error" in result_dict
                    elif tool_name.startswith("hobbes_"):
                        from .services.hobbes_action_tools import execute_hobbes_tool
                        result_dict = await execute_hobbes_tool(tool_name, tool_input, req.organizationId)
                        is_error = "error" in result_dict
                    else:
                        result_dict = {"error": f"Unknown tool: {tool_name}"}
                        is_error = True

                    # Build tool_result with proper JSON serialization
                    tool_result = {
                        "type": "tool_result",
                        "tool_use_id": tool_block.id,
                        "content": json.dumps(_json_safe(result_dict))
                    }
                    if is_error:
                        tool_result["is_error"] = True

                    tool_results.append(tool_result)

                    # Emit tool_result event
                    yield sse("tool_result", json.dumps({
                        "tool_use_id": tool_block.id,
                        "content": json.dumps(_json_safe(result_dict)),
                        "is_error": is_error
                    }))

                # Add tool results to messages
                messages.append({"role": "user", "content": tool_results})

            # Parse and emit evidence from final_text
            if final_text:
                try:
                    marker = "EVIDENCE_JSON:"
                    idx = final_text.rfind(marker)
                    if idx != -1:
                        # Extract JSON after marker
                        after = final_text[idx + len(marker):].strip()
                        json_text = extract_json_segment(after)
                        parsed = json.loads(json_text)
                        items = parsed.get("evidence") if isinstance(parsed, dict) else parsed

                        if isinstance(items, list):
                            # Categorize evidence
                            single_sessions = []
                            multi_sessions = []
                            for it in items[:5]:
                                if not isinstance(it, dict):
                                    continue
                                if isinstance(it.get("sessions"), list) and it.get("sessions"):
                                    multi_sessions.append({
                                        "sessions": [str(x) for x in it.get("sessions") if x],
                                        "content": (it.get("content") or it.get("description") or it.get("text") or ""),
                                    })
                                else:
                                    sid = it.get("session") or it.get("session_id")
                                    if sid:
                                        single_sessions.append({
                                            "session": str(sid),
                                            "content": (it.get("content") or it.get("description") or it.get("text") or ""),
                                        })

                            # Enrich single-session evidence with DB metadata
                            if single_sessions:
                                try:
                                    from sqlalchemy import select, func
                                    from db.models.session_recording import SessionRecording
                                    from db.models.session_sales_summary import SessionSalesSummary
                                    from db.models.session_objections import SessionObjections
                                    from db.models.session_topics import SessionTopics

                                    async with get_postgres_session() as db_sess:
                                        sids = [r["session"] for r in single_sessions]

                                        # Query sales analytics with objections and topics
                                        sales_q = (
                                            select(
                                                SessionRecording.id,
                                                SessionSalesSummary.email,
                                                SessionSalesSummary.outcome,
                                                SessionSalesSummary.qualification_status,
                                                SessionSalesSummary.booked_status,
                                                SessionSalesSummary.session_status,
                                                SessionSalesSummary.buying_intent,
                                                SessionSalesSummary.engagement_level,
                                                SessionSalesSummary.sentiment,
                                                SessionSalesSummary.next_steps,
                                                SessionSalesSummary.created_at,
                                                func.array_agg(func.distinct(SessionObjections.objection_type)).filter(
                                                    SessionObjections.objection_type.isnot(None)
                                                ).label('objection_types'),
                                                func.array_agg(func.distinct(SessionTopics.topic)).filter(
                                                    SessionTopics.topic.isnot(None)
                                                ).label('topics_discussed'),
                                            )
                                            .select_from(SessionRecording)
                                            .join(SessionSalesSummary, SessionSalesSummary.session_recording_id == SessionRecording.id)
                                            .outerjoin(SessionObjections, SessionObjections.session_recording_id == SessionRecording.id)
                                            .outerjoin(SessionTopics, SessionTopics.session_recording_id == SessionRecording.id)
                                            .where(SessionRecording.organization_id == req.organizationId)
                                            .where(SessionRecording.id.in_(sids))
                                            .group_by(
                                                SessionRecording.id,
                                                SessionSalesSummary.email,
                                                SessionSalesSummary.outcome,
                                                SessionSalesSummary.qualification_status,
                                                SessionSalesSummary.booked_status,
                                                SessionSalesSummary.session_status,
                                                SessionSalesSummary.buying_intent,
                                                SessionSalesSummary.engagement_level,
                                                SessionSalesSummary.sentiment,
                                                SessionSalesSummary.next_steps,
                                                SessionSalesSummary.created_at,
                                            )
                                        )
                                        sales_res = await db_sess.execute(sales_q)
                                        sales_rows = sales_res.all()
                                        sales_by_id = {str(r[0]): {
                                            "email": r[1],
                                            "outcome": r[2],
                                            "qualification_status": r[3],
                                            "booked_status": r[4],
                                            "session_status": r[5],
                                            "buying_intent": r[6],
                                            "engagement_level": r[7],
                                            "sentiment": r[8],
                                            "next_steps": r[9],
                                            "created_at": r[10].isoformat() if r[10] else None,
                                            "objection_types": [o for o in (r[11] or []) if o],
                                            "topics_discussed": [t for t in (r[12] or []) if t],
                                        } for r in sales_rows}

                                    # Build enriched evidence
                                    enriched = []
                                    for r in single_sessions:
                                        sid = r["session"]
                                        sales_meta = sales_by_id.get(str(sid), {})
                                        enriched_item = {
                                            "type": "session",
                                            "session": sid,
                                            "content": r.get("content", ""),
                                            **{k: v for k, v in sales_meta.items() if v},
                                        }
                                        enriched.append(enriched_item)

                                    if enriched:
                                        _collected_evidence.extend(enriched)
                                        yield sse("evidence", json.dumps(enriched))
                                except Exception as ee:
                                    logger.debug("[Claude Stream] evidence enrichment failed: %s", ee)

                            # Emit multi-session evidence
                            if multi_sessions:
                                out = []
                                for it in multi_sessions:
                                    out.append({
                                        "type": "aggregate",
                                        "sessions": it.get("sessions", []),
                                        "content": it.get("content", ""),
                                    })
                                _collected_evidence.extend(out)
                                yield sse("evidence", json.dumps(out))

                        # Strip EVIDENCE_JSON from final_text
                        final_text = final_text[:idx].rstrip()
                except Exception:
                    pass

            # Schedule persistence as a background task BEFORE the final yields
            # so it runs even if the client disconnects after receiving the response.
            async def _persist_history():
                try:
                    async with get_postgres_session() as db_sess:
                        if is_new_chat:
                            db_sess.add(AskHobbesChat(
                                id=chat_id,
                                organization_id=organization_id,
                                user_id=current_user_id,
                                title=chat_title,
                            ))
                        else:
                            await db_sess.execute(
                                sa_update(AskHobbesChat)
                                .where(AskHobbesChat.id == chat_id)
                                .where(AskHobbesChat.user_id == current_user_id)
                                .values(updated_at=sa_func.now())
                            )
                        history_entry = AskHobbesHistory(
                            organization_id=organization_id,
                            user_id=current_user_id,
                            chat_id=chat_id,
                            turn_index=next_turn_index,
                            prompt=req.prompt,
                            response_content=final_text or None,
                            evidence=_collected_evidence if _collected_evidence else None,
                        )
                        db_sess.add(history_entry)
                        await db_sess.commit()
                    return True
                except Exception as persist_err:
                    logger.warning("[Claude Stream] failed to persist history: %s", persist_err)
                    return False

            persisted_ok = await _persist_history()

            if persisted_ok:
                yield sse("chat", json.dumps({
                    "chatId": str(chat_id),
                    "isNew": is_new_chat,
                    "title": effective_chat_title,
                }))

            # Final response - send as plain text without EVIDENCE_JSON
            yield sse("final_content", final_text)
            yield sse("done", "{}")

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("[ask_org_stream] Unexpected error")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/org/ask-chats", response_model=AskHobbesChatListResponse)
async def list_ask_chats(
    organizationId: str = Query(..., description="Organization ID"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    current_user: UserResponse = Depends(get_current_user),
):
    """Return private Ask Hobbes chat threads for the current user."""
    ensure_user_org_access(current_user, organizationId)
    current_user_id = UUID(str(current_user.id))
    organization_uuid = _parse_uuid(organizationId, "organizationId")

    async with get_postgres_session() as db_sess:
        count_q = (
            select(sa_func.count())
            .select_from(AskHobbesChat)
            .where(AskHobbesChat.organization_id == organization_uuid)
            .where(AskHobbesChat.user_id == current_user_id)
        )
        total = (await db_sess.execute(count_q)).scalar() or 0

        chats = (
            (
                await db_sess.execute(
                    select(AskHobbesChat)
                    .where(AskHobbesChat.organization_id == organization_uuid)
                    .where(AskHobbesChat.user_id == current_user_id)
                    .order_by(AskHobbesChat.updated_at.desc(), AskHobbesChat.created_at.desc())
                    .offset(offset)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )

        items = []
        for chat in chats:
            message_count = (
                await db_sess.execute(
                    select(sa_func.count())
                    .select_from(AskHobbesHistory)
                    .where(AskHobbesHistory.chat_id == chat.id)
                )
            ).scalar() or 0
            latest_prompt = (
                await db_sess.execute(
                    select(AskHobbesHistory.prompt)
                    .where(AskHobbesHistory.chat_id == chat.id)
                    .order_by(AskHobbesHistory.turn_index.desc(), AskHobbesHistory.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            items.append(_serialize_chat_item(chat, message_count, latest_prompt))

    return AskHobbesChatListResponse(items=items, total=total)


@router.get("/org/ask-chats/{chat_id}", response_model=AskHobbesChatDetailResponse)
async def get_ask_chat(
    chat_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """Return one private Ask Hobbes chat and its ordered turns."""
    current_user_id = UUID(str(current_user.id))
    chat_uuid = _parse_uuid(chat_id, "chatId")

    async with get_postgres_session() as db_sess:
        chat = (
            await db_sess.execute(
                select(AskHobbesChat)
                .where(AskHobbesChat.id == chat_uuid)
                .where(AskHobbesChat.user_id == current_user_id)
            )
        ).scalar_one_or_none()
        if not chat:
            raise HTTPException(status_code=404, detail="Ask Hobbes chat not found")
        ensure_user_org_access(current_user, str(chat.organization_id))

        turns = (
            (
                await db_sess.execute(
                    select(AskHobbesHistory)
                    .where(AskHobbesHistory.chat_id == chat.id)
                    .order_by(AskHobbesHistory.turn_index.asc(), AskHobbesHistory.created_at.asc())
                )
            )
            .scalars()
            .all()
        )

    return AskHobbesChatDetailResponse(
        chat=_serialize_chat_item(chat, len(turns), turns[-1].prompt if turns else None),
        turns=[_serialize_history_item(turn) for turn in turns],
    )


@router.patch("/org/ask-chats/{chat_id}", response_model=AskHobbesChatItem)
async def update_ask_chat(
    chat_id: str,
    req: AskHobbesChatUpdateRequest,
    current_user: UserResponse = Depends(get_current_user),
):
    """Rename a private Ask Hobbes chat."""
    current_user_id = UUID(str(current_user.id))
    chat_uuid = _parse_uuid(chat_id, "chatId")
    title = " ".join(req.title.strip().split())
    if not title:
        raise HTTPException(status_code=422, detail="Title must not be blank")

    async with get_postgres_session() as db_sess:
        chat = (
            await db_sess.execute(
                select(AskHobbesChat)
                .where(AskHobbesChat.id == chat_uuid)
                .where(AskHobbesChat.user_id == current_user_id)
            )
        ).scalar_one_or_none()
        if not chat:
            raise HTTPException(status_code=404, detail="Ask Hobbes chat not found")
        ensure_user_org_access(current_user, str(chat.organization_id))

        chat.title = title
        await db_sess.commit()
        await db_sess.refresh(chat)

    return _serialize_chat_item(chat)


@router.delete("/org/ask-chats/{chat_id}")
async def delete_ask_chat(
    chat_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """Delete a private Ask Hobbes chat and all turns."""
    current_user_id = UUID(str(current_user.id))
    chat_uuid = _parse_uuid(chat_id, "chatId")

    async with get_postgres_session() as db_sess:
        chat = (
            await db_sess.execute(
                select(AskHobbesChat)
                .where(AskHobbesChat.id == chat_uuid)
                .where(AskHobbesChat.user_id == current_user_id)
            )
        ).scalar_one_or_none()
        if not chat:
            raise HTTPException(status_code=404, detail="Ask Hobbes chat not found")
        ensure_user_org_access(current_user, str(chat.organization_id))

        await db_sess.execute(sa_delete(AskHobbesChat).where(AskHobbesChat.id == chat_uuid))
        await db_sess.commit()

    return {"ok": True}


@router.get("/org/ask-history", response_model=AskHobbesHistoryListResponse)
async def get_ask_history(
    organizationId: str = Query(..., description="Organization ID"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    current_user: UserResponse = Depends(get_current_user),
):
    """Return paginated Ask Hobbes conversation history for an organization."""
    ensure_user_org_access(current_user, organizationId)

    async with get_postgres_session() as db_sess:
        # Total count
        count_q = (
            select(sa_func.count())
            .select_from(AskHobbesHistory)
            .where(AskHobbesHistory.organization_id == organizationId)
            .where(AskHobbesHistory.user_id == current_user.id)
        )
        total = (await db_sess.execute(count_q)).scalar() or 0

        # Fetch page
        items_q = (
            select(AskHobbesHistory)
            .where(AskHobbesHistory.organization_id == organizationId)
            .where(AskHobbesHistory.user_id == current_user.id)
            .order_by(AskHobbesHistory.created_at.asc())
            .offset(offset)
            .limit(limit)
        )
        rows = (await db_sess.execute(items_q)).scalars().all()

        items = [_serialize_history_item(row) for row in rows]

    return AskHobbesHistoryListResponse(items=items, total=total)


@router.delete("/org/ask-history/{entry_id}")
async def delete_ask_history_entry(
    entry_id: str,
    current_user: UserResponse = Depends(get_current_user),
):
    """Delete a single Ask Hobbes history entry."""
    async with get_postgres_session() as db_sess:
        # Fetch the entry to verify org access
        row = (
            await db_sess.execute(
                select(AskHobbesHistory).where(AskHobbesHistory.id == entry_id)
            )
        ).scalar_one_or_none()

        if not row:
            raise HTTPException(status_code=404, detail="History entry not found")

        ensure_user_org_access(current_user, str(row.organization_id))
        if str(row.user_id) != str(current_user.id):
            raise HTTPException(status_code=404, detail="History entry not found")

        await db_sess.execute(
            sa_delete(AskHobbesHistory).where(AskHobbesHistory.id == entry_id)
        )
        await db_sess.commit()

    return {"ok": True}
