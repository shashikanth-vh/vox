"""A headless browser for the fetch service — for pages that only show their content
after their scripts have run (a filing table that says "Loading…" in the plain HTML).

It lives in the fetch service only (``python -m app.fetch_service`` with
``FETCHER_BROWSER=true``, built from ``Dockerfile.fetcher``): a container with none of
PRISM's credentials and no route to its services. The orchestrator's image carries no
browser. Playwright is imported here lazily, so nothing else needs it installed.

A browser fetches far more than the page it is pointed at, so every request it makes is
decided here (``decide``), not by the page:

* **The page itself** — and any later navigation of it, and any frame inside it — must be
  on the hosts the check may read. A script that sends the tab elsewhere is stopped, and
  the page is refused if it still ends up off the list.
* **What the page loads** (scripts, styles, its own data calls) may come from other
  hosts, since that is how sites are built — but only over https on the standard port,
  only from names that resolve to public addresses (never the VPC, the metadata service
  or loopback), and only as GET / POST / HEAD / OPTIONS.
* **Never loaded:** images, video, audio, fonts; web sockets; service workers; downloads;
  pop-ups (closed at once).
* **Budgets:** requests per page, seconds, and the size of the page handed back.
* **Nothing kept:** a fresh browser context per page — no cookies, storage or cache
  carries from one page to the next.

Only the rendered page's text and links leave this process (``public_record.read_page``).
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import ipaddress
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

from app import public_record as pr
from evam_backend_core.logging import get_logger

log = get_logger("fetch_browser")

BLOCKED_TYPES = frozenset({"image", "media", "font", "websocket", "eventsource", "manifest",
                           "texttrack", "ping"})
ALLOWED_METHODS = frozenset({"GET", "POST", "HEAD", "OPTIONS"})
MAX_REQUESTS = 200
MAX_CLICKS = 4

# Take out of the page what a person looking at it would not see, before its text is
# read: hidden text is where instructions aimed at a model are put. Opacity is left
# alone (pages fade real content in from zero). Returns how many characters went.
_DROP_HIDDEN_JS = """
() => {
  let n = 0;
  for (const el of Array.from(document.querySelectorAll('body *'))) {
    if (!el.isConnected) continue;
    const tag = el.tagName;
    if (tag === 'SCRIPT' || tag === 'STYLE' || tag === 'BR' || tag === 'NOSCRIPT') continue;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden' || st.visibility === 'collapse'
        || parseFloat(st.fontSize) < 1) {
      n += (el.textContent || '').trim().length;
      el.remove();
    }
  }
  return n;
}
"""

# The things on a page that can be pressed without being links: buttons and tabs that
# are visible, enabled and labelled. Listed in document order, so the same page gives
# the same numbers on a second visit. ``mark`` writes each one's number after its label.
_CONTROLS_JS = """
(mark) => {
  const out = [];
  const seen = new Set();
  for (const el of document.querySelectorAll('button, [role="tab"], [role="button"], summary')) {
    if (seen.has(el) || el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    if (r.width < 2 || r.height < 2 || st.visibility === 'hidden' || st.display === 'none') continue;
    const label = (el.innerText || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
    if (!label || label.length > 60) continue;
    seen.add(el);
    el.setAttribute('data-prism-control', String(out.length));
    if (mark) el.insertAdjacentText('beforeend', ' \u27eac' + out.length + '\u27eb');
    out.push(label);
    if (out.length >= 60) break;
  }
  return out;
}
"""


def decide(url: str, method: str, resource_type: str, is_document: bool,
           domains: tuple[str, ...] | list[str]) -> str | None:
    """Why this request is not allowed, or None when it may go (before the address
    check, which needs DNS). ``is_document``: it loads a page or a frame."""
    parts = urlsplit(url)
    if parts.scheme in ("data", "blob", "about"):
        return None                      # in-page content, no network
    if is_document:
        try:
            pr.check_url(url, domains)
        except pr.FetchRefused as exc:
            return str(exc)
        return None
    if resource_type in BLOCKED_TYPES:
        return f"{resource_type} is not loaded"
    if parts.scheme != "https":
        return "only https is loaded"
    if parts.port not in (None, 443):
        return "only the standard https port is loaded"
    if parts.username or parts.password:
        return "credentials in a URL"
    host = (parts.hostname or "").lower()
    if not host:
        return "no host"
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return "an address, not a name"
    if method.upper() not in ALLOWED_METHODS:
        return f"{method} is not sent"
    return None


class Browser:
    """One headless Chromium for the service; a fresh context per page."""

    def __init__(self, *, max_bytes: int, timeout_s: float, no_sandbox: bool = False,
                 resolver: Callable[[str], Awaitable[None]] | None = None,
                 concurrency: int = 2) -> None:
        self.max_bytes = max_bytes
        self.timeout_s = timeout_s
        self.no_sandbox = no_sandbox
        self.resolver = resolver
        self._gate = asyncio.Semaphore(concurrency)
        self._start = asyncio.Lock()
        self._pw: Any = None
        self._browser: Any = None

    async def _ensure(self) -> Any:
        async with self._start:
            if self._browser is not None and self._browser.is_connected():
                return self._browser
            try:
                from playwright.async_api import async_playwright
            except ImportError as exc:
                raise pr.FetchRefused("this fetcher has no browser installed") from exc
            if self._pw is None:
                self._pw = await async_playwright().start()
            args = ["--disable-dev-shm-usage", "--disable-gpu", "--disable-extensions",
                    "--disable-background-networking", "--disable-sync", "--no-first-run",
                    "--disable-features=Translate,MediaRouter,OptimizationHints"]
            if self.no_sandbox:
                args.append("--no-sandbox")
            try:
                self._browser = await self._pw.chromium.launch(headless=True, args=args)
            except Exception as exc:  # noqa: BLE001 — Playwright raises its own Error types
                log.warning("browser_launch_failed", extra={"error": type(exc).__name__})
                raise pr.FetchRefused("the browser could not be started") from exc
            return self._browser

    async def close(self) -> None:
        if self._browser is not None:
            await self._browser.close()
        if self._pw is not None:
            await self._pw.stop()
        self._browser = self._pw = None

    async def render(self, url: str, domains: tuple[str, ...] | list[str],
                     clicks: list[int] | tuple[int, ...] = ()) -> pr.Page:
        """The page as a browser shows it, under the module's rules. ``clicks``: the
        numbers of the buttons or tabs to press first, in order — each numbered as the
        page stood when it was pressed. Nothing is kept between calls: a second press
        is the same visit made again with one more number."""
        pr.check_url(url, domains)
        if len(clicks) > MAX_CLICKS:
            raise pr.FetchRefused(f"at most {MAX_CLICKS} presses on one page")
        async with self._gate:
            browser = await self._ensure()
            try:
                return await asyncio.wait_for(self._render(browser, url, domains, list(clicks)),
                                              timeout=self.timeout_s * 2 + 15)
            except TimeoutError as exc:
                raise pr.FetchRefused("the browser ran out of time on this page") from exc

    async def _render(self, browser: Any, url: str, domains: tuple[str, ...] | list[str],
                      clicks: list[int]) -> pr.Page:
        resolver = self.resolver or pr.resolve_public
        public: dict[str, bool] = {}
        stats = {"sent": 0, "blocked": 0}

        async def guard(route: Any, request: Any) -> None:
            is_doc = request.resource_type == "document" or request.is_navigation_request()
            why = decide(request.url, request.method, request.resource_type, is_doc, domains)
            host = (urlsplit(request.url).hostname or "").lower()
            if why is None and host:
                if host not in public:
                    try:
                        await resolver(host)
                        public[host] = True
                    except pr.FetchRefused:
                        public[host] = False
                if not public[host]:
                    why = "resolves to a private or reserved address"
            if why is None and stats["sent"] >= MAX_REQUESTS:
                why = "the page's request budget is used up"
            if why is not None:
                stats["blocked"] += 1
                await route.abort("blockedbyclient")
                return
            stats["sent"] += 1
            await route.continue_()

        context = await browser.new_context(
            user_agent=pr.USER_AGENT, accept_downloads=False, service_workers="block",
            java_script_enabled=True, bypass_csp=False, locale="en-IN",
            viewport={"width": 1280, "height": 1600})
        try:
            if hasattr(context, "route_web_socket"):
                await context.route_web_socket("**/*", lambda ws: ws.close())
            await context.route("**/*", guard)
            page = await context.new_page()
            # Any further tab is a pop-up: closed at once.
            context.on("page", lambda popup: asyncio.ensure_future(_close_popup(popup, page)))
            page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))
            try:
                resp = await page.goto(url, wait_until="domcontentloaded",
                                       timeout=self.timeout_s * 1000)
            except Exception as exc:  # noqa: BLE001 — navigation errors and timeouts
                raise pr.FetchRefused(f"the browser could not open it ({type(exc).__name__})") from exc
            if resp is None:
                raise pr.FetchRefused("the browser got no answer")
            if resp.status >= 400:
                raise pr.FetchRefused(f"HTTP {resp.status}")
            ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
            if ctype and ctype not in ("text/html", "application/xhtml+xml"):
                raise pr.FetchRefused(f"{ctype} is not a page the browser reads")
            try:
                # Let the page's own data calls finish; a page that never settles is
                # read as it stands after the wait.
                await page.wait_for_load_state("networkidle", timeout=min(self.timeout_s, 12) * 1000)
            except Exception:  # noqa: BLE001, S110 — a timeout here is expected on busy pages
                pass
            await page.wait_for_timeout(700)
            for n in clicks:
                labels = await page.evaluate(_CONTROLS_JS, False)
                if not 0 <= n < len(labels):
                    raise pr.FetchRefused(f"there is no button {n} on the page")
                try:
                    await page.locator(f'[data-prism-control="{n}"]').first.click(timeout=5000)
                    await page.wait_for_load_state("networkidle", timeout=8000)
                except Exception:  # noqa: BLE001, S110 — a press that changes nothing is not an error
                    pass
                await page.wait_for_timeout(500)
                pr.check_url(page.url, domains)   # a press may not take the tab off the list
            controls = await page.evaluate(_CONTROLS_JS, True)
            try:
                dropped = int(await page.evaluate(_DROP_HIDDEN_JS))
            except Exception:  # noqa: BLE001 — the page is still read; the parser drops inline-hidden text
                dropped = 0
            final = page.url
            pr.check_url(final, domains)      # a script may have moved the tab
            html = (await page.content()).encode("utf-8", "ignore")
            if len(html) > self.max_bytes * 2:
                raise pr.FetchRefused("larger than the fetcher reads")
        finally:
            await context.close()
        out = pr.read_page(pr.Page(final, "text/html", html, fetched_at=_dt.datetime.now(
            _dt.UTC).isoformat(timespec="seconds")))
        out.rendered = True
        out.hidden_chars += dropped
        out.controls = [str(c)[:60] for c in controls]
        log.info("render", extra={"requests": stats["sent"], "blocked": stats["blocked"],
                                  "clicks": len(clicks), "controls": len(out.controls),
                                  "chars": len(out.text), "links": len(out.links)})
        return out


async def _close_popup(popup: Any, keep: Any) -> None:
    """A page may not open more tabs."""
    try:
        if popup is not keep:
            await popup.close()
    except Exception:  # noqa: BLE001, S110 — already gone
        pass
