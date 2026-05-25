"""
CDP-backed interaction capture for managed demo studio sessions.
"""

import asyncio
import base64
import json
import logging
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import websockets

from . import s3_storage
from .url_safety import normalize_public_browser_url

OnDisconnectCallback = Callable[[str], Coroutine[Any, Any, None]]

logger = logging.getLogger(__name__)

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
LISTENER_JS_PATH = ASSETS_DIR / "listener.js"
SAME_TAB_JS_PATH = ASSETS_DIR / "same_tab.js"


def _build_listener_script() -> str:
    return LISTENER_JS_PATH.read_text()


def _build_same_tab_script() -> str:
    return SAME_TAB_JS_PATH.read_text()


class CaptureService:
    """Owns long-lived CDP websocket connections for managed studio sessions."""

    BINDING_NAME = "__hobbesSendEvent"
    STALE_SESSION_SECONDS = 180 * 60
    EVENT_FLUSH_INTERVAL_SECONDS = 60

    # Path inside the Anchor Browser session where uploaded files are stored.
    ANCHOR_UPLOADS_DIR = "/tmp/my-files"

    # How long (seconds) to cache the S3 file listing per session before
    # refreshing.  Keeps the polling endpoint fast while still discovering
    # cross-container uploads within a few seconds.
    S3_FILE_LIST_CACHE_TTL = 5.0

    def __init__(self):
        self._sessions: dict[str, dict[str, Any]] = {}
        self._message_counter = 0
        self._on_disconnect_callbacks: dict[str, OnDisconnectCallback] = {}
        # Per-session uploaded file metadata.  Each entry stores the
        # filename, raw bytes, and MIME type so that resolve_file_chooser
        # can inject the content directly via CDP (the browser sandbox
        # prevents reading files from /tmp/my-files/ via
        # DOM.setFileInputFiles).
        self._uploaded_files: dict[str, list[dict[str, Any]]] = {}
        # Per-session pending file chooser event (set when CDP fires
        # Page.fileChooserOpened while interception is enabled).
        self._pending_file_chooser: dict[str, dict[str, Any]] = {}
        # Short-lived cache for S3 file listings to avoid hitting S3 on
        # every poll.  Maps session_id -> (monotonic_timestamp, filenames).
        self._s3_file_list_cache: dict[str, tuple[float, list[str]]] = {}

    def has_active_capture(self, session_id: str) -> bool:
        """Return whether a CDP capture connection is currently active for *session_id*."""
        return session_id in self._sessions

    def register_on_disconnect(self, session_id: str, callback: OnDisconnectCallback) -> None:
        """Register a callback to fire when the CDP connection for *session_id* closes."""
        self._on_disconnect_callbacks[session_id] = callback

    def _fire_on_disconnect(self, session_id: str) -> None:
        callback = self._on_disconnect_callbacks.pop(session_id, None)
        if callback is not None:
            asyncio.create_task(self._safe_on_disconnect(session_id, callback))

    @staticmethod
    async def _safe_on_disconnect(session_id: str, callback: OnDisconnectCallback) -> None:
        try:
            await callback(session_id)
        except Exception:
            logger.exception("on_disconnect callback failed for session %s", session_id)

    def _next_message_id(self) -> int:
        self._message_counter += 1
        return self._message_counter

    async def _send_cdp(
        self,
        ws,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        cdp_session_id: str | None = None,
    ) -> dict[str, Any]:
        message_id = self._next_message_id()
        payload = {"id": message_id, "method": method}
        if params:
            payload["params"] = params
        if cdp_session_id:
            payload["sessionId"] = cdp_session_id
        await ws.send(json.dumps(payload))

        while True:
            raw = await ws.recv()
            response = json.loads(raw)
            if response.get("id") == message_id:
                if "error" in response:
                    logger.error("CDP error for %s: %s", method, response["error"])
                return response

    async def _attach_to_primary_page(self, ws) -> str:
        for _ in range(20):
            targets_response = await self._send_cdp(ws, "Target.getTargets")
            target_infos = targets_response.get("result", {}).get("targetInfos", [])
            for target in target_infos:
                if target.get("type") != "page":
                    continue
                url = target.get("url", "")
                if url.startswith("devtools://"):
                    continue
                attach_response = await self._send_cdp(
                    ws,
                    "Target.attachToTarget",
                    {
                        "targetId": target["targetId"],
                        "flatten": True,
                    },
                )
                attached_session_id = attach_response.get("result", {}).get("sessionId")
                if attached_session_id:
                    return attached_session_id
            await asyncio.sleep(0.25)

        raise RuntimeError("No page target available for CDP capture.")

    async def start_capture(self, ws_endpoint: str, session_id: str) -> None:
        if not ws_endpoint:
            raise RuntimeError(f"No CDP websocket endpoint available for session {session_id}")

        self._prune_stale_sessions()
        ws = await websockets.connect(ws_endpoint)
        events: list[dict[str, Any]] = []

        try:
            target_session_id = await self._attach_to_primary_page(ws)
            await self._send_cdp(ws, "Page.enable", cdp_session_id=target_session_id)
            # DOM.enable is required for DOM.setFileInputFiles to route
            # backendNodeId-based commands through this session. Without it the
            # command returns success but silently no-ops, so the file chooser
            # closes client-side while the input stays empty.
            await self._send_cdp(ws, "DOM.enable", cdp_session_id=target_session_id)
            try:
                await self._send_cdp(
                    ws,
                    "Page.setInterceptFileChooserDialog",
                    {"enabled": True},
                    cdp_session_id=target_session_id,
                )
            except Exception:
                logger.warning(
                    "Failed to enable file chooser interception for session %s; "
                    "file upload via file inputs will not work",
                    session_id,
                    exc_info=True,
                )
            await self._send_cdp(ws, "Runtime.enable", cdp_session_id=target_session_id)
            await self._send_cdp(
                ws,
                "Page.addScriptToEvaluateOnNewDocument",
                {"source": _build_same_tab_script()},
                cdp_session_id=target_session_id,
            )
            await self._send_cdp(
                ws,
                "Runtime.evaluate",
                {"expression": _build_same_tab_script(), "returnByValue": True},
                cdp_session_id=target_session_id,
            )
            await self._send_cdp(
                ws,
                "Runtime.addBinding",
                {"name": self.BINDING_NAME},
                cdp_session_id=target_session_id,
            )
            await self._send_cdp(
                ws,
                "Page.addScriptToEvaluateOnNewDocument",
                {"source": _build_listener_script()},
                cdp_session_id=target_session_id,
            )
            await self._send_cdp(
                ws,
                "Runtime.evaluate",
                {"expression": _build_listener_script(), "returnByValue": True},
                cdp_session_id=target_session_id,
            )
        except Exception:
            await ws.close()
            raise

        start_time = time.time()
        pending_commands: dict[int, asyncio.Future] = {}
        task = asyncio.create_task(
            self._collect_events(
                ws,
                session_id,
                events,
                start_time,
                pending_commands,
                target_session_id,
            )
        )
        flush_task = asyncio.create_task(
            self._periodic_event_flush(session_id, events)
        )
        self._sessions[session_id] = {
            "ws": ws,
            "task": task,
            "flush_task": flush_task,
            "events": events,
            "flushed_count": 0,
            "pending_commands": pending_commands,
            "cdp_session_id": target_session_id,
            "start_time": start_time,
            "last_event_time": start_time,
        }
        self._uploaded_files.setdefault(session_id, [])
        self._pending_file_chooser.pop(session_id, None)
        logger.info("Capture active for demo studio session %s", session_id)

    def _prune_stale_sessions(self) -> None:
        now = time.time()
        stale_session_ids: list[str] = []
        for session_id, session_info in self._sessions.items():
            task = session_info.get("task")
            last_event_time = float(session_info.get("last_event_time") or 0)
            if (task and task.done()) or (last_event_time and now - last_event_time >= self.STALE_SESSION_SECONDS):
                if task and not task.done():
                    task.cancel()
                flush_task = session_info.get("flush_task")
                if flush_task and not flush_task.done():
                    flush_task.cancel()
                pending_commands = session_info.get("pending_commands") or {}
                for future in pending_commands.values():
                    if not future.done():
                        future.cancel()
                stale_session_ids.append(session_id)

        for session_id in stale_session_ids:
            self._sessions.pop(session_id, None)
            self._uploaded_files.pop(session_id, None)
            self._pending_file_chooser.pop(session_id, None)
            self._s3_file_list_cache.pop(session_id, None)
            self._fire_on_disconnect(session_id)

    async def _collect_events(
        self,
        ws,
        session_id: str,
        events: list[dict[str, Any]],
        start_time: float,
        pending_commands: dict[int, asyncio.Future],
        cdp_session_id: str,
    ) -> None:
        last_nav_url: str | None = None
        try:
            async for raw in ws:
                try:
                    message = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                message_id = message.get("id")
                if message_id is not None and message_id in pending_commands:
                    future = pending_commands.pop(message_id)
                    if not future.done():
                        future.set_result(message)
                    continue

                if message.get("sessionId") not in {None, cdp_session_id}:
                    continue

                method = message.get("method")
                if (
                    method == "Runtime.bindingCalled"
                    and message.get("params", {}).get("name") == self.BINDING_NAME
                ):
                    payload = message.get("params", {}).get("payload", "")
                    try:
                        event = json.loads(payload)
                    except json.JSONDecodeError:
                        logger.warning("Invalid capture payload for session %s", session_id)
                        continue

                    now = time.time()
                    event["ms_since_start"] = int((now - start_time) * 1000)
                    events.append(event)
                    session_info = self._sessions.get(session_id)
                    if session_info:
                        session_info["last_event_time"] = now
                    if event.get("event_type") == "navigation":
                        last_nav_url = event.get("event_data", {}).get("url")
                    continue

                if method == "Page.fileChooserOpened":
                    params = message.get("params", {})
                    self._pending_file_chooser[session_id] = {
                        "mode": params.get("mode", "selectSingle"),
                        "backendNodeId": params.get("backendNodeId"),
                        "frameId": params.get("frameId"),
                    }
                    logger.info(
                        "File chooser opened for session %s (mode=%s)",
                        session_id,
                        params.get("mode"),
                    )
                    continue

                if method == "Page.frameNavigated":
                    frame = message.get("params", {}).get("frame", {})
                    if frame.get("parentId"):
                        continue
                    url = frame.get("url", "")
                    if not url or url.startswith("about:") or url.startswith("chrome"):
                        continue
                    if url == last_nav_url:
                        continue
                    now = time.time()
                    events.append(
                        {
                            "event_type": "navigation",
                            "event_data": {
                                "url": url,
                                "previousUrl": last_nav_url or "",
                                "navigationType": "pageLoad",
                            },
                            "page_url": url,
                            "ms_since_start": int((now - start_time) * 1000),
                        }
                    )
                    session_info = self._sessions.get(session_id)
                    if session_info:
                        session_info["last_event_time"] = now
                    last_nav_url = url
        except websockets.ConnectionClosed:
            logger.info(
                "CDP connection closed for demo studio session %s after %d events",
                session_id,
                len(events),
            )
            self._fire_on_disconnect(session_id)
        except asyncio.CancelledError:
            logger.info(
                "Capture cancelled for demo studio session %s after %d events",
                session_id,
                len(events),
            )
        except Exception:
            logger.exception("Capture loop failed for demo studio session %s", session_id)
            self._fire_on_disconnect(session_id)
        finally:
            session_info = self._sessions.get(session_id)
            if session_info:
                pending_commands = session_info.get("pending_commands") or {}
                for future in pending_commands.values():
                    if not future.done():
                        future.cancel()

    async def send_command(
        self,
        session_id: str,
        method: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send a CDP command over the active websocket and await its response."""
        self._prune_stale_sessions()
        session_info = self._sessions.get(session_id)
        if not session_info:
            raise ValueError(f"No active capture session found for {session_id}")

        ws = session_info["ws"]
        pending_commands = session_info["pending_commands"]
        cdp_session_id = session_info["cdp_session_id"]

        message_id = self._next_message_id()
        future = asyncio.get_running_loop().create_future()
        pending_commands[message_id] = future

        payload = {"id": message_id, "method": method}
        if params:
            payload["params"] = params
        if cdp_session_id:
            payload["sessionId"] = cdp_session_id

        await ws.send(json.dumps(payload))
        return await future

    async def navigate_to(self, session_id: str, url: str) -> str:
        """Navigate the active managed browser page to a URL via CDP."""
        try:
            normalized_url = normalize_public_browser_url(url)
        except ValueError as exc:
            raise ValueError("Navigation URL must be a valid public http or https URL.") from exc
        response = await self.send_command(
            session_id,
            "Page.navigate",
            {"url": normalized_url},
        )
        if "error" in response:
            logger.error("CDP navigate error for session %s: %s", session_id, response["error"])
            raise RuntimeError(f"CDP navigate failed: {response['error']}")
        return normalized_url

    async def _periodic_event_flush(self, session_id: str, events: list[dict[str, Any]]) -> None:
        """Periodically persist captured events to the database so they survive
        unexpected disconnects.  Only flushes events that haven't been flushed yet."""
        try:
            while True:
                await asyncio.sleep(self.EVENT_FLUSH_INTERVAL_SECONDS)
                session_info = self._sessions.get(session_id)
                if not session_info:
                    break
                flushed_count = session_info.get("flushed_count", 0)
                new_events = events[flushed_count:]
                if not new_events:
                    continue
                try:
                    from db.postgres.postgres_session import get_postgres_session
                    from db.repositories.demo_recording_event_repository import DemoRecordingEventRepository

                    async with get_postgres_session() as db_session:
                        repo = DemoRecordingEventRepository(db_session)
                        await repo.create_events_bulk(session_id, new_events)
                        # create_events_bulk commits internally.  Update
                        # flushed_count immediately after it returns
                        # successfully (commit + refresh both completed).
                        # If CancelledError interrupts create_events_bulk
                        # we intentionally leave flushed_count unchanged —
                        # this may cause duplicates if the commit succeeded
                        # before the cancellation, but duplicates are
                        # preferable to silently dropping events.
                        session_info["flushed_count"] = flushed_count + len(new_events)
                    logger.debug(
                        "Flushed %d events for session %s (total flushed: %d)",
                        len(new_events),
                        session_id,
                        session_info["flushed_count"],
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.warning(
                        "Failed to flush events for session %s",
                        session_id,
                        exc_info=True,
                    )
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.warning("Periodic event flush loop failed for %s", session_id, exc_info=True)

    # ------------------------------------------------------------------
    # File upload helpers
    # ------------------------------------------------------------------

    @staticmethod
    def sanitize_filename(raw: str) -> str:
        """Strip path prefixes and reject names that could escape the uploads dir.

        Raises :class:`ValueError` for invalid names.
        """
        # Strip any directory components supplied by the client.
        name = raw.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if not name or any(seg == ".." for seg in name.split("/")):
            raise ValueError(f"Invalid filename: {raw!r}")
        return name

    async def register_uploaded_file(
        self,
        session_id: str,
        filename: str,
        file_bytes: bytes,
        content_type: str,
    ) -> None:
        """Record an uploaded file with its content for later CDP injection.

        If a file with the same name already exists for this session it is
        replaced (user re-uploaded a corrected version), preventing stale
        bytes from being injected and avoiding duplicate entries / memory
        growth.

        When S3 storage is configured (multi-container deployments) the
        bytes are persisted to S3 so that any ECS task can retrieve them.
        A lightweight in-memory cache is kept so that resolves hitting the
        same container avoid the S3 round-trip.
        """
        # In-memory cache first (fast path for same-container resolves).
        # Populated before S3 so that a transient S3 failure still allows
        # file-chooser resolution on the same container.
        entries = self._uploaded_files.setdefault(session_id, [])
        replaced = False
        for i, entry in enumerate(entries):
            if entry["filename"] == filename:
                entries[i] = {
                    "filename": filename,
                    "bytes": file_bytes,
                    "content_type": content_type,
                }
                replaced = True
                break
        if not replaced:
            entries.append(
                {
                    "filename": filename,
                    "bytes": file_bytes,
                    "content_type": content_type,
                }
            )

        # Persist to S3 (shared across containers).  Non-fatal: the
        # in-memory cache is already populated so same-container resolves
        # still work even if S3 is temporarily unavailable.
        if s3_storage.is_enabled():
            try:
                await asyncio.to_thread(
                    s3_storage.put_file, session_id, filename, file_bytes, content_type
                )
                # Invalidate S3 file-list cache so the next get_uploaded_files
                # call on this container reflects the new file immediately.
                # Only on success — a failed upload doesn't change S3 state,
                # so the old cached listing is still valid and serves as the
                # stale-cache fallback in get_uploaded_files.
                self._s3_file_list_cache.pop(session_id, None)
            except Exception:
                logger.warning(
                    "S3 upload failed for %s in session %s (in-memory cache still populated)",
                    filename,
                    session_id,
                    exc_info=True,
                )

    async def get_uploaded_files(self, session_id: str) -> list[str]:
        """Return list of filenames uploaded to the Anchor session.

        Merges the in-memory cache with S3 so that files uploaded on a
        different container are visible.  The S3 listing is cached for a
        few seconds to avoid hitting S3 on every poll (the frontend polls
        every ~2 s).
        """
        local_names = {f["filename"] for f in self._uploaded_files.get(session_id, [])}

        if s3_storage.is_enabled():
            now = time.monotonic()
            cached = self._s3_file_list_cache.get(session_id)
            if cached and (now - cached[0]) < self.S3_FILE_LIST_CACHE_TTL:
                # Cache hit — use the stored listing.
                local_names.update(cached[1])
            else:
                try:
                    s3_names = await asyncio.to_thread(
                        s3_storage.list_files, session_id
                    )
                    self._s3_file_list_cache[session_id] = (now, s3_names)
                    local_names.update(s3_names)
                except Exception:
                    # On failure, use stale cache if available.
                    if cached:
                        local_names.update(cached[1])
                    logger.warning(
                        "S3 list_files failed for session %s, returning in-memory only",
                        session_id,
                        exc_info=True,
                    )

        return sorted(local_names)

    def get_pending_file_chooser(self, session_id: str) -> dict[str, Any] | None:
        """Return the pending file chooser event, or *None* if there is none."""
        return self._pending_file_chooser.get(session_id)

    async def _lookup_uploaded_file(
        self, session_id: str, filename: str
    ) -> dict[str, Any] | None:
        """Find the stored upload entry for *filename* (case-sensitive).

        Checks the in-memory cache first.  Falls back to S3 when the
        cache misses (request routed to a different container than the
        one that handled the upload).
        """
        for entry in self._uploaded_files.get(session_id, []):
            if entry["filename"] == filename:
                return entry

        # S3 fallback for multi-container deployments.
        # boto3 is synchronous — run in a thread to avoid blocking the
        # asyncio event loop.
        if s3_storage.is_enabled():
            try:
                file_bytes, content_type = await asyncio.to_thread(
                    s3_storage.get_file, session_id, filename
                )
                entry = {
                    "filename": filename,
                    "bytes": file_bytes,
                    "content_type": content_type,
                }
                # Populate in-memory cache for subsequent lookups.
                self._uploaded_files.setdefault(session_id, []).append(entry)
                logger.info(
                    "Loaded %s from S3 for session %s (cache miss)",
                    filename,
                    session_id,
                )
                return entry
            except FileNotFoundError:
                return None
            except Exception:
                logger.warning(
                    "S3 get_file failed for %s in session %s, treating as not found",
                    filename,
                    session_id,
                    exc_info=True,
                )
                return None

        return None

    async def resolve_file_chooser(
        self,
        session_id: str,
        filenames: list[str],
    ) -> dict[str, Any]:
        """Fulfil the pending file chooser by injecting file content via CDP.

        Earlier versions passed filesystem paths to ``DOM.setFileInputFiles``,
        but the Anchor Chromium sandbox prevents the browser process from
        reading ``/tmp/my-files/``, resulting in 0-byte File objects.

        The new approach:
        1. Resolve the ``<input>`` element's JS object via ``DOM.resolveNode``.
        2. Base64-encode the file bytes we kept in memory from the upload.
        3. Use ``Runtime.callFunctionOn`` to build a ``DataTransfer``, populate
           it with real ``File`` objects, assign ``element.files``, and
           dispatch a ``change`` + ``input`` event so the page's JS picks up
           the selection.
        """
        # Validate filenames and look up stored bytes BEFORE consuming the
        # pending chooser so that a validation failure allows retry.
        file_entries: list[dict[str, Any]] = []
        for name in filenames:
            clean = self.sanitize_filename(name)
            entry = await self._lookup_uploaded_file(session_id, clean)
            if entry is None:
                raise ValueError(
                    f"File {clean!r} was not uploaded for session {session_id}."
                )
            file_entries.append(entry)

        pending = self._pending_file_chooser.get(session_id)
        if not pending:
            raise ValueError("No pending file chooser for this session.")

        backend_node_id = pending.get("backendNodeId")
        if backend_node_id is None:
            raise ValueError(
                "No backendNodeId in the pending file chooser event; "
                "cannot resolve without an element reference."
            )

        logger.info(
            "Resolving file chooser for session %s — injecting %d file(s) "
            "via DataTransfer (backendNodeId=%s)",
            session_id,
            len(file_entries),
            backend_node_id,
        )

        # 1. Get a RemoteObjectId for the <input> element.
        resolve_resp = await self.send_command(
            session_id,
            "DOM.resolveNode",
            {"backendNodeId": backend_node_id},
        )
        if "error" in resolve_resp:
            raise RuntimeError(
                f"DOM.resolveNode failed: {resolve_resp['error']}"
            )
        object_id = (
            resolve_resp.get("result", {})
            .get("object", {})
            .get("objectId")
        )
        if not object_id:
            raise RuntimeError(
                "DOM.resolveNode did not return an objectId — "
                "the element may have been removed from the DOM."
            )

        # 2. Build a JSON array describing each file (base64 content).
        files_payload: list[dict[str, str]] = []
        for entry in file_entries:
            files_payload.append(
                {
                    "name": entry["filename"],
                    "type": entry["content_type"],
                    "b64": base64.b64encode(entry["bytes"]).decode(),
                }
            )

        # 3. Inject files via Runtime.callFunctionOn.
        #    The function receives the <input> element as `this` and the
        #    files descriptor array as the first argument.
        inject_fn = """
function(filesDesc) {
    const dt = new DataTransfer();
    for (const f of filesDesc) {
        const bytes = Uint8Array.from(atob(f.b64), c => c.charCodeAt(0));
        dt.items.add(new File([bytes], f.name, { type: f.type }));
    }
    this.files = dt.files;
    this.dispatchEvent(new Event('input',  { bubbles: true }));
    this.dispatchEvent(new Event('change', { bubbles: true }));
    return { fileCount: dt.files.length };
}
""".strip()

        inject_resp = await self.send_command(
            session_id,
            "Runtime.callFunctionOn",
            {
                "objectId": object_id,
                "functionDeclaration": inject_fn,
                "arguments": [{"value": files_payload}],
                "returnByValue": True,
                "awaitPromise": False,
            },
        )
        if "error" in inject_resp:
            raise RuntimeError(
                f"Runtime.callFunctionOn (file inject) failed: "
                f"{inject_resp['error']}"
            )
        inject_value = (
            inject_resp.get("result", {}).get("result", {}).get("value")
        )
        logger.info(
            "File injection result for session %s: %s",
            session_id,
            inject_value,
        )

        response = inject_resp

        # Best-effort: dismiss the intercepted file chooser dialog.
        # Page.handleFileChooser is unsupported on some Chromium builds
        # (Anchor's returns -32601) — that's fine, the DataTransfer
        # approach already set the files on the input.
        try:
            release = await self.send_command(
                session_id,
                "Page.handleFileChooser",
                {"action": "cancel"},
            )
            if "error" in release:
                logger.debug(
                    "Page.handleFileChooser(cancel) returned error for "
                    "session %s (expected on Anchor): %s",
                    session_id,
                    release.get("error"),
                )
        except Exception:
            logger.debug(
                "Page.handleFileChooser(cancel) failed for session %s "
                "(expected on Anchor)",
                session_id,
                exc_info=True,
            )

        # Only consume the pending state after injection succeeds.
        self._pending_file_chooser.pop(session_id, None)
        logger.info(
            "Resolved file chooser for session %s with %d file(s)",
            session_id,
            len(filenames),
        )
        return response

    async def cancel_file_chooser(self, session_id: str) -> None:
        """Dismiss the pending file chooser without selecting files.

        Always clears the pending state regardless of whether the CDP command
        succeeds.  On some Chromium builds ``Page.handleFileChooser`` silently
        no-ops or errors; leaving the pending flag set causes the frontend poll
        to re-detect ``pending=true`` every 500ms and the overlay keeps
        re-appearing after the user dismisses it.
        """
        pending = self._pending_file_chooser.get(session_id)
        if not pending:
            return

        # Always clear pending state first so the frontend stops showing the
        # overlay even if the CDP command below fails.
        self._pending_file_chooser.pop(session_id, None)

        # Best-effort CDP cancel — log failures but don't raise so the caller
        # (and therefore the frontend) always sees a clean dismiss.
        try:
            response = await self.send_command(
                session_id,
                "Page.handleFileChooser",
                {"action": "cancel"},
            )
            if "error" in response:
                logger.warning(
                    "CDP cancel file chooser returned error for session %s: %s",
                    session_id,
                    response["error"],
                )
        except Exception:
            logger.warning(
                "CDP cancel file chooser failed for session %s",
                session_id,
                exc_info=True,
            )

    async def drain_and_stop(self, session_id: str) -> list[dict[str, Any]]:
        # Remove the disconnect callback first so it doesn't fire during
        # an intentional stop (the caller handles status transitions).
        self._on_disconnect_callbacks.pop(session_id, None)

        session_info = self._sessions.pop(session_id, None)
        if not session_info:
            logger.warning("No active capture session found for %s", session_id)
            return []

        session_info["task"].cancel()

        # Cancel the periodic flush task and await its completion so that
        # flushed_count is stable when we read it below.  The task's
        # CancelledError handler ensures it exits cleanly.
        flush_task = session_info.get("flush_task")
        if flush_task:
            flush_task.cancel()
            try:
                await flush_task
            except (asyncio.CancelledError, Exception):
                pass

        ws = session_info["ws"]
        if ws.state.name == "OPEN":
            asyncio.create_task(ws.close())

        events = session_info["events"]
        flushed_count = session_info.get("flushed_count", 0)
        logger.info(
            "Returning %d captured events for %s (%d already flushed to DB)",
            len(events),
            session_id,
            flushed_count,
        )
        # Return only the events that haven't been flushed yet — the caller
        # will persist these.  Previously-flushed events are already in the DB.

        # Clean up file-upload bookkeeping for the session.
        self._uploaded_files.pop(session_id, None)
        self._pending_file_chooser.pop(session_id, None)
        self._s3_file_list_cache.pop(session_id, None)

        # Best-effort S3 cleanup (lifecycle rule is the safety net).
        if s3_storage.is_enabled():
            try:
                await asyncio.to_thread(
                    s3_storage.delete_session_files, session_id
                )
            except Exception:
                logger.warning(
                    "S3 cleanup failed for session %s (lifecycle rule will handle it)",
                    session_id,
                    exc_info=True,
                )

        return events[flushed_count:]


capture_service = CaptureService()
