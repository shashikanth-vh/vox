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


async def test_a_company_zip_is_passed_on_as_it_arrives_with_its_length(monkeypatch):
    """Release 437: "Download all" can be gigabytes. The gateway hands the zip on chunk by
    chunk with the Register's Content-Length (so the screen can say how far it is), and a
    refusal — the files are too large together — arrives as the Register wrote it."""
    monkeypatch.setenv("GATEWAY_REQUIRE_AUTH", "false")
    from app.config import get_settings
    get_settings.cache_clear()
    from app.main import _DOWNLOAD_ROUTES, create_app

    parts = [b"PK" + b"a" * 4000, b"b" * 6000, b"c" * 10]
    stream = _Chunks(parts)
    seen: list[httpx.Request] = []

    def upstream(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if "under=too-large" in str(req.url):
            return httpx.Response(422, headers={"content-type": "application/problem+json"},
                                  stream=_Chunks([b'{"detail": "These files are over 2 GB together"}']))
        return httpx.Response(200, stream=stream, headers={
            "content-type": "application/zip", "content-length": str(sum(map(len, parts))),
            "x-packed": "3", "content-disposition": 'attachment; filename="ACME-documents.zip"'})

    app = create_app()
    app.state.oidc = None
    app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    gw = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw")
    path = "/v1/entities/0b7c9d5e-1111-4222-8333-444455556666/documents/archive"
    async with gw:
        async with gw.stream("GET", path, params={"max_file_kb": 500},
                             headers={"X-API-Key": "client-key"}) as r:
            got = b"".join([chunk async for chunk in r.aiter_raw()])
            head = dict(r.headers)
        assert r.status_code == 200 and got == b"".join(parts) and stream.closed
        assert head["content-length"] == str(len(got)) and head["x-packed"] == "3"
        assert head["content-type"] == "application/zip"
        assert "ACME-documents.zip" in head["content-disposition"]
        assert "max_file_kb=500" in str(seen[0].url)
        refused = await gw.get(path, params={"under": "too-large"}, headers={"X-API-Key": "client-key"})
        assert refused.status_code == 422 and "over 2 GB" in refused.json()["detail"]
    # that route and no other: a document's own bytes and a smaller copy keep the buffered forward
    assert _DOWNLOAD_ROUTES.match(path)
    assert not _DOWNLOAD_ROUTES.match("/v1/documents/0b7c/smaller")
    assert not _DOWNLOAD_ROUTES.match("/v1/entities/0b7c/documents")
    assert not _DOWNLOAD_ROUTES.match(path + "/x")
