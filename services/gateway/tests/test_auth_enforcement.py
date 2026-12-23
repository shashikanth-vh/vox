"""Gateway auth enforcement — the proxy must not forward anonymous/forged identity.

These don't need the full 3-service stack: the 401 short-circuits before the resolver
or upstream is touched, so we drive the ASGI app directly with require_auth on."""

from __future__ import annotations

import httpx
import pytest

pytestmark = pytest.mark.asyncio


async def _app(monkeypatch, **env):
    for k, val in env.items():
        monkeypatch.setenv(k, val)
    from app.config import get_settings
    get_settings.cache_clear()
    from app.main import create_app
    app = create_app()
    # Minimal state so the proxy's pre-auth branch runs without real upstreams.
    app.state.oidc = None
    return app


async def test_require_auth_refuses_anonymous_proxy(monkeypatch):
    app = await _app(monkeypatch, GATEWAY_REQUIRE_AUTH="true",
                     GATEWAY_GATEWAY_SHARED_SECRET="s")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://gw") as c:
        # No identity at all → 401, never a machine-caller passthrough.
        r = await c.get("/v1/entities")
        assert r.status_code == 401
        # A forged X-User-Email is NOT accepted under require_auth (OIDC would be the
        # only trusted source; here there is none configured, so still 401).
        r = await c.get("/v1/entities", headers={"X-User-Email": "admin@evamfinance.com"})
        assert r.status_code == 401
    from app.config import get_settings
    get_settings.cache_clear()


async def test_incoming_user_email_is_stripped_from_forwarding(monkeypatch):
    """The forward-header skip set must include x-user-email so a client can never
    smuggle an identity straight through to the Register."""
    await _app(monkeypatch, GATEWAY_REQUIRE_AUTH="false")
    from app.main import _SKIP_REQUEST_HEADERS
    for h in ("x-user-email", "x-user-id", "x-user-roles", "x-authz-decision",
              "x-gateway-auth", "x-user-report-ids", "x-user-reports"):
        assert h in _SKIP_REQUEST_HEADERS
    from app.config import get_settings
    get_settings.cache_clear()


async def test_oauth_callback_is_exempt_under_require_auth(monkeypatch):
    """Google's OAuth redirect reaches the edge with NO bearer. The exact exempt path
    must pass the auth gate (and then fail on the missing upstream — anything but 401);
    every other vocx path stays refused."""
    app = await _app(monkeypatch, GATEWAY_REQUIRE_AUTH="true",
                     GATEWAY_GATEWAY_SHARED_SECRET="s")
    seen = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, text="<h2>connected</h2>")

    app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://gw") as c:
        exempt = await c.get("/vocx/v1/auth/callback?code=x&state=Priya")
        assert exempt.status_code == 200, exempt.text     # forwarded to the vocx upstream
        assert seen and "/v1/auth/callback" in seen[0]
        gated = await c.get("/vocx/v1/interactions")
        assert gated.status_code == 401                    # everything else stays gated
    await app.state.client.aclose()


async def _raw(app, method: str, raw_path: str) -> tuple[int, bytes]:
    """One request with the path EXACTLY as a hostile client would send it.

    An httpx test client tidies ``..`` out of a URL before it sends, so the path the
    edge really delivers has to be put on the ASGI scope by hand: decoded once in
    ``path`` (as the server does) and untouched in ``raw_path``."""
    from urllib.parse import unquote

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http", "path": unquote(raw_path),
        "raw_path": raw_path.encode(), "query_string": b"", "root_path": "",
        "headers": [(b"host", b"gw")], "client": ("203.0.113.9", 4000),
        "server": ("gw", 80),
    }
    sent: list[dict] = []
    first = True

    async def receive() -> dict:
        nonlocal first
        if first:
            first = False
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent.append(message)

    await app(scope, receive, send)
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, body


