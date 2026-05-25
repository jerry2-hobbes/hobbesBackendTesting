import json

import pytest

from daytona_demo import remote_browser
from daytona_demo.remote_browser import RemoteBrowserSession, RemoteBrowserStore


class FakeRedis:
    is_connected = True
    worker_id = "test-worker"

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.values[key] = value
        return True

    async def delete(self, key: str) -> bool:
        self.values.pop(key, None)
        return True

    async def set_if_not_exists(self, key: str, value: str, ex: int | None = None) -> bool:
        if key in self.values:
            return False
        self.values[key] = value
        return True

    async def delete_if_value(self, key: str, value: str) -> bool:
        if self.values.get(key) == value:
            self.values.pop(key, None)
            return True
        return False


def test_cdp_websocket_url_from_daytona_preview_rewrites_localhost_url() -> None:
    rewritten = remote_browser._cdp_websocket_url_from_preview(
        "https://9222-demo.daytonaproxy.net",
        "ws://127.0.0.1:9222/devtools/page/abc123",
    )

    assert rewritten == "wss://9222-demo.daytonaproxy.net/devtools/page/abc123"


@pytest.mark.asyncio
async def test_remote_browser_store_reconstructs_session_from_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_redis = FakeRedis()
    monkeypatch.setattr(remote_browser, "get_redis", lambda: fake_redis)
    session = RemoteBrowserSession(
        session_id="rb_test",
        sandbox_id="sandbox-1",
        organization_id="org-1",
        url="https://app.example.com",
        width=1280,
        height=900,
        device_scale_factor=1.0,
        port=9222,
        user_data_dir="",
        process=None,
        page_ws_url="wss://9222-demo.daytonaproxy.net/devtools/page/abc123",
        cdp_http_url="https://9222-demo.daytonaproxy.net",
        runtime="daytona",
    )
    first_store = RemoteBrowserStore()
    await first_store._persist_session(session)

    second_store = RemoteBrowserStore()
    reconstructed = await second_store.get(
        session_id="rb_test",
        sandbox_id="sandbox-1",
        organization_id="org-1",
    )

    assert reconstructed.session_id == "rb_test"
    assert reconstructed.process is None
    assert reconstructed.page_ws_url == "wss://9222-demo.daytonaproxy.net/devtools/page/abc123"
    assert reconstructed.cdp_http_url == "https://9222-demo.daytonaproxy.net"
    stored = json.loads(fake_redis.values["daytona:remote_browser:session:rb_test"])
    assert stored["last_used_at"] >= session.last_used_at
