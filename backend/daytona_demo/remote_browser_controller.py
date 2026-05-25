"""Daytona-hosted remote browser controller helpers."""

from __future__ import annotations

import base64
import contextlib
import os
import shlex
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from .remote_browser import RemoteBrowserError


def remote_browser_runtime() -> str:
    runtime = os.getenv("DAYTONA_REMOTE_BROWSER_RUNTIME", "daytona").strip().lower()
    return runtime if runtime in {"daytona", "backend"} else "daytona"


def remote_browser_cdp_port() -> int:
    raw_value = os.getenv("DAYTONA_REMOTE_BROWSER_CDP_PORT", "9222")
    try:
        port = int(raw_value)
    except (TypeError, ValueError):
        port = 9222
    return max(1024, min(65535, port))


def sandbox_input_controller_enabled() -> bool:
    raw_value = os.getenv("DAYTONA_SANDBOX_INPUT_CONTROLLER_ENABLED", "true").strip().lower()
    return raw_value not in {"0", "false", "no", "off"}


def sandbox_input_controller_port() -> int:
    raw_value = os.getenv("DAYTONA_SANDBOX_INPUT_CONTROLLER_PORT", "9322")
    try:
        port = int(raw_value)
    except (TypeError, ValueError):
        port = 9322
    return max(1024, min(65535, port))


def append_preview_path(base_url: str, path_segment: str) -> str:
    parsed = urlsplit(base_url)
    base_path = parsed.path.rstrip("/")
    next_segment = path_segment.lstrip("/")
    return urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            f"{base_path}/{next_segment}",
            parsed.query,
            parsed.fragment,
        )
    )


async def send_sandbox_input_controller(
    session: Any,
    request: Any,
) -> dict[str, Any]:
    input_controller_url = getattr(session, "input_controller_url", None)
    input_controller_token = getattr(session, "input_controller_token", None)
    if not input_controller_url or not input_controller_token:
        raise RemoteBrowserError("Sandbox input controller is not configured.")

    timeout_seconds = 1.0 if request.type == "hover" else 1.75
    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
        response = await client.post(
            append_preview_path(str(input_controller_url), "input"),
            headers={
                "Content-Type": "application/json",
                "X-Daytona-Skip-Preview-Warning": "true",
                "X-Hobbes-Controller-Token": str(input_controller_token),
            },
            json={
                "type": request.type,
                "x": request.x,
                "y": request.y,
                "delta_y": request.delta_y,
                "key": request.key,
                "text": request.text,
            },
        )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise RemoteBrowserError("Sandbox input controller returned an invalid response.")
    return data