@pytest.mark.parametrize("raw_path", [
    "/pulse/v1/news/bot/../monitor",               # out of the bot door, into PULSE
    "/pulse/v1/news/bot/%2e%2e/monitor",           # the same, percent-encoded
    "/pulse/v1/news/bot/..%2fmonitor",
    "/pulse/v1/news/bot/%252e%252e/monitor",       # ... and encoded twice
    "/pulse/v1/news/bot/../../items",
    "/pulse/v1/news/bot/x/../../email-digest",
    "/pulse/v1/news/bot/./../monitor",
    "/pulse/v1/news/bot/..%5cmonitor",             # a backslash some servers read as /
    "/v1/intake/enquiries/../entities",            # the older bearer-less prefix
    "/v1/intake/enquiries/tok/../../leads",
    "/pulse/v1/news/bot//monitor",
    "/pulse/v1/news/bot/worklist%3fx=1",           # a '?' hidden in the path
    "/pulse/v1/news/bot/worklist%23/x",
])
async def test_a_bearerless_door_cannot_be_walked_out_of(monkeypatch, raw_path):
    """The bot door and the intake links are open WITHOUT a bearer, by prefix. A path
    that the forwarding client would rewrite (``..``, an encoded slash, an empty
    segment) passed the prefix test and then landed on a different route — PULSE's
    monitor, its mailer, the Register — with the service's own key and no user. Such a
    path is refused before anything is decided on it, and nothing is forwarded."""
    app = await _app(monkeypatch, GATEWAY_REQUIRE_AUTH="true",
                     GATEWAY_GATEWAY_SHARED_SECRET="s",
                     GATEWAY_PULSE_URL="http://pulse:8000", GATEWAY_PULSE_API_KEY="k")
    seen: list[str] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url}")
        return httpx.Response(200, json={"leaked": True})

    app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    for method in ("GET", "POST"):
        status, body = await _raw(app, method, raw_path)
        assert status == 400, (method, raw_path, status, body)
        assert b"leaked" not in body
    assert seen == [], seen                       # the upstream was never called
    await app.state.client.aclose()
    from app.config import get_settings
    get_settings.cache_clear()


async def test_the_doors_themselves_still_open(monkeypatch):
    """The refusal is for a rewritten path only: the bot door, an intake link and an
    ordinary gated route behave as before (forwarded, forwarded, 401)."""
    app = await _app(monkeypatch, GATEWAY_REQUIRE_AUTH="true",
                     GATEWAY_GATEWAY_SHARED_SECRET="s",
                     GATEWAY_PULSE_URL="http://pulse:8000", GATEWAY_PULSE_API_KEY="k",
                     GATEWAY_REGISTER_URL="http://register:8000")
    seen: list[str] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.url.host}{request.url.path}")
        return httpx.Response(200, json={"ok": True})

    app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    assert (await _raw(app, "GET", "/pulse/v1/news/bot/worklist"))[0] == 200
    assert (await _raw(app, "GET", "/v1/intake/enquiries/abc123/approve"))[0] == 200
    assert (await _raw(app, "GET", "/pulse/v1/news/monitor"))[0] == 401
    # A name with a space or a percent sign in it is an ordinary path, not an attack.
    assert (await _raw(app, "GET", "/pulse/v1/news/bot/skill%20notes"))[0] == 200
    assert (await _raw(app, "GET", "/pulse/v1/news/bot/100%25"))[0] == 200
    assert seen == ["pulse/v1/news/bot/worklist", "register/v1/intake/enquiries/abc123/approve",
                    "pulse/v1/news/bot/skill notes", "pulse/v1/news/bot/100%"]
    await app.state.client.aclose()
    from app.config import get_settings
    get_settings.cache_clear()


async def test_unsafe_path_names_the_reason():
    from app.main import _unsafe_path

    assert _unsafe_path("/v1/entities") is None
    assert _unsafe_path("/v1/entities/") is None            # a trailing slash is plain
    assert _unsafe_path("/") is None
    assert _unsafe_path("/v1/documents/Q1 results (final).pdf") is None
    assert _unsafe_path("/v1/a/../b") == "a '.' or '..' segment"
    assert _unsafe_path("/v1/a/./b") == "a '.' or '..' segment"
    assert _unsafe_path("/v1/a/%2e%2e/b") == "a '.' or '..' segment"
    assert _unsafe_path("/v1//b") == "an empty segment"
    assert _unsafe_path("/v1/a\\b") == "a backslash"
    assert _unsafe_path("/v1/a?b") == "an encoded '?' or '#'"
    assert _unsafe_path("/v1/a\x00b") == "a control character"
    assert _unsafe_path("/v1/%25252525252e%25252525252e/b") == "too many layers of percent-encoding"
