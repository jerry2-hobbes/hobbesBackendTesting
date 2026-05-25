"""Remote Chromium control for Daytona demo sandboxes.

This is an MVP shared-browser surface: the backend owns Chromium, captures
pixels from the exact viewport it controls, and forwards user/agent input into
that same viewport.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import shutil
import socket
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from fractions import Fraction
from io import BytesIO
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
import numpy as np
from PIL import Image
import websockets

from services.redis_service import get_redis


logger = logging.getLogger(__name__)


class RemoteBrowserError(RuntimeError):
    """Raised when a remote browser session cannot be controlled."""


REMOTE_BROWSER_OBSERVATION_SCRIPT = r"""
(() => {
  const INTERACTIVE_SELECTOR = [
    "button",
    "a[href]",
    "input",
    "textarea",
    "select",
    "tbody tr",
    "table tr",
    "[role]",
    "[onclick]",
    "[class*=\"cursor-pointer\"]",
    "[data-clickable=\"true\"]",
    "[tabindex]:not([tabindex=\"-1\"])",
    "[contenteditable=\"true\"]"
  ].join(",");

  const clip = (value, maxLength) => String(value || "")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, maxLength);

  const cssEscape = (value) => {
    if (window.CSS && CSS.escape) return CSS.escape(String(value));
    return String(value).replace(/[^a-zA-Z0-9_-]/g, "\\$&");
  };

  const cssPath = (element) => {
    if (!element || element === document.body) return "body";
    const parts = [];
    let current = element;
    while (current && current.nodeType === Node.ELEMENT_NODE && current !== document.body) {
      let part = current.tagName.toLowerCase();
      if (current.id) {
        part += "#" + cssEscape(current.id);
        parts.unshift(part);
        break;
      }
      const testId = current.getAttribute("data-testid");
      if (testId) {
        part += "[data-testid=" + cssEscape(testId) + "]";
        parts.unshift(part);
        break;
      }
      const parent = current.parentElement;
      if (parent) {
        const siblings = Array.from(parent.children).filter((child) => child.tagName === current.tagName);
        if (siblings.length > 1) part += ":nth-of-type(" + (siblings.indexOf(current) + 1) + ")";
      }
      parts.unshift(part);
      current = parent;
    }
    return parts.join(" > ");
  };

  const interactiveAncestor = (element) => {
    if (!element || !element.closest) return element;
    return element.closest(INTERACTIVE_SELECTOR) || element;
  };

  const roleForElement = (element) => {
    const explicitRole = element.getAttribute("role");
    if (explicitRole) return explicitRole;
    const tag = element.tagName ? element.tagName.toLowerCase() : "";
    const type = (element.getAttribute("type") || "").toLowerCase();
    if (tag === "a") return "link";
    if (tag === "button") return "button";
    if (tag === "textarea") return "textbox";
    if (tag === "select") return "combobox";
    if (tag === "tr") return "row";
    if (tag === "input") {
      if (["button", "submit", "reset", "image"].includes(type)) return "button";
      if (type === "checkbox") return "checkbox";
      if (type === "radio") return "radio";
      if (type === "range") return "slider";
      return "textbox";
    }
    if (element.isContentEditable) return "textbox";
    return tag || "element";
  };

  const textFromIds = (ids) => String(ids || "")
    .split(/\s+/)
    .map((id) => document.getElementById(id))
    .filter(Boolean)
    .map((element) => clip(element.innerText || element.textContent || "", 120))
    .filter(Boolean)
    .join(" | ");

  const nearbyText = (element) => {
    const chunks = [];
    const labelledBy = textFromIds(element.getAttribute("aria-labelledby"));
    if (labelledBy) chunks.push(labelledBy);
    if (element.labels) {
      for (const label of Array.from(element.labels)) {
        const text = clip(label.innerText || label.textContent || "", 120);
        if (text) chunks.push(text);
      }
    }
    const wrappingLabel = element.closest && element.closest("label");
    if (wrappingLabel) chunks.push(clip(wrappingLabel.innerText || wrappingLabel.textContent || "", 160));
    if (element.previousElementSibling) chunks.push(clip(element.previousElementSibling.innerText || element.previousElementSibling.textContent || "", 100));
    if (element.nextElementSibling) chunks.push(clip(element.nextElementSibling.innerText || element.nextElementSibling.textContent || "", 100));
    if (element.parentElement) chunks.push(clip(element.parentElement.innerText || element.parentElement.textContent || "", 220));
    return clip([...new Set(chunks.filter(Boolean))].join(" | "), 400);
  };

  const isVisibleInteractive = (element) => {
    if (!element || !(element instanceof Element)) return false;
    if (element.hasAttribute("disabled") || element.getAttribute("aria-hidden") === "true") return false;
    const style = window.getComputedStyle(element);
    if (style.visibility === "hidden" || style.display === "none" || Number(style.opacity) === 0) return false;
    const rect = element.getBoundingClientRect();
    if (rect.width < 1 || rect.height < 1) return false;
    if (rect.bottom < 0 || rect.right < 0 || rect.top > window.innerHeight || rect.left > window.innerWidth) return false;
    return true;
  };

  const elementSnapshot = (element, elementId) => {
    const rect = element.getBoundingClientRect();
    return {
      element_id: elementId,
      tag: element.tagName ? element.tagName.toLowerCase() : null,
      id: clip(element.getAttribute("id"), 120) || null,
      test_id: clip(element.getAttribute("data-testid"), 120) || null,
      role: roleForElement(element),
      text: clip(element.innerText || element.value || element.getAttribute("aria-label") || element.getAttribute("title") || "", 180),
      aria_label: clip(element.getAttribute("aria-label"), 180) || null,
      placeholder: clip(element.getAttribute("placeholder"), 180) || null,
      name: clip(element.getAttribute("name"), 120) || null,
      type: clip(element.getAttribute("type"), 80) || null,
      href: clip(element.href || element.getAttribute("href"), 400) || null,
      nearby_text: nearbyText(element) || null,
      selector: cssPath(element),
      bounds: {
        x: Math.round(rect.left),
        y: Math.round(rect.top),
        width: Math.round(rect.width),
        height: Math.round(rect.height)
      },
      visible: true
    };
  };

  const viewportText = () => {
    const chunks = [];
    const walker = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      const text = clip(node.nodeValue, 220);
      if (!text) continue;
      const parent = node.parentElement;
      if (!parent) continue;
      const style = window.getComputedStyle(parent);
      if (style.visibility === "hidden" || style.display === "none" || Number(style.opacity) === 0) continue;
      const range = document.createRange();
      range.selectNodeContents(node);
      const rects = Array.from(range.getClientRects());
      range.detach();
      const intersectsViewport = rects.some((rect) =>
        rect.width > 0
        && rect.height > 0
        && rect.bottom > 0
        && rect.right > 0
        && rect.top < window.innerHeight
        && rect.left < window.innerWidth
      );
      if (intersectsViewport) chunks.push(text);
      if (chunks.join(" ").length >= 4000) break;
    }
    return clip(chunks.join(" "), 4000);
  };

  const describeLoadingElement = (element) => {
    if (!element) return null;
    const rect = element.getBoundingClientRect ? element.getBoundingClientRect() : null;
    return {
      tag: element.tagName ? element.tagName.toLowerCase() : null,
      role: element.getAttribute ? element.getAttribute("role") : null,
      aria_label: element.getAttribute ? element.getAttribute("aria-label") : null,
      text: clip(element.innerText || element.textContent || "", 120),
      bounds: rect ? {
        x: Math.round(rect.left),
        y: Math.round(rect.top),
        width: Math.round(rect.width),
        height: Math.round(rect.height)
      } : null
    };
  };

  const loadingElements = Array.from(document.querySelectorAll([
    '[aria-busy="true"]',
    '[data-loading="true"]',
    '[data-state*="loading" i]',
    '[data-status*="loading" i]',
    '[role="progressbar"]',
    '[aria-label*="loading" i]',
    '[aria-label*="spinner" i]',
    '[class*="loading" i]',
    '[class*="spinner" i]',
    '[class*="skeleton" i]'
  ].join(","))).filter(isVisibleInteractive);

  const elements = [];
  const seen = new Set();
  for (const candidate of Array.from(document.querySelectorAll(INTERACTIVE_SELECTOR))) {
    const element = interactiveAncestor(candidate);
    if (!element || seen.has(element) || !isVisibleInteractive(element)) continue;
    seen.add(element);
    elements.push(elementSnapshot(element, "rb_el_" + (elements.length + 1)));
    if (elements.length >= 120) break;
  }

  const scrollableContainers = [];
  const scrollCandidates = [
    document.scrollingElement || document.documentElement,
    ...Array.from(document.querySelectorAll("main, section, article, aside, [role='main'], [role='dialog'], [role='tabpanel'], [class*='scroll'], [class*='overflow'], div"))
  ];
  const seenScrollables = new Set();
  for (const candidate of scrollCandidates) {
    if (!candidate || seenScrollables.has(candidate)) continue;
    seenScrollables.add(candidate);
    const style = window.getComputedStyle(candidate);
    const rect = candidate === document.scrollingElement || candidate === document.documentElement
      ? { left: 0, top: 0, width: window.innerWidth, height: window.innerHeight, right: window.innerWidth, bottom: window.innerHeight }
      : candidate.getBoundingClientRect();
    const canScrollY = candidate.scrollHeight > candidate.clientHeight + 24
      && !["hidden", "clip"].includes(style.overflowY);
    const visible = rect.width > 20
      && rect.height > 20
      && rect.bottom > 0
      && rect.right > 0
      && rect.top < window.innerHeight
      && rect.left < window.innerWidth;
    if (!canScrollY || !visible) continue;
    scrollableContainers.push({
      selector: candidate === document.scrollingElement || candidate === document.documentElement ? "document" : cssPath(candidate),
      role: candidate === document.scrollingElement || candidate === document.documentElement ? "document" : roleForElement(candidate),
      text: clip(candidate.innerText || candidate.textContent || "", 300),
      bounds: {
        x: Math.round(rect.left),
        y: Math.round(rect.top),
        width: Math.round(rect.width),
        height: Math.round(rect.height)
      },
      scroll_top: Math.round(candidate === document.scrollingElement || candidate === document.documentElement ? window.scrollY : candidate.scrollTop),
      scroll_height: Math.round(candidate.scrollHeight || document.documentElement.scrollHeight || 0),
      client_height: Math.round(candidate.clientHeight || window.innerHeight || 0),
      at_top: (candidate === document.scrollingElement || candidate === document.documentElement ? window.scrollY : candidate.scrollTop) <= 2,
      at_bottom: ((candidate === document.scrollingElement || candidate === document.documentElement ? window.scrollY : candidate.scrollTop) + (candidate.clientHeight || window.innerHeight)) >= (candidate.scrollHeight - 2)
    });
    if (scrollableContainers.length >= 12) break;
  }

  return {
    url: window.location.href,
    path: window.location.pathname,
    title: document.title,
    visible_text: viewportText(),
    viewport: {
      width: window.innerWidth,
      height: window.innerHeight,
      scroll_x: window.scrollX,
      scroll_y: window.scrollY,
      scroll_height: Math.max(
        document.documentElement && document.documentElement.scrollHeight || 0,
        document.body && document.body.scrollHeight || 0
      ),
      client_height: window.innerHeight,
      at_top: window.scrollY <= 2,
      at_bottom: window.scrollY + window.innerHeight >= Math.max(
        document.documentElement && document.documentElement.scrollHeight || 0,
        document.body && document.body.scrollHeight || 0
      ) - 2
    },
    scrollable_containers: scrollableContainers,
    loading_count: loadingElements.length,
    loading_signals: loadingElements.slice(0, 5).map(describeLoadingElement).filter(Boolean),
    interactive_elements: elements,
    ready_state: document.readyState
  };
})()
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _chromium_path() -> str:
    return (
        os.getenv("DAYTONA_REMOTE_BROWSER_CHROMIUM")
        or shutil.which("chromium")
        or shutil.which("chromium-browser")
        or shutil.which("google-chrome")
        or "/usr/bin/chromium"
    )