def sandbox_input_controller_script() -> str:
    return r'''
import asyncio
import json
import os
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import websockets

TOKEN = os.environ["HOBBES_INPUT_CONTROLLER_TOKEN"]
CDP_PORT = int(os.environ.get("HOBBES_CDP_PORT", "9222"))

CLICK_RESOLUTION_SCRIPT = r"""
(() => {
  const rawX = __X__;
  const rawY = __Y__;
  const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
  const start = document.elementFromPoint(rawX, rawY);
  const clickableSelector = [
    'a[href]', 'button', 'input', 'select', 'textarea', 'summary',
    '[role="button"]', '[role="link"]', '[role="menuitem"]', '[role="option"]',
    '[role="tab"]', '[role="row"]', '[onclick]', '[data-clickable="true"]',
    '[tabindex]:not([tabindex="-1"])'
  ].join(',');
  const visible = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
  };
  const labelFor = (el) => {
    if (!el) return null;
    const text = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
    return {
      tag: el.tagName ? el.tagName.toLowerCase() : null,
      role: el.getAttribute ? el.getAttribute('role') : null,
      ariaLabel: el.getAttribute ? el.getAttribute('aria-label') : null,
      testId: el.getAttribute ? el.getAttribute('data-testid') : null,
      href: el.getAttribute ? el.getAttribute('href') : null,
      text: text.slice(0, 180)
    };
  };
  let target = start;
  let current = start;
  let interactive = false;
  for (let depth = 0; current && depth < 8; depth += 1) {
    const style = window.getComputedStyle(current);
    if (visible(current) && ((current.matches && current.matches(clickableSelector)) || style.cursor === 'pointer')) {
      target = current;
      interactive = true;
      break;
    }
    current = current.parentElement;
  }
  if (!target || target === document.documentElement || target === document.body || !visible(target)) {
    return { ok: true, snapped: false, interactive: false, input: { x: rawX, y: rawY }, click: { x: rawX, y: rawY }, target: labelFor(start) };
  }
  const rect = target.getBoundingClientRect();
  const cx = clamp(Math.round(rect.left + rect.width / 2), 0, Math.max(0, window.innerWidth - 1));
  const cy = clamp(Math.round(rect.top + rect.height / 2), 0, Math.max(0, window.innerHeight - 1));
  return {
    ok: true,
    snapped: cx !== rawX || cy !== rawY || target !== start,
    interactive,
    input: { x: rawX, y: rawY },
    click: { x: cx, y: cy },
    target: labelFor(target),
    source: labelFor(start),
    rect: { x: Math.round(rect.left), y: Math.round(rect.top), width: Math.round(rect.width), height: Math.round(rect.height) }
  };
})()
"""

class CdpClient:
    def __init__(self):
        self.websocket = None
        self.next_id = 0
        self.lock = asyncio.Lock()

    async def _page_ws_url(self):
        def load_pages():
            with urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json", timeout=2) as response:
                return json.loads(response.read().decode("utf-8"))
        pages = await asyncio.to_thread(load_pages)
        for page in pages:
            if page.get("type") == "page" and page.get("webSocketDebuggerUrl"):
                return page["webSocketDebuggerUrl"]
        raise RuntimeError("No Chromium page websocket is available")

    async def _ensure_websocket(self):
        if self.websocket is None:
            self.websocket = await websockets.connect(await self._page_ws_url(), max_size=32 * 1024 * 1024, ping_interval=None)
        return self.websocket

    async def warm(self):
        await self._ensure_websocket()
        return True

    def timed_result(self, started_at, payload):
        payload["elapsed_ms"] = round((time.perf_counter() - started_at) * 1000, 1)
        return payload

    async def send(self, method, params=None):
        self.next_id += 1
        message_id = self.next_id
        websocket = await self._ensure_websocket()
        await websocket.send(json.dumps({"id": message_id, "method": method, "params": params or {}}))
        while True:
            payload = json.loads(await asyncio.wait_for(websocket.recv(), timeout=10))
            if payload.get("id") != message_id:
                continue
            if "error" in payload:
                raise RuntimeError(json.dumps(payload["error"]))
            return payload.get("result") or {}

    async def dispatch_click(self, point):
        await self.send("Input.dispatchMouseEvent", {"type": "mouseMoved", **point})
        await self.send("Input.dispatchMouseEvent", {"type": "mousePressed", "button": "left", "clickCount": 1, **point})
        await self.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "button": "left", "clickCount": 1, **point})

    async def input(self, payload):
        started_at = time.perf_counter()
        async with self.lock:
            input_type = payload.get("type")
            x = max(0, min(100000, int(payload.get("x") or 0)))
            y = max(0, min(100000, int(payload.get("y") or 0)))
            if input_type == "hover":
                await self.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
                return self.timed_result(started_at, {"ok": True, "type": "hover", "x": x, "y": y, "source": "sandbox_input_controller"})
            if input_type == "click":
                script = CLICK_RESOLUTION_SCRIPT.replace("__X__", str(x)).replace("__Y__", str(y))
                resolved = await self.send("Runtime.evaluate", {"expression": script, "returnByValue": True})
                snap = ((resolved.get("result") or {}).get("value")) or {}
                click = snap.get("click") if isinstance(snap, dict) else None
                point = {"x": int((click or {}).get("x", x)), "y": int((click or {}).get("y", y))}
                await self.dispatch_click(point)
                return self.timed_result(started_at, {"ok": True, "type": "smart_click", **point, "input_x": x, "input_y": y, "snap": snap, "source": "sandbox_input_controller"})
            if input_type == "scroll":
                delta_y = max(-5000, min(5000, int(payload.get("delta_y") or 0)))
                await self.send("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": x, "y": y, "deltaX": 0, "deltaY": delta_y})
                return self.timed_result(started_at, {"ok": True, "type": "scroll", "x": x, "y": y, "delta_y": delta_y, "source": "sandbox_input_controller"})
            if input_type == "key":
                text = payload.get("text")
                key = str(payload.get("key") or "")
                if text:
                    await self.send("Input.insertText", {"text": str(text)})
                    return self.timed_result(started_at, {"ok": True, "type": "key", "key": "Paste", "source": "sandbox_input_controller"})
                if key:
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
                        return self.timed_result(started_at, {"ok": False, "type": "key", "key": key, "error": "unsupported_key", "source": "sandbox_input_controller"})
                    await self.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": key, **params})
                    await self.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": key, **params})
                    return self.timed_result(started_at, {"ok": True, "type": "key", "key": key, "source": "sandbox_input_controller"})
                return self.timed_result(started_at, {"ok": False, "type": "key", "error": "Missing key or text", "source": "sandbox_input_controller"})
            return self.timed_result(started_at, {"ok": False, "error": f"Unsupported input type: {input_type}", "source": "sandbox_input_controller"})

loop = asyncio.new_event_loop()
client = CdpClient()

def run_loop():
    asyncio.set_event_loop(loop)
    loop.run_forever()

threading.Thread(target=run_loop, daemon=True).start()

def run_async(coro):
    return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=12)

class Handler(BaseHTTPRequestHandler):
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "authorization,content-type,x-hobbes-controller-token")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")

    def _json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def _authorized(self):
        auth = self.headers.get("Authorization", "")
        token = self.headers.get("X-Hobbes-Controller-Token", "")
        return auth == f"Bearer {TOKEN}" or token == TOKEN

    def do_GET(self):
        if self.path.split("?", 1)[0] != "/health":
            self._json(404, {"ok": False, "error": "Not found"})
            return
        if not self._authorized():
            self._json(401, {"ok": False, "error": "Unauthorized"})
            return
        try:
            run_async(client.warm())
        except Exception as exc:
            self._json(503, {"ok": False, "error": str(exc), "source": "sandbox_input_controller"})
            return
        self._json(200, {"ok": True})

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/input":
            self._json(404, {"ok": False, "error": "Not found"})
            return
        if not self._authorized():
            self._json(401, {"ok": False, "error": "Unauthorized"})
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            self._json(200, run_async(client.input(payload)))
        except Exception as exc:
            self._json(500, {"ok": False, "error": str(exc), "source": "sandbox_input_controller"})

    def log_message(self, format, *args):
        return

if __name__ == "__main__":
    port = int(os.environ.get("HOBBES_INPUT_CONTROLLER_PORT", "9322"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
'''


