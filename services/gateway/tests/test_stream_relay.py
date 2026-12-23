"""The Studio chat lane is relayed as it is written, not buffered whole.

Pure ASGI (no stack): the upstream is an httpx mock that answers in chunks, and the
gateway must hand each chunk on with the orchestrator's injected key — while every
other route keeps the buffered forward."""

from __future__ import annotations

import httpx
import pytest

pytestmark = pytest.mark.asyncio


class _Chunks(httpx.AsyncByteStream):
    def __init__(self, parts: list[bytes]) -> None:
        self.parts = parts
        self.closed = False

    async def __aiter__(self):
        for p in self.parts:
            yield p

    async def aclose(self) -> None:
        self.closed = True


async def test_studio_chat_streams_through_with_the_upstream_key(monkeypatch):
    monkeypatch.setenv("GATEWAY_REQUIRE_AUTH", "false")
    monkeypatch.setenv("GATEWAY_ORCHESTRATOR_URL", "http://orch:8000")
    monkeypatch.setenv("GATEWAY_ORCHESTRATOR_API_KEY", "orch-key")
    from app.config import get_settings
    get_settings.cache_clear()
    from app.main import _STREAM_PATHS, create_app

    seen: list[httpx.Request] = []
    stream = _Chunks([b'{"type":"start"}\n', b'{"type":"text","text":"Hi"}\n',
                      b'{"type":"done"}\n'])

    def upstream(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, stream=stream,
                              headers={"content-type": "application/x-ndjson"})

    app = create_app()
    app.state.oidc = None
    app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    gw = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    async with gw, gw.stream("POST", "/orchestrator/v1/studio/chat",
                             json={"model": "glm5.3"},
                             headers={"X-API-Key": "client-key"}) as r:
        got = [line async for line in r.aiter_lines() if line]
        ctype = r.headers["content-type"]
    assert got == ['{"type":"start"}', '{"type":"text","text":"Hi"}', '{"type":"done"}']
    assert ctype.startswith("application/x-ndjson")
    assert stream.closed
    req = seen[0]
    assert str(req.url) == "http://orch:8000/v1/studio/chat"
    assert req.headers["x-api-key"] == "orch-key"   # the client's key never travels
    # Only the chat route streams; Studio's other routes are plain JSON.
    assert {"/orchestrator/v1/studio/chat"} == set(_STREAM_PATHS)
    get_settings.cache_clear()