@dataclass
class RemoteBrowserSession:
    session_id: str
    sandbox_id: str
    organization_id: str
    url: str
    width: int
    height: int
    device_scale_factor: float
    port: int
    user_data_dir: str
    process: subprocess.Popen | None
    page_ws_url: str
    cdp_http_url: str | None = None
    input_controller_url: str | None = None
    input_controller_token: str | None = None
    runtime: str = "backend"
    created_at: float = field(default_factory=time.time)
    last_used_at: float = field(default_factory=time.time)
    last_persisted_at: float = field(default_factory=time.time)
    _closed: bool = False
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _websocket: Any | None = None
    _next_message_id: int = 0
    _peer_connections: set[Any] = field(default_factory=set)
    _screencast_task: asyncio.Task | None = None
    _screencast_websocket: Any | None = None
    _screencast_frame_event: asyncio.Event = field(default_factory=asyncio.Event)
    _screencast_frame_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _latest_screencast_frame: bytes | None = None
    _latest_screencast_quality: int = 0
    _latest_screencast_metadata: dict[str, Any] = field(default_factory=dict)
    _screencast_quality: int = 82
    _screencast_max_width: int | None = None
    _screencast_max_height: int | None = None

    async def close(self) -> None:
        self._closed = True
        if self._screencast_task is not None:
            self._screencast_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._screencast_task
            self._screencast_task = None
        if self.process is None:
            with contextlib.suppress(Exception):
                await self._send_cdp("Browser.close")
        if self._screencast_websocket is not None:
            with contextlib.suppress(Exception):
                await self._screencast_websocket.close()
            self._screencast_websocket = None
        for peer_connection in list(self._peer_connections):
            with contextlib.suppress(Exception):
                await peer_connection.close()
        self._peer_connections.clear()
        if self._websocket is not None:
            with contextlib.suppress(Exception):
                await self._websocket.close()
            self._websocket = None
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                await asyncio.to_thread(self.process.wait, 5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                await asyncio.to_thread(self.process.wait)
        if self.user_data_dir:
            shutil.rmtree(self.user_data_dir, ignore_errors=True)

    def register_peer_connection(self, peer_connection: Any) -> None:
        self._peer_connections.add(peer_connection)

    def unregister_peer_connection(self, peer_connection: Any) -> None:
        self._peer_connections.discard(peer_connection)

    async def _send_cdp(self, method: str, params: dict[str, Any] | None = None) -> Any:
        async with self._lock:
            async with _remote_browser_command_lock(self.session_id):
                return await self._send_cdp_locked(method, params)

    async def _send_cdp_locked(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self.last_used_at = time.time()
        self._next_message_id += 1
        message_id = self._next_message_id
        for attempt in range(2):
            websocket = await self._ensure_websocket()
            await websocket.send(
                json.dumps(
                    {
                        "id": message_id,
                        "method": method,
                        "params": params or {},
                    }
                )
            )
            try:
                while True:
                    raw = await asyncio.wait_for(websocket.recv(), timeout=10)
                    payload = json.loads(raw)
                    if payload.get("id") != message_id:
                        continue
                    if "error" in payload:
                        raise RemoteBrowserError(json.dumps(payload["error"]))
                    return payload.get("result")
            except RemoteBrowserError:
                raise
            except Exception:
                with contextlib.suppress(Exception):
                    await websocket.close()
                self._websocket = None
                if attempt == 1:
                    raise
        raise RemoteBrowserError("Failed to send Chromium DevTools command.")

    async def _ensure_websocket(self) -> Any:
        if self._websocket is not None:
            return self._websocket
        self._websocket = await websockets.connect(
            self.page_ws_url,
            max_size=32 * 1024 * 1024,
            ping_interval=None,
        )
        return self._websocket

    async def configure_page(self) -> None:
        await self._send_cdp("Page.enable")
        await self._send_cdp("Runtime.enable")
        await self._send_cdp(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": self.width,
                "height": self.height,
                "deviceScaleFactor": self.device_scale_factor,
                "mobile": False,
            },
        )
        await self._send_cdp("Page.navigate", {"url": self.url})
        await asyncio.sleep(1.5)
        self.start_screencast()

    def start_screencast(self) -> None:
        if self._screencast_task is not None and not self._screencast_task.done():
            return
        self._screencast_task = asyncio.create_task(self._run_screencast())

    def configure_screencast(self, *, quality: int, max_width: int | None = None, max_height: int | None = None) -> None:
        next_quality = max(1, min(100, int(quality)))
        next_max_width = max(1, int(max_width)) if max_width else None
        next_max_height = max(1, int(max_height)) if max_height else None
        if (
            self._screencast_quality == next_quality
            and self._screencast_max_width == next_max_width
            and self._screencast_max_height == next_max_height
        ):
            self.start_screencast()
            return
        self._screencast_quality = next_quality
        self._screencast_max_width = next_max_width
        self._screencast_max_height = next_max_height
        self._latest_screencast_quality = 0
        self._latest_screencast_frame = None
        self._screencast_frame_event.clear()
        if self._screencast_task is not None and not self._screencast_task.done():
            self._screencast_task.cancel()
        self._screencast_task = asyncio.create_task(self._run_screencast())

    async def _run_screencast(self) -> None:
        """Continuously cache browser-produced frames for low-latency streaming.

        CDP screencast frames are pushed by Chromium as the page changes. This
        avoids forcing a full Page.captureScreenshot round-trip for every video
        frame, which was the main bottleneck in the first WebRTC prototype.
        """

        while not self._closed and (self.process is None or self.process.poll() is None):
            websocket = None
            try:
                websocket = await websockets.connect(
                    self.page_ws_url,
                    max_size=32 * 1024 * 1024,
                    ping_interval=None,
                )
                self._screencast_websocket = websocket
                next_id = 1

                async def send(method: str, params: dict[str, Any] | None = None) -> None:
                    nonlocal next_id
                    await websocket.send(
                        json.dumps(
                            {
                                "id": next_id,
                                "method": method,
                                "params": params or {},
                            }
                        )
                    )
                    next_id += 1

                await send("Page.enable")
                start_params: dict[str, Any] = {
                    "format": "jpeg",
                    "quality": self._screencast_quality,
                    "everyNthFrame": 1,
                }
                if self._screencast_max_width:
                    start_params["maxWidth"] = self._screencast_max_width
                if self._screencast_max_height:
                    start_params["maxHeight"] = self._screencast_max_height
                await send("Page.startScreencast", start_params)

                async for raw in websocket:
                    payload = json.loads(raw)
                    if payload.get("method") != "Page.screencastFrame":
                        continue
                    params = payload.get("params") or {}
                    encoded = str(params.get("data") or "")
                    session_id = params.get("sessionId")
                    if encoded:
                        async with self._screencast_frame_lock:
                            self._latest_screencast_frame = base64.b64decode(encoded)
                            self._latest_screencast_quality = self._screencast_quality
                            self._latest_screencast_metadata = params.get("metadata") or {}
                            self._screencast_frame_event.set()
                    if session_id is not None:
                        await send("Page.screencastFrameAck", {"sessionId": session_id})
            except asyncio.CancelledError:
                raise
            except Exception:
                # The stream is opportunistic; captureScreenshot remains the fallback.
                await asyncio.sleep(0.35)
            finally:
                if self._screencast_websocket is websocket:
                    self._screencast_websocket = None
                if websocket is not None:
                    with contextlib.suppress(Exception):
                        await websocket.close()

    async def screenshot(self, *, quality: int = 82) -> dict[str, Any]:
        image_bytes = await self.screenshot_jpeg_bytes(quality=quality)
        metadata = await self._send_cdp(
            "Runtime.evaluate",
            {
                "expression": "JSON.stringify({url: location.href, title: document.title, readyState: document.readyState, scrollX: scrollX, scrollY: scrollY})",
                "returnByValue": True,
            },
        )
        value = (((metadata or {}).get("result") or {}).get("value")) or "{}"
        try:
            page = json.loads(value)
        except json.JSONDecodeError:
            page = {}
        return {
            "session_id": self.session_id,
            "sandbox_id": self.sandbox_id,
            "organization_id": self.organization_id,
            "url": page.get("url") or self.url,
            "title": page.get("title") or "",
            "ready_state": page.get("readyState") or "",
            "scroll_x": page.get("scrollX") or 0,
            "scroll_y": page.get("scrollY") or 0,
            "width": self.width,
            "height": self.height,
            "mime_type": "image/jpeg",
            "data_url": f"data:image/jpeg;base64,{base64.b64encode(image_bytes).decode('ascii')}",
            "captured_at": time.time(),
        }

    async def observe(self, *, quality: int = 82) -> dict[str, Any]:
        screenshot = await self.screenshot(quality=quality)
        result = await self._send_cdp(
            "Runtime.evaluate",
            {
                "expression": REMOTE_BROWSER_OBSERVATION_SCRIPT,
                "returnByValue": True,
            },
        )
        observation = (((result or {}).get("result") or {}).get("value")) or {}
        if not isinstance(observation, dict):
            observation = {}
        viewport = observation.get("viewport") if isinstance(observation.get("viewport"), dict) else {}
        return {
            "type": "remote_browser_screenshot",
            "url": observation.get("url") or screenshot.get("url") or self.url,
            "path": observation.get("path") or httpx.URL(str(screenshot.get("url") or self.url)).path,
            "title": observation.get("title") or screenshot.get("title") or "",
            "visible_text": observation.get("visible_text") or "",
            "viewport": {
                "width": viewport.get("width") or screenshot.get("width"),
                "height": viewport.get("height") or screenshot.get("height"),
                "scroll_x": viewport.get("scroll_x", screenshot.get("scroll_x", 0)),
                "scroll_y": viewport.get("scroll_y", screenshot.get("scroll_y", 0)),
            },
            "interactive_elements": observation.get("interactive_elements") or [],
            "screenshot": {
                "data_url": screenshot.get("data_url"),
                "mime_type": screenshot.get("mime_type"),
                "width": screenshot.get("width"),
                "height": screenshot.get("height"),
                "capture_mode": "remote-browser",
                "coordinate_space": "browser-viewport",
                "captured_at": str(screenshot.get("captured_at")),
            },
            "ready_state": observation.get("ready_state") or screenshot.get("ready_state") or "",
        }

    async def page_state(self, *, x: int | None = None, y: int | None = None) -> dict[str, Any]:
        point = self._point(x or 0, y or 0)
        expression = f"""
(() => {{
  const x = {point["x"]};
  const y = {point["y"]};
  const describe = (el) => {{
    if (!el) return null;
    const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
    const text = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
    return {{
      tag: el.tagName ? el.tagName.toLowerCase() : null,
      role: el.getAttribute ? el.getAttribute('role') : null,
      ariaLabel: el.getAttribute ? el.getAttribute('aria-label') : null,
      name: el.getAttribute ? el.getAttribute('name') : null,
      id: el.id || null,
      text: text.slice(0, 160),
      bounds: rect ? {{
        x: Math.round(rect.left),
        y: Math.round(rect.top),
        width: Math.round(rect.width),
        height: Math.round(rect.height)
      }} : null
    }};
  }};
  const isVisible = (el) => {{
    if (!el || !el.getBoundingClientRect) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle ? window.getComputedStyle(el) : null;
    return rect.width > 0
      && rect.height > 0
      && (!style || (style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0'));
  }};
  const loadingElements = Array.from(document.querySelectorAll([
    '[aria-busy="true"]',
    '[data-loading="true"]',
    '[data-state*="loading" i]',
    '[data-status*="loading" i]',
    '[role="progressbar"]',
    '[aria-label*="loading" i]',
    '[aria-label*="spinner" i]',
    '[class*="loading" i]',
    '[class*="spinner" i]',
    '[class*="skeleton" i]'
  ].join(','))).filter(isVisible);
  return {{
    url: location.href,
    title: document.title,
    readyState: document.readyState,
    scrollX: window.scrollX,
    scrollY: window.scrollY,
    interactiveCount: document.querySelectorAll('button,a[href],input,textarea,select,[role],[onclick],[tabindex]:not([tabindex="-1"])').length,
    loadingCount: loadingElements.length,
    loadingSignals: loadingElements.slice(0, 5).map(describe),
    activeElement: describe(document.activeElement),
    elementAtPoint: describe(document.elementFromPoint(x, y)),
    bodyTextLength: (document.body && document.body.innerText || '').length
  }};
}})()
"""
        result = await self._send_cdp(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
            },
        )
        value = (((result or {}).get("result") or {}).get("value")) or {}
        return value if isinstance(value, dict) else {}

    def _point(self, x: int, y: int) -> dict[str, int]:
        return {"x": max(0, min(self.width - 1, int(x))), "y": max(0, min(self.height - 1, int(y)))}

    async def screenshot_jpeg_bytes(self, *, quality: int = 82) -> bytes:
        frame = await self.latest_stream_frame_jpeg_bytes(
            wait_timeout=0.15,
            min_quality=max(1, min(100, int(quality))),
        )
        if frame:
            return frame
        return await self.capture_jpeg_bytes(quality=quality)

    async def capture_jpeg_bytes(self, *, quality: int = 82) -> bytes:
        result = await self._send_cdp(
            "Page.captureScreenshot",
            {
                "format": "jpeg",
                "quality": max(1, min(100, int(quality))),
                "fromSurface": True,
            },
        )
        encoded = str((result or {}).get("data") or "")
        return base64.b64decode(encoded) if encoded else b""

    async def screenshot_png_bytes(self) -> bytes:
        result = await self._send_cdp(
            "Page.captureScreenshot",
            {
                "format": "png",
                "fromSurface": True,
            },
        )
        encoded = str((result or {}).get("data") or "")
        return base64.b64decode(encoded) if encoded else b""

    async def latest_stream_frame_jpeg_bytes(
        self,
        *,
        wait_timeout: float = 0.25,
        min_quality: int = 1,
    ) -> bytes | None:
        self.start_screencast()
        if self._latest_screencast_frame is None:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._screencast_frame_event.wait(), timeout=wait_timeout)
        async with self._screencast_frame_lock:
            if self._latest_screencast_quality < min_quality:
                return None
            return self._latest_screencast_frame

    async def click(self, x: int, y: int) -> dict[str, Any]:
        point = self._point(x, y)
        async with self._lock:
            async with _remote_browser_command_lock(self.session_id):
                await self._dispatch_click_locked(point)
        return {"ok": True, "type": "click", **point}

    async def _dispatch_click_locked(self, point: dict[str, int]) -> None:
        await self._send_cdp_locked("Input.dispatchMouseEvent", {"type": "mouseMoved", **point})
        await self._send_cdp_locked(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "button": "left", "clickCount": 1, **point},
        )
        await self._send_cdp_locked(
            "Input.dispatchMouseEvent",
            {"type": "mouseReleased", "button": "left", "clickCount": 1, **point},
        )

    async def hover(self, x: int, y: int) -> dict[str, Any]:
        point = self._point(x, y)
        await self._send_cdp("Input.dispatchMouseEvent", {"type": "mouseMoved", **point})
        return {"ok": True, "type": "hover", **point}

    async def smart_click(self, x: int, y: int) -> dict[str, Any]:
        """Click a live DOM target near a visual coordinate.

        Vision models are usually directionally right but can be a few pixels
        off. Before sending the mouse event, ask the page which clickable
        element is under that point and snap to the element center when safe.
        """

        point = self._point(x, y)
        expression = f"""
(() => {{
  const rawX = {point["x"]};
  const rawY = {point["y"]};
  const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
  const start = document.elementFromPoint(rawX, rawY);
  const clickableSelector = [
    'a[href]',
    'button',
    'input',
    'select',
    'textarea',
    'summary',
    '[role="button"]',
    '[role="link"]',
    '[role="menuitem"]',
    '[role="option"]',
    '[role="tab"]',
    '[role="row"]',
    '[onclick]',
    '[data-clickable="true"]',
    '[tabindex]:not([tabindex="-1"])'
  ].join(',');

  const visible = (el) => {{
    if (!el || !el.getBoundingClientRect) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
  }};

  const labelFor = (el) => {{
    if (!el) return null;
    const text = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
    return {{
      tag: el.tagName ? el.tagName.toLowerCase() : null,
      role: el.getAttribute ? el.getAttribute('role') : null,
      ariaLabel: el.getAttribute ? el.getAttribute('aria-label') : null,
      testId: el.getAttribute ? el.getAttribute('data-testid') : null,
      href: el.getAttribute ? el.getAttribute('href') : null,
      text: text.slice(0, 180)
    }};
	  }};

	  let target = start;
	  let current = start;
	  let interactive = false;
	  for (let depth = 0; current && depth < 8; depth += 1) {{
	    const style = window.getComputedStyle(current);
	    if (
	      visible(current) &&
      (
        (current.matches && current.matches(clickableSelector)) ||
        style.cursor === 'pointer'
	      )
	    ) {{
	      target = current;
	      interactive = true;
	      break;
	    }}
	    current = current.parentElement;
	  }}

  if (!target || target === document.documentElement || target === document.body || !visible(target)) {{
    return {{
	      ok: true,
	      snapped: false,
	      interactive: false,
	      input: {{ x: rawX, y: rawY }},
	      click: {{ x: rawX, y: rawY }},
	      target: labelFor(start)
	    }};
	  }}

  const rect = target.getBoundingClientRect();
  const cx = clamp(Math.round(rect.left + rect.width / 2), 0, Math.max(0, window.innerWidth - 1));
  const cy = clamp(Math.round(rect.top + rect.height / 2), 0, Math.max(0, window.innerHeight - 1));
  return {{
	    ok: true,
	    snapped: cx !== rawX || cy !== rawY || target !== start,
	    interactive,
	    input: {{ x: rawX, y: rawY }},
    click: {{ x: cx, y: cy }},
    target: labelFor(target),
    source: labelFor(start),
    rect: {{
      x: Math.round(rect.left),
      y: Math.round(rect.top),
      width: Math.round(rect.width),
      height: Math.round(rect.height)
    }}
  }};
}})()
"""
        async with self._lock:
            async with _remote_browser_command_lock(self.session_id):
                resolved = await self._send_cdp_locked(
                    "Runtime.evaluate",
                    {
                        "expression": expression,
                        "returnByValue": True,
                    },
                )
                value = (((resolved or {}).get("result") or {}).get("value")) or {}
                click_point = value.get("click") if isinstance(value, dict) else None
                click_x = int((click_point or {}).get("x", point["x"]))
                click_y = int((click_point or {}).get("y", point["y"]))
                click = self._point(click_x, click_y)
                await self._dispatch_click_locked(click)
        return {
            "ok": True,
            "type": "smart_click",
            "x": click["x"],
            "y": click["y"],
            "input_x": point["x"],
            "input_y": point["y"],
            "snap": value,
        }

    async def scroll(
        self,
        x: int,
        y: int,
        delta_y: int,
        target_description: str | None = None,
    ) -> dict[str, Any]:
        point = self._point(x, y)
        safe_delta_y = int(delta_y)
        target = json.dumps((target_description or "").strip()[:240])
        expression = f"""
(() => {{
  const x = {point["x"]};
  const y = {point["y"]};
  const deltaY = {safe_delta_y};
  const targetDescription = {target};
  const tokens = targetDescription
    .toLowerCase()
    .split(/\\s+/)
    .map((token) => token.replace(/[^a-z0-9]/g, ""))
    .filter((token) => token.length >= 3)
    .slice(0, 8);
  const clip = (value, maxLength) => String(value || "").replace(/\\s+/g, " ").trim().slice(0, maxLength);
  const cssEscape = (value) => {{
    if (window.CSS && CSS.escape) return CSS.escape(String(value));
    return String(value).replace(/[^a-zA-Z0-9_-]/g, "\\\\$&");
  }};
  const cssPath = (element) => {{
    if (!element || element === document.body) return "body";
    if (element === document.scrollingElement || element === document.documentElement) return "document";
    const parts = [];
    let current = element;
    while (current && current.nodeType === Node.ELEMENT_NODE && current !== document.body) {{
      let part = current.tagName.toLowerCase();
      if (current.id) {{
        part += "#" + cssEscape(current.id);
        parts.unshift(part);
        break;
      }}
      const testId = current.getAttribute("data-testid");
      if (testId) {{
        part += "[data-testid=" + cssEscape(testId) + "]";
        parts.unshift(part);
        break;
      }}
      const parent = current.parentElement;
      if (parent) {{
        const siblings = Array.from(parent.children).filter((child) => child.tagName === current.tagName);
        if (siblings.length > 1) part += ":nth-of-type(" + (siblings.indexOf(current) + 1) + ")";
      }}
      parts.unshift(part);
      current = parent;
    }}
    return parts.join(" > ");
  }};
  const isDocument = (element) => element === document.scrollingElement || element === document.documentElement || element === document.body;
  const scrollTopFor = (element) => isDocument(element) ? window.scrollY : element.scrollTop;
  const clientHeightFor = (element) => isDocument(element) ? window.innerHeight : element.clientHeight;
  const scrollHeightFor = (element) => isDocument(element)
    ? Math.max(document.documentElement.scrollHeight || 0, document.body.scrollHeight || 0)
    : element.scrollHeight;
  const scrollable = (element) => {{
    if (!element) return false;
    const style = window.getComputedStyle(element);
    return scrollHeightFor(element) > clientHeightFor(element) + 24
      && !["hidden", "clip"].includes(style.overflowY);
  }};
  const visible = (element) => {{
    if (isDocument(element)) return true;
    const rect = element.getBoundingClientRect();
    return rect.width > 20 && rect.height > 20 && rect.bottom > 0 && rect.right > 0 && rect.top < window.innerHeight && rect.left < window.innerWidth;
  }};
  const tokenScore = (element) => {{
    if (!tokens.length || !element) return 0;
    const text = String(element.innerText || element.textContent || "").toLowerCase();
    return tokens.reduce((score, token) => score + (text.includes(token) ? 1 : 0), 0);
  }};
  const containers = [];
  let current = document.elementFromPoint(x, y);
  while (current) {{
    if (scrollable(current) && visible(current)) containers.push({{ element: current, reason: "point_ancestor" }});
    current = current.parentElement;
  }}
  containers.push({{ element: document.scrollingElement || document.documentElement, reason: "document" }});
  for (const candidate of Array.from(document.querySelectorAll("main, section, article, aside, [role='main'], [role='dialog'], [role='tabpanel'], [class*='scroll'], [class*='overflow'], div"))) {{
    if (scrollable(candidate) && visible(candidate)) containers.push({{ element: candidate, reason: "visible_scrollable" }});
  }}
  const unique = [];
  const seen = new Set();
  for (const item of containers) {{
    if (!item.element || seen.has(item.element)) continue;
    seen.add(item.element);
    unique.push(item);
  }}
  unique.sort((a, b) => {{
    const targetDelta = tokenScore(b.element) - tokenScore(a.element);
    if (targetDelta) return targetDelta;
    const aDoc = isDocument(a.element) ? 1 : 0;
    const bDoc = isDocument(b.element) ? 1 : 0;
    if (a.reason === "point_ancestor" && b.reason !== "point_ancestor") return -1;
    if (b.reason === "point_ancestor" && a.reason !== "point_ancestor") return 1;
    return bDoc - aDoc;
  }});
  const chosen = (unique[0] && unique[0].element) || document.scrollingElement || document.documentElement;
  const before = {{
    scroll_top: Math.round(scrollTopFor(chosen)),
    scroll_height: Math.round(scrollHeightFor(chosen)),
    client_height: Math.round(clientHeightFor(chosen)),
  }};
  if (isDocument(chosen)) {{
    window.scrollBy({{ top: deltaY, left: 0, behavior: "instant" }});
  }} else {{
    chosen.scrollBy({{ top: deltaY, left: 0, behavior: "instant" }});
  }}
  const after = {{
    scroll_top: Math.round(scrollTopFor(chosen)),
    scroll_height: Math.round(scrollHeightFor(chosen)),
    client_height: Math.round(clientHeightFor(chosen)),
  }};
  const pageText = String(document.body && document.body.innerText || "").toLowerCase();
  const targetPresentInPage = Boolean(tokens.length && tokens.every((token) => pageText.includes(token)));
  return {{
    ok: true,
    type: "smart_scroll",
    x,
    y,
    delta_y: deltaY,
    target_description: targetDescription || null,
    target_text_present_in_page: targetPresentInPage,
    container: {{
      selector: cssPath(chosen),
      reason: (unique[0] && unique[0].reason) || "fallback",
      text_preview: clip(chosen.innerText || chosen.textContent || "", 240),
    }},
    before,
    after,
    moved_px: after.scroll_top - before.scroll_top,
    at_top: after.scroll_top <= 2,
    at_bottom: after.scroll_top + after.client_height >= after.scroll_height - 2,
  }};
}})()
"""
        try:
            resolved = await self._send_cdp(
                "Runtime.evaluate",
                {
                    "expression": expression,
                    "returnByValue": True,
                },
            )
            value = (((resolved or {}).get("result") or {}).get("value")) or {}
            if isinstance(value, dict) and value.get("ok"):
                return value
        except Exception:
            pass

        await self._send_cdp(
            "Input.dispatchMouseEvent",
            {
                "type": "mouseWheel",
                "deltaX": 0,
                "deltaY": safe_delta_y,
                **point,
            },
        )
        return {"ok": True, "type": "scroll", **point, "delta_y": safe_delta_y, "target_description": target_description}

    async def key(self, key: str, text: str | None = None) -> dict[str, Any]:
        if text:
            await self._send_cdp("Input.insertText", {"text": text})
            return {"ok": True, "type": "key", "key": key, "text": text}

        key_map = {
            "Enter": {"windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13, "code": "Enter"},
            "Backspace": {"windowsVirtualKeyCode": 8, "nativeVirtualKeyCode": 8, "code": "Backspace"},
            "Tab": {"windowsVirtualKeyCode": 9, "nativeVirtualKeyCode": 9, "code": "Tab"},
            "Escape": {"windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27, "code": "Escape"},
            "ArrowUp": {"windowsVirtualKeyCode": 38, "nativeVirtualKeyCode": 38, "code": "ArrowUp"},
            "ArrowDown": {"windowsVirtualKeyCode": 40, "nativeVirtualKeyCode": 40, "code": "ArrowDown"},
            "ArrowLeft": {"windowsVirtualKeyCode": 37, "nativeVirtualKeyCode": 37, "code": "ArrowLeft"},
            "ArrowRight": {"windowsVirtualKeyCode": 39, "nativeVirtualKeyCode": 39, "code": "ArrowRight"},
            "Delete": {"windowsVirtualKeyCode": 46, "nativeVirtualKeyCode": 46, "code": "Delete"},
            "Home": {"windowsVirtualKeyCode": 36, "nativeVirtualKeyCode": 36, "code": "Home"},
            "End": {"windowsVirtualKeyCode": 35, "nativeVirtualKeyCode": 35, "code": "End"},
            "PageUp": {"windowsVirtualKeyCode": 33, "nativeVirtualKeyCode": 33, "code": "PageUp"},
            "PageDown": {"windowsVirtualKeyCode": 34, "nativeVirtualKeyCode": 34, "code": "PageDown"},
            " ": {"windowsVirtualKeyCode": 32, "nativeVirtualKeyCode": 32, "code": "Space"},
        }
        params = key_map.get(key)
        if not params:
            return {"ok": False, "type": "key", "key": key, "error": "unsupported_key"}
        for event_type in ("keyDown", "keyUp"):
            await self._send_cdp(
                "Input.dispatchKeyEvent",
                {
                    "type": event_type,
                    "key": key,
                    **params,
                },
            )
        return {"ok": True, "type": "key", "key": key}


class RemoteBrowserVideoTrack:
    """Factory-backed WebRTC video track for a controlled browser session."""

    @staticmethod
    def create(session: RemoteBrowserSession, *, fps: int, quality: int, source: str = "auto") -> Any:
        try:
            from aiortc import VideoStreamTrack
            from av import VideoFrame
        except ImportError as exc:
            raise RemoteBrowserError("WebRTC streaming requires the aiortc package.") from exc

        source = source if source in {"auto", "screencast_jpeg", "capture_jpeg", "png"} else "auto"
        if source in {"auto", "screencast_jpeg"}:
            session.configure_screencast(quality=quality, max_width=session.width, max_height=session.height)

        class ScreenshotVideoTrack(VideoStreamTrack):
            kind = "video"

            def __init__(self) -> None:
                super().__init__()
                self._session = session
                self._fps = max(1, min(30, int(fps)))
                self._quality = max(1, min(100, int(quality)))
                self._source = source
                self._frame_index = 0
                self._next_frame_at = time.monotonic()

            async def recv(self) -> Any:
                now = time.monotonic()
                if self._next_frame_at > now:
                    await asyncio.sleep(self._next_frame_at - now)
                self._next_frame_at = max(self._next_frame_at + (1 / self._fps), time.monotonic())

                if self._source == "png" or (self._source == "auto" and self._quality >= 100):
                    image_bytes = await self._session.screenshot_png_bytes()
                elif self._source == "capture_jpeg":
                    image_bytes = await self._session.capture_jpeg_bytes(quality=self._quality)
                else:
                    image_bytes = await self._session.screenshot_jpeg_bytes(quality=self._quality)
                image = Image.open(BytesIO(image_bytes)).convert("RGB")
                frame = VideoFrame.from_ndarray(np.asarray(image), format="rgb24")
                self._frame_index += 1
                frame.pts = int(self._frame_index * 90_000 / self._fps)
                frame.time_base = Fraction(1, 90_000)
                return frame

        return ScreenshotVideoTrack()


def _remote_browser_session_ttl_seconds() -> int:
    raw_value = os.getenv("DAYTONA_REMOTE_BROWSER_SESSION_TTL_SECONDS", "14400")
    try:
        ttl = int(raw_value)
    except (TypeError, ValueError):
        ttl = 14400
    return max(300, min(24 * 60 * 60, ttl))


def _remote_browser_session_key(session_id: str) -> str:
    return f"daytona:remote_browser:session:{session_id}"


def _remote_browser_sandbox_key(sandbox_id: str, organization_id: str) -> str:
    return f"daytona:remote_browser:sandbox:{sandbox_id}:{organization_id}"


def _remote_browser_lock_key(session_id: str) -> str:
    return f"daytona:remote_browser:session:{session_id}:lock"


@contextlib.asynccontextmanager
async def _remote_browser_command_lock(session_id: str):
    redis = get_redis()
    if not redis.is_connected:
        yield
        return

    token = uuid.uuid4().hex
    key = _remote_browser_lock_key(session_id)
    deadline = time.monotonic() + 12
    acquired = False
    while time.monotonic() < deadline:
        acquired = await redis.set_if_not_exists(key, token, ex=15)
        if acquired:
            break
        await asyncio.sleep(0.05)
    if not acquired:
        raise RemoteBrowserError("Timed out waiting for remote browser command lock.")
    try:
        yield
    finally:
        await redis.delete_if_value(key, token)


def _cdp_websocket_url_from_preview(cdp_http_url: str, raw_websocket_url: str) -> str:
    raw = urlsplit(raw_websocket_url)
    if raw.scheme in {"ws", "wss"}:
        preview = urlsplit(cdp_http_url)
        if raw.hostname in {"127.0.0.1", "localhost", "0.0.0.0"} and preview.netloc:
            scheme = "wss" if preview.scheme == "https" else "ws"
            return urlunsplit((scheme, preview.netloc, raw.path, raw.query, ""))
        return raw_websocket_url

    preview = urlsplit(cdp_http_url)
    scheme = "wss" if preview.scheme == "https" else "ws"
    path = raw.path or raw_websocket_url
    query = raw.query
    return urlunsplit((scheme, preview.netloc, path, query, ""))


class RemoteBrowserStore:
    def __init__(self) -> None:
        self._sessions: dict[str, RemoteBrowserSession] = {}
        self._by_sandbox: dict[tuple[str, str], str] = {}
        self._lock = asyncio.Lock()

    @staticmethod
    def new_session_id() -> str:
        return f"rb_{uuid.uuid4().hex[:12]}"

    async def start(
        self,
        *,
        sandbox_id: str,
        organization_id: str,
        url: str,
        width: int,
        height: int,
        device_scale_factor: float = 1.0,
    ) -> RemoteBrowserSession:
        session_id = self.new_session_id()
        key = (sandbox_id, organization_id)
        safe_device_scale_factor = max(1.0, min(3.0, float(device_scale_factor or 1.0)))
        async with self._lock:
            await self._close_existing_for_sandbox_locked(sandbox_id=sandbox_id, organization_id=organization_id)

            port = _free_port()
            user_data_dir = tempfile.mkdtemp(prefix=f"hobbes-remote-browser-{session_id}-")
            process = subprocess.Popen(
                [
                    _chromium_path(),
                    "--headless=new",
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--hide-scrollbars=false",
                    "--remote-debugging-address=127.0.0.1",
                    f"--remote-debugging-port={port}",
                    f"--user-data-dir={user_data_dir}",
                    "about:blank",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                page_ws_url = await self._create_page(port=port, url=url)
                session = RemoteBrowserSession(
                    session_id=session_id,
                    sandbox_id=sandbox_id,
                    organization_id=organization_id,
                    url=url,
                    width=width,
                    height=height,
                    device_scale_factor=safe_device_scale_factor,
                    port=port,
                    user_data_dir=user_data_dir,
                    process=process,
                    page_ws_url=page_ws_url,
                    cdp_http_url=f"http://127.0.0.1:{port}",
                    runtime="backend",
                )
                await session.configure_page()
            except Exception:
                if process.poll() is None:
                    process.kill()
                    with contextlib.suppress(Exception):
                        process.wait(timeout=2)
                shutil.rmtree(user_data_dir, ignore_errors=True)
                raise

            self._sessions[session_id] = session
            self._by_sandbox[key] = session_id
            await self._persist_session(session)
            return session

    async def start_remote_cdp(
        self,
        *,
        session_id: str,
        sandbox_id: str,
        organization_id: str,
        url: str,
        cdp_http_url: str,
        width: int,
        height: int,
        device_scale_factor: float = 1.0,
        port: int = 0,
    ) -> RemoteBrowserSession:
        key = (sandbox_id, organization_id)
        safe_device_scale_factor = max(1.0, min(3.0, float(device_scale_factor or 1.0)))
        async with self._lock:
            await self._close_existing_for_sandbox_locked(sandbox_id=sandbox_id, organization_id=organization_id)
            page_ws_url = await self._create_page_from_cdp(cdp_http_url=cdp_http_url, url=url)
            session = RemoteBrowserSession(
                session_id=session_id,
                sandbox_id=sandbox_id,
                organization_id=organization_id,
                url=url,
                width=width,
                height=height,
                device_scale_factor=safe_device_scale_factor,
                port=port,
                user_data_dir="",
                process=None,
                page_ws_url=page_ws_url,
                cdp_http_url=cdp_http_url,
                runtime="daytona",
            )
            await session.configure_page()
            self._sessions[session_id] = session
            self._by_sandbox[key] = session_id
            await self._persist_session(session)
            return session

    async def _create_page(self, *, port: int, url: str) -> str:
        return await self._create_page_from_cdp(cdp_http_url=f"http://127.0.0.1:{port}", url=url)

    async def _create_page_from_cdp(self, *, cdp_http_url: str, url: str) -> str:
        deadline = time.time() + 15
        encoded_url = quote(url, safe="")
        base_url = cdp_http_url.rstrip("/")
        async with httpx.AsyncClient(timeout=5) as client:
            while time.time() < deadline:
                try:
                    endpoint = f"{base_url}/json/new?{encoded_url}"
                    response = await client.put(endpoint)
                    if response.status_code in {404, 405}:
                        response = await client.get(endpoint)
                    response.raise_for_status()
                    data = response.json()
                    page_ws_url = data.get("webSocketDebuggerUrl")
                    if page_ws_url:
                        return _cdp_websocket_url_from_preview(cdp_http_url, str(page_ws_url))
                except Exception:
                    await asyncio.sleep(0.25)
            raise RemoteBrowserError("Timed out starting Chromium DevTools page.")

    async def get(
        self,
        *,
        session_id: str,
        sandbox_id: str,
        organization_id: str,
    ) -> RemoteBrowserSession:
        session = self._sessions.get(session_id)
        if (
            session is None
            or session.sandbox_id != sandbox_id
            or session.organization_id != organization_id
            or (session.process is not None and session.process.poll() is not None)
        ):
            session = await self._load_session(
                session_id=session_id,
                sandbox_id=sandbox_id,
                organization_id=organization_id,
            )
        session.last_used_at = time.time()
        await self._touch_session(session)
        return session

    async def close(
        self,
        *,
        session_id: str,
        sandbox_id: str,
        organization_id: str,
    ) -> None:
        session = await self.get(
            session_id=session_id,
            sandbox_id=sandbox_id,
            organization_id=organization_id,
        )
        async with self._lock:
            self._sessions.pop(session_id, None)
            self._by_sandbox.pop((sandbox_id, organization_id), None)
            await self._delete_session_keys(
                session_id=session_id,
                sandbox_id=sandbox_id,
                organization_id=organization_id,
            )
        await session.close()

    async def _close_existing_for_sandbox_locked(self, *, sandbox_id: str, organization_id: str) -> None:
        existing_id = self._by_sandbox.get((sandbox_id, organization_id))
        if not existing_id:
            redis = get_redis()
            if redis.is_connected:
                existing_id = await redis.get(_remote_browser_sandbox_key(sandbox_id, organization_id))
        if not existing_id:
            return
        existing = self._sessions.pop(existing_id, None)
        if existing is None:
            with contextlib.suppress(Exception):
                existing = await self._load_session(
                    session_id=existing_id,
                    sandbox_id=sandbox_id,
                    organization_id=organization_id,
                )
                self._sessions.pop(existing_id, None)
        self._by_sandbox.pop((sandbox_id, organization_id), None)
        await self._delete_session_keys(
            session_id=existing_id,
            sandbox_id=sandbox_id,
            organization_id=organization_id,
        )
        if existing is not None:
            await existing.close()

    async def _persist_session(self, session: RemoteBrowserSession) -> None:
        redis = get_redis()
        if not redis.is_connected:
            return
        ttl = _remote_browser_session_ttl_seconds()
        session.last_persisted_at = time.time()
        payload = {
            "session_id": session.session_id,
            "sandbox_id": session.sandbox_id,
            "organization_id": session.organization_id,
            "url": session.url,
            "width": session.width,
            "height": session.height,
            "device_scale_factor": session.device_scale_factor,
            "port": session.port,
            "page_ws_url": session.page_ws_url,
            "cdp_http_url": session.cdp_http_url,
            "input_controller_url": session.input_controller_url,
            "input_controller_token": session.input_controller_token,
            "runtime": session.runtime,
            "created_at": session.created_at,
            "last_used_at": session.last_used_at,
        }
        await redis.set(_remote_browser_session_key(session.session_id), json.dumps(payload), ex=ttl)
        await redis.set(
            _remote_browser_sandbox_key(session.sandbox_id, session.organization_id),
            session.session_id,
            ex=ttl,
        )

    async def _touch_session(self, session: RemoteBrowserSession) -> None:
        redis = get_redis()
        if not redis.is_connected:
            return
        now = time.time()
        if now - session.last_persisted_at < 5:
            return
        session.last_persisted_at = now
        ttl = _remote_browser_session_ttl_seconds()
        key = _remote_browser_session_key(session.session_id)
        raw_value = await redis.get(key)
        if raw_value:
            with contextlib.suppress(Exception):
                payload = json.loads(raw_value)
                if isinstance(payload, dict):
                    payload["last_used_at"] = session.last_used_at
                    await redis.set(key, json.dumps(payload), ex=ttl)
        await redis.set(
            _remote_browser_sandbox_key(session.sandbox_id, session.organization_id),
            session.session_id,
            ex=ttl,
        )

    async def _load_session(
        self,
        *,
        session_id: str,
        sandbox_id: str,
        organization_id: str,
    ) -> RemoteBrowserSession:
        redis = get_redis()
        if not redis.is_connected:
            raise RemoteBrowserError("Remote browser session not found.")
        raw_value = await redis.get(_remote_browser_session_key(session_id))
        if not raw_value:
            raise RemoteBrowserError("Remote browser session not found.")
        try:
            payload = json.loads(raw_value)
        except json.JSONDecodeError as exc:
            raise RemoteBrowserError("Remote browser session metadata is invalid.") from exc
        if (
            not isinstance(payload, dict)
            or payload.get("sandbox_id") != sandbox_id
            or payload.get("organization_id") != organization_id
        ):
            raise RemoteBrowserError("Remote browser session not found.")
        page_ws_url = str(payload.get("page_ws_url") or "")
        if not page_ws_url:
            raise RemoteBrowserError("Remote browser session metadata is missing its CDP endpoint.")
        session = RemoteBrowserSession(
            session_id=session_id,
            sandbox_id=sandbox_id,
            organization_id=organization_id,
            url=str(payload.get("url") or ""),
            width=int(payload.get("width") or 1280),
            height=int(payload.get("height") or 900),
            device_scale_factor=float(payload.get("device_scale_factor") or 1.0),
            port=int(payload.get("port") or 0),
            user_data_dir="",
            process=None,
            page_ws_url=page_ws_url,
            cdp_http_url=str(payload.get("cdp_http_url") or "") or None,
            input_controller_url=str(payload.get("input_controller_url") or "") or None,
            input_controller_token=str(payload.get("input_controller_token") or "") or None,
            runtime=str(payload.get("runtime") or "remote_cdp"),
            created_at=float(payload.get("created_at") or time.time()),
            last_used_at=float(payload.get("last_used_at") or time.time()),
            last_persisted_at=0.0,
        )
        self._sessions[session_id] = session
        self._by_sandbox[(sandbox_id, organization_id)] = session_id
        return session

    async def set_input_controller(
        self,
        *,
        session_id: str,
        sandbox_id: str,
        organization_id: str,
        input_controller_url: str,
        input_controller_token: str,
    ) -> None:
        session = await self.get(
            session_id=session_id,
            sandbox_id=sandbox_id,
            organization_id=organization_id,
        )
        session.input_controller_url = input_controller_url
        session.input_controller_token = input_controller_token
        await self._persist_session(session)

    async def _delete_session_keys(self, *, session_id: str, sandbox_id: str, organization_id: str) -> None:
        redis = get_redis()
        if not redis.is_connected:
            return
        await redis.delete(_remote_browser_session_key(session_id))
        await redis.delete(_remote_browser_sandbox_key(sandbox_id, organization_id))


remote_browser_store = RemoteBrowserStore()