async def stop_daytona_remote_browser_controller(
    daytona_service: Any,
    *,
    sandbox_id: str,
    session_id: str,
    port: int,
    input_controller_port: int | None = None,
) -> None:
    """Best-effort cleanup of a sandbox Chromium controller."""
    user_data_dir = f"/tmp/hobbes-remote-browser-{session_id}"
    log_path = f"/tmp/hobbes-remote-browser-{session_id}.log"
    input_controller_path = f"/tmp/hobbes-input-controller-{session_id}.py"
    input_controller_log_path = f"/tmp/hobbes-input-controller-{session_id}.log"
    input_controller_pid_path = f"/tmp/hobbes-input-controller-{input_controller_port or 'default'}.pid"
    cleanup_script = f"""
pkill -f {shlex.quote(f"--remote-debugging-port={port}")} >/dev/null 2>&1 || true
if [ -f {shlex.quote(input_controller_pid_path)} ]; then
  kill "$(cat {shlex.quote(input_controller_pid_path)})" >/dev/null 2>&1 || true
fi
rm -rf {shlex.quote(user_data_dir)} >/dev/null 2>&1 || true
rm -f {shlex.quote(log_path)} >/dev/null 2>&1 || true
rm -f {shlex.quote(input_controller_path)} {shlex.quote(input_controller_log_path)} {shlex.quote(input_controller_pid_path)} >/dev/null 2>&1 || true
exit 0
"""
    with contextlib.suppress(Exception):
        await daytona_service.exec_command(
            sandbox_id,
            f"bash -lc {shlex.quote(cleanup_script)}",
            timeout=15,
            error_prefix="Failed to stop Daytona remote browser controller",
        )


