"""The public-record fetcher as its own small service — where pages from the open web
are downloaded and parsed, away from everything that matters.

The orchestrator holds the Register's key, the signing secret and the model key; a page
from the internet should not be opened in the same process. This service holds none of
them (it reads no PRISM setting but its own key and limits), sits on a network of its own
with the orchestrator as its only neighbour, and does one thing: ``POST /v1/fetch`` with a
URL and the hosts the check may read → the page's text and links, or a refusal with its
reason (422). The rules are ``app.public_record.Fetcher``'s: https on 443, the listed
hosts only, every redirect re-checked, public addresses only, a size cap, a time cap, a
fresh cookie-less client per request.

Run it:  python -m app.fetch_service   (same image as the orchestrator, different command).
"""

from __future__ import annotations

import asyncio
import hmac
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app import public_record as pr
from evam_backend_core.logging import configure_logging, get_logger

log = get_logger("fetch_service")


class FetchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=9, max_length=2000)
    domains: list[str] = Field(min_length=1, max_length=40)
    render: bool = False
    clicks: list[int] = Field(default_factory=list, max_length=4)


# What a container that opens web pages must NOT be able to reach: the cloud metadata
# service (instance credentials). More may be named in FETCHER_GUARD_PROBES ("host:port,…").
_GUARD_PROBES = (("169.254.169.254", 80),)


async def egress_guarded() -> bool:
    """True when none of the forbidden destinations accepts a connection from here —
    i.e. the host firewall for this container's network is in place
    (deploy/compose/public-record-firewall.sh)."""
    probes = list(_GUARD_PROBES)
    for item in os.environ.get("FETCHER_GUARD_PROBES", "").split(","):
        host, _, port = item.strip().rpartition(":")
        if host and port.isdigit():
            probes.append((host, int(port)))
    for dest, dport in probes:
        try:
            _r, w = await asyncio.wait_for(asyncio.open_connection(dest, dport), 1.5)
        except (OSError, TimeoutError):
            continue
        w.close()
        return False
    return True


def create_app(browser: Any = None,
               guard: Callable[[], Awaitable[bool]] | None = None) -> FastAPI:
    key = os.environ.get("FETCHER_API_KEY", "").strip()
    pr.BLOCKED_HOSTS.update(h.strip().lower().removeprefix("www.") for h in os.environ.get(
        "FETCHER_BLOCKED_HOSTS", "").split(",") if h.strip())
    # The browser runs pages' own code, without Chromium's sandbox. It is used only
    # while this container is proved unable to reach what it must not (checked again
    # every minute); otherwise renders are refused and plain fetching carries on.
    require_guard = os.environ.get("FETCHER_REQUIRE_EGRESS_GUARD", "true").lower() != "false"
    guard = guard or egress_guarded
    guard_seen: dict[str, Any] = {"at": 0.0, "ok": False}

    async def guarded() -> bool:
        if not require_guard:
            return True
        if time.monotonic() - guard_seen["at"] > 60 or not guard_seen["at"]:
            ok = await guard()
            if ok != guard_seen["ok"] or not guard_seen["at"]:
                log.warning("egress_guard", extra={"ok": ok})
            guard_seen.update(at=time.monotonic(), ok=ok)
        return bool(guard_seen["ok"])

    max_bytes = int(os.environ.get("FETCHER_MAX_MB", "3")) * 1024 * 1024
    timeout_s = float(os.environ.get("FETCHER_TIMEOUT_S", "20"))
    app = FastAPI(title="PRISM public-record fetcher", docs_url=None, redoc_url=None,
                  openapi_url=None)
    # The headless browser, for pages built by scripts (FETCHER_BROWSER=true, on an
    # image that carries Chromium — Dockerfile.fetcher). Started on first use.
    if browser is None and os.environ.get("FETCHER_BROWSER", "").lower() == "true":
        from app.fetch_browser import Browser

        browser = Browser(max_bytes=max_bytes, timeout_s=timeout_s,
                          no_sandbox=os.environ.get("FETCHER_BROWSER_NO_SANDBOX", "").lower()
                          == "true")
    app.state.browser = browser

    @app.get("/readyz")
    async def readyz() -> dict[str, Any]:
        ok = await guarded()
        return {"ok": bool(key), "browser": browser is not None and ok, "egress_guard": ok}

    @app.post("/v1/fetch")
    async def fetch(payload: FetchIn, x_api_key: str = Header(default="")) -> Any:
        # No key configured = nobody gets in (never an open relay).
        if not key or not hmac.compare_digest(x_api_key.encode(), key.encode()):
            return JSONResponse(status_code=401, content={"detail": "unauthorised"})
        if payload.render:
            if browser is None:
                return JSONResponse(status_code=422,
                                    content={"refused": "this fetcher has no browser"})
            if not await guarded():
                return JSONResponse(status_code=422, content={
                    "refused": "the browser is off: this container can reach the cloud "
                               "metadata service (apply public-record-firewall.sh)"})
            try:
                page = await browser.render(payload.url, payload.domains, payload.clicks)
            except pr.FetchRefused as exc:
                log.info("render_refused", extra={"reason": str(exc)})
                return JSONResponse(status_code=422, content={"refused": str(exc)})
            return {"url": page.url, "ctype": page.ctype, "sha256": page.sha256,
                    "text": page.text[:600_000], "links": page.links,
                    "fetched_at": page.fetched_at, "rendered": True,
                    "controls": getattr(page, "controls", []),
                    "hidden_chars": page.hidden_chars}
        async with pr.new_fetch_client(timeout_s) as client:
            # The caller paces a host across its run; one request here is one page.
            fetcher = pr.Fetcher(client, max_bytes=max_bytes, timeout_s=timeout_s, min_gap_s=0)
            try:
                page = await fetcher.get(payload.url, payload.domains)
            except pr.FetchRefused as exc:
                log.info("fetch_refused", extra={"reason": str(exc)})
                return JSONResponse(status_code=422, content={"refused": str(exc)})
        log.info("fetch", extra={"bytes": len(page.blob), "chars": len(page.text),
                                 "links": len(page.links)})
        return {"url": page.url, "ctype": page.ctype, "sha256": page.sha256,
                "text": page.text[:600_000], "links": page.links,
                "fetched_at": page.fetched_at, "hidden_chars": page.hidden_chars}

    return app


app = create_app()


def main() -> None:  # pragma: no cover - process entrypoint
    import uvicorn

    configure_logging()
    uvicorn.run("app.fetch_service:app", host="0.0.0.0", port=8000, log_level="info")  # noqa: S104


if __name__ == "__main__":  # pragma: no cover
    main()