async def start_daytona_remote_browser_controller(
    daytona_service: Any,
    *,
    sandbox_id: str,
    session_id: str,
    width: int,
    height: int,
    device_scale_factor: float,
    port: int,
) -> None:
    user_data_dir = f"/tmp/hobbes-remote-browser-{session_id}"
    log_path = f"/tmp/hobbes-remote-browser-{session_id}.log"
    startup_script = f"""
set -euo pipefail
pkill -f {shlex.quote(f"--remote-debugging-port={port}")} >/dev/null 2>&1 || true
rm -rf {shlex.quote(user_data_dir)}
mkdir -p {shlex.quote(user_data_dir)}
chrome="$(
  command -v chromium ||
  command -v chromium-browser ||
  command -v google-chrome ||
  command -v google-chrome-stable ||
  find /ms-playwright -type f -path '*/chrome-linux/chrome' 2>/dev/null | head -n 1
)"
test -n "$chrome"
setsid -f "$chrome" \
  --headless=new \
  --no-sandbox \
  --disable-setuid-sandbox \
  --disable-dev-shm-usage \
  --disable-gpu \
  --hide-scrollbars=false \
  --remote-debugging-address=0.0.0.0 \
  --remote-debugging-port={port} \
  --user-data-dir={shlex.quote(user_data_dir)} \
  --window-size={width},{height} \
  --force-device-scale-factor={device_scale_factor} \
  about:blank > {shlex.quote(log_path)} 2>&1 < /dev/null &
for i in $(seq 1 40); do
  curl -fsS --max-time 2 http://127.0.0.1:{port}/json/version >/dev/null 2>&1 && exit 0
  sleep 0.25
done
cat {shlex.quote(log_path)} 2>/dev/null || true
exit 1
"""
    await daytona_service.exec_command(
        sandbox_id,
        f"bash -lc {shlex.quote(startup_script)}",
        timeout=30,
        error_prefix="Failed to start Daytona remote browser controller",
    )


async def start_sandbox_input_controller(
    daytona_service: Any,
    *,
    sandbox_id: str,
    session_id: str,
    cdp_port: int,
    input_controller_port: int,
    token: str,
) -> None:
    controller_path = f"/tmp/hobbes-input-controller-{session_id}.py"
    log_path = f"/tmp/hobbes-input-controller-{session_id}.log"
    pid_path = f"/tmp/hobbes-input-controller-{input_controller_port}.pid"
    encoded_script = base64.b64encode(sandbox_input_controller_script().encode("utf-8")).decode("ascii")
    startup_script = f"""
set -euo pipefail
if [ -f {shlex.quote(pid_path)} ]; then
  kill "$(cat {shlex.quote(pid_path)})" >/dev/null 2>&1 || true
  rm -f {shlex.quote(pid_path)}
fi
printf %s {shlex.quote(encoded_script)} | base64 -d > {shlex.quote(controller_path)}
chmod 600 {shlex.quote(controller_path)}
python_bin=""
for candidate in /workspace/backend/backend/.venv/bin/python /workspace/backend/.venv/bin/python /workspace/hobbesBackend/backend/.venv/bin/python python3 python; do
  if command -v "$candidate" >/dev/null 2>&1 || [ -x "$candidate" ]; then
    if "$candidate" -c 'import websockets' >/dev/null 2>&1; then
      python_bin="$candidate"
      break
    fi
  fi
done
test -n "$python_bin"
HOBBES_INPUT_CONTROLLER_TOKEN={shlex.quote(token)} \
HOBBES_INPUT_CONTROLLER_PORT={input_controller_port} \
HOBBES_CDP_PORT={cdp_port} \
setsid "$python_bin" {shlex.quote(controller_path)} > {shlex.quote(log_path)} 2>&1 < /dev/null &
echo $! > {shlex.quote(pid_path)}
for i in $(seq 1 40); do
  curl -fsS --max-time 2 -H {shlex.quote(f"Authorization: Bearer {token}")} http://127.0.0.1:{input_controller_port}/health >/dev/null 2>&1 && exit 0
  sleep 0.25
done
cat {shlex.quote(log_path)} 2>/dev/null || true
exit 1
"""
    await daytona_service.exec_command(
        sandbox_id,
        f"bash -lc {shlex.quote(startup_script)}",
        timeout=30,
        error_prefix="Failed to start Daytona sandbox input controller",
    )
