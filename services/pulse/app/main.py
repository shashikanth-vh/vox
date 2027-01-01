"""PRISM PULSE — the news / adverse-media radar.

What it does, end to end:

1. **Fetch**  — pull raw items from configured providers (RSS / JSON / built-in sample).
2. **Match**  — find which Register entities each item mentions (``app.matching``).
3. **Signal** — classify RED / AMBER / GREEN with auditable keyword rules.
4. **Write**  — file one ``external-intelligence`` row per (item, entity) in the
   Register through the platform SDK. The write is keyed with an Idempotency-Key
   derived from the item URL, so re-running a scan NEVER duplicates intel — the same
   exactly-once pattern VocX uses for touchpoints.
5. **Digest** — ``GET /v1/digest`` summarises the recent intel per entity/signal — the
   payload behind the 7 AM portfolio e-mail.

Stateless and multi-tenant: no database of its own (the Register is the source of
truth; idempotency doubles as dedup), and every endpoint accepts ``X-Tenant`` so one
deployment serves many tenants. Scheduling is external by design — point a Temporal
schedule, Kubernetes CronJob, or plain cron at ``POST /v1/scan``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import re
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from evam_backend_core.errors import register_exception_handlers
from evam_backend_core.logging import configure_logging, get_logger
from evam_backend_core.middleware import RequestContextMiddleware
from evam_register_client import AsyncRegisterClient
from evam_register_client.errors import RegisterError
from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.responses import ORJSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from app import reading_schedule as rsched
from app.config import Settings, get_settings
from app.docs.fetch import DriveLinkFetcher
from app.drive import reader as driver
from app.drive.google import SCOPE as DRIVE_SCOPE
from app.drive.google import GoogleDrive
from app.google_workspace import Workspace
from app.mail import reader as mailr
from app.mail.extract import ExtractError, Extractor
from app.mail.google import SCOPE as GMAIL_SCOPE
from app.mail.google import GoogleError, GoogleMail, NotConfiguredError
from app.mail.match import Firm, firm_from_row
from app.mail.store import MailStore
from app.matching import WatchEntity, classify_signal, match_entities
from app.news import agentrun, bot, grokmail, presence
from app.news import mcp as newsmcp
from app.news import monitor as mon
from app.news import reading as rd
from app.news import schedules as sched
from app.news.analyst import Analyst
from app.news.live import LiveChannel
from app.news.mailer import digest_html, digest_page, send_email
from app.news.search import NewsSearch
from app.news.triage import POLICY_THEMES
from app.providers import NewsItem, build_providers

log = get_logger("pulse")


class SweepIn(BaseModel):
    """A whole sweep in one request: every term the desk wants scanned.

    The browser used to send these one at a time — one HTTP round trip per firm per
    watch term, strictly sequential, because a `for` loop that awaits cannot overlap.
    Four hundred firms is then four hundred serial crossings of the gateway.
    """

    model_config = ConfigDict(extra="forbid")

    terms: list[str] = Field(min_length=1, max_length=1200)
    date_from: str = Field(default="", max_length=10)
    date_to: str = Field(default="", max_length=10)
    limit: int = Field(default=40, ge=1, le=100)
    # The terms belonging to companies we already have money out to. Polarity depends on
    # the relationship and only the CALLER holds the book, so it says which is which —
    # "raises fresh debt" is a win for a prospect and a review flag for a borrower.
    live_terms: list[str] = Field(default_factory=list, max_length=1200)
    # A sweep's terms are firm NAMES: searched in quotes, and an article is kept only
    # if it prints the name. Off only for a sweep of topics rather than firms.
    strict: bool = True


class ItemIn(BaseModel):
    """One news item pushed by an external feeder (scraper, paid API webhook, human).

    Either name the entity explicitly (``entity_id``) or let PULSE match it against the
    tenant's watchlist like a scanned item.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(max_length=400)
    summary: str | None = None
    url: str | None = None
    source: str = Field(default="push", max_length=120)
    published_at: str | None = None
    entity_id: uuid.UUID | None = None
    signal: str | None = Field(default=None, max_length=10)  # override RED/AMBER/GREEN


def _tenant_client(app: FastAPI, tenant: str) -> AsyncRegisterClient:
    """One Register client per tenant, created lazily and reused (connection pooling).
    This is the whole multi-tenancy story for PULSE: the tenant only ever travels in
    the ``X-Tenant`` header down to the Register, which scopes every row."""
    clients: dict[str, AsyncRegisterClient] = app.state.register_clients
    if tenant not in clients:
        settings = get_settings()
        clients[tenant] = AsyncRegisterClient(
            base_url=settings.register_base_url,
            api_key=settings.register_api_key,
            tenant=tenant,
            actor="pulse",
        )
    return clients[tenant]


def _mirror_info(settings: Settings) -> dict[str, Any] | None:
    """None on a box that runs its own radar. On a copy: which box it copies and, from
    the receive step's note, when the copy was taken and applied — None for a time not
    known (no copy received yet, or the note unreadable), never a made-up one."""
    of = settings.mirror_of.strip()
    if not of:
        return None
    note: dict[str, Any] = {}
    try:
        with open(settings.mirror_file, encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            note = loaded
    except (OSError, ValueError):
        pass
    return {"of": of,
            "taken_at": note.get("taken_at") or None,
            "applied_at": note.get("applied_at") or None,
            "revision": note.get("revision") or None}


def _mirror_refused(settings: Settings, what: str) -> ORJSONResponse | None:
    """On a copy, work that would search, file, mail or spend is refused with the reason
    (409), never done a second time beside the box that really runs it."""
    of = settings.mirror_of.strip()
    if not of:
        return None
    return ORJSONResponse(status_code=409, content={
        "ok": False, "mirror": True,
        "message": f"This PRISM is a copy of {of}: {what} runs there, and arrives here "
                   "with the next copy."})


def _require_api_key(settings: Settings, provided: str | None) -> ORJSONResponse | None:
    """PULSE's own front door. Open when PULSE_API_KEYS is empty (dev); constant-time
    comparison when set (prod)."""
    keys = settings.api_key_list()
    if not keys:
        return None
    if provided and any(hmac.compare_digest(provided, k) for k in keys):
        return None
    return ORJSONResponse(status_code=401, content={"error": {
        "type": "unauthorized", "title": "Unauthorized",
        "detail": "Missing or invalid X-API-Key."}})


async def _load_watchlist(client: AsyncRegisterClient, max_entities: int) -> list[WatchEntity]:
    """The tenant's entities, slimmed to what the matcher needs."""
    watchlist: list[WatchEntity] = []
    async for row in client.iterate("entities", page_size=200):
        watchlist.append(WatchEntity(id=row["id"], code=row.get("code") or "",
                                     legal_name=row.get("legal_name") or "",
                                     display_name=row.get("display_name")))
        if len(watchlist) >= max_entities:
            log.warning("pulse_watchlist_capped", extra={"cap": max_entities})
            break
    return watchlist


def _idempotency_key(tenant: str, entity_id: str, item: NewsItem) -> str:
    """Stable identity of one (item, entity) pair. The URL is the natural identity of a
    news item; the title is the fallback for feeds without URLs. Hashing keeps the key
    short and header-safe."""
    identity = item.url or item.title
    digest = hashlib.sha256(identity.encode()).hexdigest()[:32]
    return f"pulse:{tenant}:{entity_id}:{digest}"


async def _file_intel(client: AsyncRegisterClient, tenant: str, entity: WatchEntity,
                      item: NewsItem, signal: str) -> dict:
    """One intel row in the Register. Idempotent: replaying the same item is a no-op."""
    return await client.create(
        "external-intelligence",
        {
            "entity_id": entity.id,
            "intel_type": "News",
            "source": f"PULSE:{item.source}",
            "signal": signal,
            "title": item.title[:400],
            "summary": item.summary or None,
            "url": item.url or None,
            "observed_at": item.published_at,
            "payload": {"provider": item.source, "matched_on": entity.code or entity.legal_name},
        },
        idempotency_key=_idempotency_key(tenant, entity.id, item),
    )


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, json_logs=settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # noqa: ANN202
        app.state.register_clients = {}
        # One search engine per process: it owns the shared cache, the coalescing map and
        # the bounded upstream pool, so those are shared across requests rather than
        # rebuilt per call.
        app.state.search = NewsSearch(
            disable_gdelt=settings.disable_gdelt, timeout_s=settings.search_timeout_s,
            cache_ttl_s=settings.search_cache_ttl_s, cache_max=settings.search_cache_max,
            upstream_concurrency=settings.upstream_concurrency)
        app.state.schedules = sched.ScheduleStore(settings.schedule_file)
        app.state.running_schedules = set()   # ids with a "Run now" in progress
        app.state.background_runs = set()     # their tasks, kept referenced
        # The permissions failure class announces itself on boot, not weeks later as
        # "my schedules vanished".
        writable, why = app.state.schedules.probe()
        if not writable:
            log.error("pulse_schedule_store_unwritable",
                      extra={"path": settings.schedule_file, "error": why})
        app.state.monitor_store = mon.MonitorStore(settings.monitor_file)
        app.state.presence = presence.Presence(settings.presence_file)
        app.state.analyst = Analyst(settings.analyst_config())
        app.state.monitor = mon.Monitor(
            app.state.monitor_store, app.state.search, _monitor_firms, _file_finding,
            settings.monitor_config(), settings.monitor_tenant_list(),
            rows=_monitor_rows, update=_update_finding, analyst=app.state.analyst)
        app.state.monitor.bot_daily_only = settings.bot_daily_only
        app.state.monitor.bot_quiet_every_days = min(
            max(1, settings.bot_quiet_every_days), mon.Monitor.DAILY_CATCH_UP_DAYS - 1)
        app.state.monitor.bot_quiet_weekdays = settings.quiet_weekdays()
        app.state.monitor.bot_deep_per_night = max(0, settings.bot_deep_per_night)
        app.state.monitor.bot_deep_every_days = max(1, settings.bot_deep_every_days)
        log.info("pulse_analyst", extra={
            "enabled": app.state.analyst.enabled, "model": settings.analyst_model,
            "daily_usd": settings.analyst_daily_usd,
            "discover_per_night": settings.analyst_discover_per_night})
        log.info("pulse_quiet_firms", extra={
            "every_days": app.state.monitor.bot_quiet_every_days,
            "weekdays": ",".join(("mon", "tue", "wed", "thu", "fri", "sat", "sun")[d]
                                 for d in app.state.monitor.bot_quiet_weekdays)})
        # A copy runs none of its own loops: the box it copies searches, files, reads the
        # mailboxes and sends the digests, and this one only receives the result.
        mirror = bool(settings.mirror_of.strip())
        if mirror:
            log.warning("pulse_mirror", extra={
                "of": settings.mirror_of.strip(),
                "held": [n for n, on in (("monitor", settings.monitor_enabled),
                                         ("live", settings.live_enabled),
                                         ("schedules", settings.scheduler_enabled),
                                         ("mail", settings.mail_enabled),
                                         ("drive", settings.drive_enabled)) if on]})
        app.state.monitor_task = None
        if settings.monitor_enabled and not mirror:
            app.state.monitor_task = asyncio.create_task(
                app.state.monitor.loop(tick_seconds=settings.scheduler_tick_s))
        # The live channel: feeds and sector searches all day, filed through the monitor.
        app.state.live = LiveChannel(app.state.monitor, settings.live_config())
        app.state.live_task = None
        if settings.monitor_enabled and settings.live_enabled and not mirror:
            app.state.live_task = asyncio.create_task(app.state.live.loop())
        # The mailbox reader: opt-in per person, read every hour, filed into the Register.
        app.state.mail_store = MailStore(settings.mail_file, settings.mail_token_key)
        app.state.google_mail = GoogleMail(settings.google_client_id, settings.google_client_secret)
        app.state.google_drive = GoogleDrive()
        # Google Workspace (domain-wide delegation): an admin has mailboxes and Drives
        # read without each person connecting. Off until the key file is on the server.
        app.state.workspace = Workspace(settings.google_workspace_key_file,
                                        settings.mail_config().internal_domains)
        app.state.mail_extractor = Extractor(settings.mail_engine, anthropic_key=settings.anthropic_api_key,
                                             sarvam_key=settings.sarvam_api_key,
                                             sarvam_base_url=settings.sarvam_base_url,
                                             sarvam_max_tokens=settings.sarvam_max_tokens)
        app.state.mail_reader = mailr.MailReader(
            app.state.mail_store, app.state.google_mail, app.state.mail_extractor,
            _mail_firms, _mail_subject, _mail_file, _mail_intel,
            settings.mail_config(), settings.mail_tenant_list(), add_domain=_mail_add_domain,
            ingest=_ingest_document, news=_news_mail,
            links=DriveLinkFetcher(app.state.mail_store, app.state.google_mail, app.state.google_drive,
                                   workspace=app.state.workspace),
            workspace=app.state.workspace)
        app.state.mail_task = None
        if settings.mail_enabled and not mirror:
            app.state.mail_task = asyncio.create_task(
                app.state.mail_reader.loop(tick_seconds=settings.scheduler_tick_s))
        # The Drive reader: same store, same Google client, its own permission.
        app.state.drive_reader = driver.DriveReader(
            app.state.mail_store, app.state.google_mail, app.state.google_drive, _mail_firms,
            _ingest_document, settings.drive_config(), settings.mail_tenant_list(),
            workspace=app.state.workspace)
        # Once per change of folders or rules: sort again what the readers filed before
        # (the nine folders, Dec 2026). Safe to repeat; marked done per tenant.
        async def _resort_found() -> None:
            from app.docs.resort import RESORT_VERSION, resort

            await asyncio.sleep(30)
            for tenant in settings.mail_tenant_list():
                t = app.state.mail_store.tenant(tenant)
                if int(t.get("resort_version") or 0) >= RESORT_VERSION:
                    continue
                try:
                    stats = await resort(
                        tenant,
                        lambda tn, after: _tenant_client(app, tn).found_documents(after=after),
                        lambda tn, moves: _tenant_client(app, tn).resection_documents(moves))
                except Exception as exc:  # noqa: BLE001 - tried again at the next start
                    log.warning("pulse_documents_resort_failed",
                                extra={"tenant": tenant, "error": f"{type(exc).__name__}: {exc}"[:300]})
                    continue
                t["resort_version"] = RESORT_VERSION
                t["resort_last"] = stats
                with contextlib.suppress(Exception):
                    app.state.mail_store.save()
            # Zips filed before zips were opened: open them now, once.
            from app.docs.unzip_old import UNZIP_VERSION, unzip_found

            for tenant in settings.mail_tenant_list():
                t = app.state.mail_store.tenant(tenant)
                if int(t.get("unzip_version") or 0) >= UNZIP_VERSION:
                    continue
                try:
                    stats = await unzip_found(
                        tenant,
                        lambda tn, after: _tenant_client(app, tn).found_documents(after=after),
                        lambda tn, doc_id: _tenant_client(app, tn).found_content(doc_id),
                        _ingest_document,
                        lambda tn, items: _tenant_client(app, tn).unpacked_documents(items))
                except Exception as exc:  # noqa: BLE001 - tried again at the next start
                    log.warning("pulse_unzip_old_failed",
                                extra={"tenant": tenant, "error": f"{type(exc).__name__}: {exc}"[:300]})
                    continue
                t["unzip_last"] = stats
                if not stats.get("errors"):
                    t["unzip_version"] = UNZIP_VERSION
                with contextlib.suppress(Exception):
                    app.state.mail_store.save()
            # Found documents onto their checklist rows; the unsorted sorted by what they
            # say (once; a run that could not read everything continues at the next start).
            from app.docs.place import PLACE_VERSION, place_found

            for tenant in settings.mail_tenant_list():
                t = app.state.mail_store.tenant(tenant)
                if int(t.get("place_version") or 0) >= PLACE_VERSION:
                    continue
                memo = t.setdefault("place_memo", {})
                if t.get("place_memo_v") != PLACE_VERSION:
                    # The rules changed: a file read before and NOT placed is read again
                    # (416: against the new folders, and a scan from its OCR'd first page).
                    # What was placed, and the periods read, are kept.
                    for k in [k for k, v in memo.items() if v is None and not str(k).startswith("p:")]:
                        memo.pop(k, None)
                    t["place_memo_v"] = PLACE_VERSION
                try:
                    stats = await place_found(
                        tenant,
                        lambda tn, after: _tenant_client(app, tn).found_documents(after=after),
                        lambda tn, doc_id: _tenant_client(app, tn).found_content(doc_id),
                        lambda tn, moves: _tenant_client(app, tn).resection_documents(moves),
                        getattr(app.state, "mail_extractor", None),
                        memo=memo, lessons=t.get("place_lessons"),
                        head=lambda tn, doc_id: _tenant_client(app, tn).found_head(doc_id))
                except Exception as exc:  # noqa: BLE001 - tried again at the next start
                    log.warning("pulse_place_found_failed",
                                extra={"tenant": tenant, "error": f"{type(exc).__name__}: {exc}"[:300]})
                    continue
                t["place_last"] = stats
                if not stats.get("errors") and not stats.get("unread"):
                    t["place_version"] = PLACE_VERSION
                with contextlib.suppress(Exception):
                    app.state.mail_store.save()

        app.state.resort_task = (asyncio.create_task(_resort_found())
                                 if settings.mail_enabled or settings.drive_enabled else None)
        # The brief of a company's interactions: Sarvam writes it when the Register says
        # somebody asked (app.briefs). Its own client, so it is Sarvam whatever reads the mail.
        from app import briefs as briefs_mod

        app.state.brief_extractor = Extractor(
            briefs_mod.brief_engine(app.state.mail_extractor.engine), sarvam_key=settings.sarvam_api_key,
            sarvam_base_url=settings.sarvam_base_url, sarvam_max_tokens=settings.sarvam_max_tokens)
        app.state.briefs_task = None
        if settings.briefs_enabled and not mirror:
            app.state.briefs_task = asyncio.create_task(briefs_mod.loop(
                settings.mail_tenant_list(),
                lambda tn: _tenant_client(app, tn).owed_briefs(limit=2),
                lambda tn, entity, fingerprint, **kw: _tenant_client(app, tn).brief_written(
                    entity, fingerprint, **kw),
                app.state.brief_extractor, tick_seconds=max(10, settings.briefs_tick_s),
                budget=settings.briefs_budget_chars, chunk=settings.briefs_chunk_chars))
        app.state.drive_task = None
        if settings.drive_enabled and not mirror:
            app.state.drive_task = asyncio.create_task(
                app.state.drive_reader.loop(tick_seconds=settings.scheduler_tick_s))
        app.state.scheduler_task = None
        if settings.scheduler_enabled and not mirror:
            app.state.scheduler_task = asyncio.create_task(
                sched.scheduler_loop(app.state.schedules, _run_one_schedule,
                                     tick_seconds=settings.scheduler_tick_s,
                                     lead=_lead))
        log.info("pulse_started", extra={
            "register": settings.register_base_url,
            "sources": [s.get("name") for s in settings.source_list()],
            "email": settings.smtp().ready, "gdelt": not settings.disable_gdelt,
            "schedules": len(app.state.schedules.all()), "store_writable": writable})
        yield
        for task in (app.state.scheduler_task, app.state.monitor_task, app.state.live_task,
                     app.state.mail_task, app.state.drive_task, app.state.resort_task,
                     app.state.briefs_task,
                     *app.state.monitor.running.values()):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        app.state.monitor_store.save()
        await app.state.live.aclose()
        with contextlib.suppress(Exception):
            app.state.mail_store.save()
        await app.state.analyst.aclose()
        await app.state.google_mail.aclose()
        await app.state.google_drive.aclose()
        await app.state.workspace.aclose()
        await app.state.mail_extractor.aclose()
        await app.state.brief_extractor.aclose()
        for client in app.state.register_clients.values():
            await client.aclose()
        # The engine's own upstream pool holds keep-alive sockets to the news sources.
        await app.state.search.aclose()

    app = FastAPI(title="PRISM PULSE", version="0.1.0",
                  default_response_class=ORJSONResponse, lifespan=lifespan,
                  docs_url="/docs", openapi_url="/openapi.json")
    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)

    def tenant_of(x_tenant: str | None = Header(default=None, alias="X-Tenant")) -> str:
        return x_tenant or settings.register_tenant

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict:
        return {"status": "ok", "service": settings.app_name}

    @app.get("/readyz", include_in_schema=False)
    async def readyz() -> dict:
        return {"status": "ready", "service": settings.app_name}

    @app.post("/v1/scan", tags=["Radar"],
              summary="Run a scan now: fetch every source, match, file intel")
    async def scan(request: Request, tenant: str = Depends(tenant_of),
                   x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        if (denied := _mirror_refused(settings, "a scan that files findings")) is not None:
            return denied
        client = _tenant_client(request.app, tenant)
        watchlist = await _load_watchlist(client, settings.watchlist_max_entities)
        red, green = settings.red_word_list(), settings.green_word_list()

        stats: list[dict] = []
        filed: list[dict] = []
        for provider in build_providers(settings.source_list(), settings.fetch_timeout_s):
            try:
                items = await provider.fetch()
            except Exception as exc:  # noqa: BLE001 - one bad feed must not kill the scan
                log.warning("pulse_provider_failed",
                            extra={"provider": provider.name, "error": str(exc)})
                stats.append({"provider": provider.name, "error": str(exc)})
                continue
            matched_count = 0
            for item in items:
                for entity in match_entities(item, watchlist):
                    signal = classify_signal(item, red, green)
                    try:
                        intel = await _file_intel(client, tenant, entity, item, signal)
                    except RegisterError as exc:
                        log.warning("pulse_intel_write_failed",
                                    extra={"entity": entity.id, "error": str(exc)})
                        continue
                    matched_count += 1
                    filed.append({"intel_id": intel["id"], "entity_id": entity.id,
                                  "signal": signal, "title": item.title})
            stats.append({"provider": provider.name, "items": len(items),
                          "matched": matched_count})
        return {"tenant": tenant, "watchlist_size": len(watchlist),
                "providers": stats, "filed": filed}

    @app.post("/v1/items", status_code=201, tags=["Radar"],
              summary="Push one news item (the door for scrapers / webhooks)")
    async def push_item(payload: ItemIn, request: Request, tenant: str = Depends(tenant_of),
                        x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        client = _tenant_client(request.app, tenant)
        item = NewsItem(source=payload.source, title=payload.title,
                        summary=payload.summary or "", url=payload.url or "",
                        published_at=payload.published_at)
        red, green = settings.red_word_list(), settings.green_word_list()
        signal = payload.signal or classify_signal(item, red, green)

        if payload.entity_id is not None:
            entity = WatchEntity(id=str(payload.entity_id), code="", legal_name="")
            targets = [entity]
        else:
            watchlist = await _load_watchlist(client, settings.watchlist_max_entities)
            targets = match_entities(item, watchlist)
        filed = []
        for entity in targets:
            intel = await _file_intel(client, tenant, entity, item, signal)
            filed.append({"intel_id": intel["id"], "entity_id": entity.id, "signal": signal})
        return ORJSONResponse(status_code=201, content={
            "tenant": tenant, "matched": len(filed), "filed": filed})

    @app.get("/v1/digest", tags=["Radar"],
             summary="The portfolio digest: recent intel grouped by signal and entity")
    async def digest(request: Request, tenant: str = Depends(tenant_of),
                     hours: int = Query(default=24, ge=1, le=24 * 14),
                     x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        client = _tenant_client(request.app, tenant)
        since = datetime.now(UTC) - timedelta(hours=hours)
        by_signal: dict[str, list[dict]] = {"RED": [], "AMBER": [], "GREEN": []}
        page = await client.list("external-intelligence", limit=200, intel_type="News")
        for row in page.items:
            created = row.get("created_at")
            if created and datetime.fromisoformat(created) < since:
                continue
            if row.get("is_dismissed"):
                continue
            by_signal.setdefault(row.get("signal") or "AMBER", []).append({
                "intel_id": row["id"], "entity_id": row.get("entity_id"),
                "title": row.get("title"), "url": row.get("url"),
                "source": row.get("source"), "created_at": created,
                "acknowledged": bool(row.get("acknowledged_at")),
            })
        return {"tenant": tenant, "window_hours": hours,
                "counts": {k: len(v) for k, v in by_signal.items()},
                "items": by_signal}

    # ================= News Radar: search, email, schedules =================
    # The desk-facing half of PULSE. /v1/scan above files intel into the Register on a
    # watchlist; these routes answer "what does the web say about THIS name, right now",
    # email it, and do it on a cadence. Ported from the desk's atlas_serve.py.

    def _recipients(value: Any) -> list[str]:
        """Recipients arrive as a list OR as the one-line string the dialog collects."""
        if isinstance(value, str):
            return [r.strip() for r in re.split(r"[,\n;]", value) if r.strip()]
        return [str(r).strip() for r in (value or []) if str(r).strip()]

    def _firm_terms_for(schedule: dict):
        """An all-firms digest covers the register AS OF SEND TIME, not as of the day
        the schedule was created: answer the tenant's current firm names. run_schedule
        merges these with the stored snapshot (which keeps the desk's typed watch
        terms) and falls back to the snapshot alone if this raises. Each firm comes
        with the key people the analyst listed on it, searched with the firm."""
        async def _fetch() -> list[dict[str, Any]]:
            client = _tenant_client(app, str(schedule.get("tenant") or ""))
            firms: list[dict[str, Any]] = []
            async for row in client.iterate("entities", page_size=200):
                name = row.get("display_name") or row.get("legal_name") or ""
                if name.strip():
                    firms.append({"name": name, "people": row.get("key_people") or [],
                                  "aliases": row.get("news_aliases") or [],
                                  "watch": row.get("news_watch") is not False})
                if len(firms) >= settings.watchlist_max_entities:
                    break
            return firms
        return _fetch

    # ---- the monitor's three doors to the Register ----------------------------
    async def _monitor_firms(tenant: str) -> list[dict[str, Any]]:
        """The tenant's firms as the monitor needs them: identity for filing, the names
        to search and to match official records against, the people, the group."""
        client = _tenant_client(app, tenant)
        # Promoters and directors named on the desk's leads (contact + designation).
        # A Register that refuses (an older service grant) costs the people, not the pass.
        leads: list[dict[str, Any]] = []
        try:
            async for lead in client.iterate("leads", page_size=200):
                leads.append({k: lead.get(k) for k in ("entity_id", "contact",
                                                        "designation", "city")})
        except RegisterError as exc:
            log.warning("pulse_monitor_leads_unreadable", extra={"tenant": tenant,
                                                                 "error": str(exc)})
        from_leads = mon.lead_people(leads)
        firms: list[dict[str, Any]] = []
        async for row in client.iterate("entities", page_size=200):
            name = (row.get("display_name") or row.get("legal_name") or "").strip()
            if not name:
                continue
            firms.append({"id": str(row["id"]), "name": name,
                          "legal_name": row.get("legal_name") or "",
                          "aliases": row.get("news_aliases") or [],
                          "people": mon.merge_people(row.get("key_people") or [],
                                                     from_leads.get(str(row["id"]), [])),
                          "city": row.get("city") or "", "cin": row.get("cin") or "",
                          # Public identity, for the analyst to tell a namesake.
                          "sector": row.get("sector") or "", "state": row.get("state") or "",
                          "country": row.get("country") or "",
                          "website": row.get("website") or "",
                          "group": row.get("promoter_group_code") or "",
                          # The relationship stage, to order the weekly deep checks
                          # (clients first). Never handed to an agent.
                          "lifecycle": row.get("lifecycle") or "",
                          "watch": row.get("news_watch") is not False})
            if len(firms) >= settings.watchlist_max_entities:
                # Said, not silent: the firms past the limit are not watched at all.
                log.warning("pulse_watchlist_limit", extra={
                    "tenant": tenant, "limit": settings.watchlist_max_entities})
                app.state.watchlist_cut = {tenant: settings.watchlist_max_entities}
                break
        return firms

    async def _file_finding(tenant: str, key: str, row: dict[str, Any]) -> None:
        """One finding into the Register. The Idempotency-Key is the story's identity
        for the firm, so a retry after a timeout is a replay, not a second row."""
        await _tenant_client(app, tenant).create("external-intelligence", row,
                                                 idempotency_key=key)

    async def _monitor_rows(tenant: str) -> list[dict[str, Any]]:
        """Every news story the monitor filed that the desk has not dismissed, and those
        the re-check dismissed — what the daily re-check judges again."""
        client = _tenant_client(app, tenant)
        rows: list[dict[str, Any]] = []
        async for row in client.iterate("external-intelligence", page_size=200,
                                        intel_type="News"):
            p = row.get("payload") or {}
            # Live stories, and those the re-check itself dismissed (it may restore them).
            if p.get("monitor") and (not row.get("is_dismissed") or p.get("recheck")):
                rows.append(row)
        return rows

    async def _update_finding(tenant: str, row: dict[str, Any], data: dict[str, Any]) -> None:
        """One re-check verdict onto its row, at the version read — a row the desk has
        changed since is left to the next day's re-check."""
        await _tenant_client(app, tenant).update(
            "external-intelligence", str(row["id"]), data,
            expected_version=row.get("row_version"))

    async def _stored_findings(tenant: str, dfrom: str, dto: str,
                               ) -> tuple[list[tuple[str, list[dict[str, Any]]]],
                                          dict[str, Any]]:
        """What the monitor filed in the window, for the digest. Rows come newest
        first, so the read stops at the first row filed before the window opened."""
        client = _tenant_client(app, tenant)
        firms = await app.state.monitor.watched(tenant)
        since = datetime.strptime(dfrom, "%Y-%m-%d").replace(tzinfo=UTC) - timedelta(days=1)
        rows: list[dict[str, Any]] = []
        for intel_type in ("News", "Regulatory"):
            async for row in client.iterate("external-intelligence", page_size=200,
                                            intel_type=intel_type):
                created = row.get("created_at")
                if created and datetime.fromisoformat(created) < since:
                    break
                if (row.get("payload") or {}).get("monitor"):
                    rows.append(row)
        return mon.findings_digest(rows, firms, app.state.monitor_store.tenant(tenant),
                                   dfrom, dto, bot_on=bool(settings.bot_key)
                                   and tenant.upper() == settings.bot_tenant.upper())

    def _uses_monitor(schedule: dict) -> bool:
        return settings.monitor_enabled and schedule.get("scope") == "all-firms"

    def _stored_for(schedule: dict):
        if not _uses_monitor(schedule):
            return None
        tenant = str(schedule.get("tenant") or settings.register_tenant)
        return lambda dfrom, dto: _stored_findings(tenant, dfrom, dto)

    def _lead(schedule: dict) -> float:
        # Reading stored findings takes seconds; five minutes covers a slow Register.
        return 300.0 if _uses_monitor(schedule) else sched.lead_seconds(schedule)

    async def _run_one_schedule(schedule: dict, send_at: float | None = None,
                                ) -> tuple[bool, str, int, int]:
        """The scheduler's callback — searches, then emails. Bound here so it closes over
        this app's engine and settings rather than reaching for a global."""
        return await sched.run_schedule(
            schedule,
            search=lambda term, dfrom, dto, **kw: app.state.search.search_detail(
                term, dfrom, dto, **kw),
            send=lambda to, subject, body: send_email(settings.smtp(), to, subject, body),
            digest=digest_page,
            firm_terms=_firm_terms_for(schedule),
            already_sent=app.state.schedules.sent_keys(schedule["id"]),
            on_sent=lambda keys: app.state.schedules.remember_sent(schedule["id"], keys),
            send_at=send_at, stored=_stored_for(schedule))

    @app.get("/v1/news/search", tags=["News Radar"],
             summary="Search the news for a term (Google News + GDELT + Bing, merged)")
    async def news_search(request: Request, q: str = Query(default="", max_length=200),
                          date_from: str = Query(default="", alias="from"),
                          date_to: str = Query(default="", alias="to"),
                          limit: int = Query(default=40, ge=1, le=100),
                          exposure: str = Query(
                              default="",
                              description="'live' when we already have money out to this "
                                          "name — flips good-looking news to a review flag"),
                          x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        term = (q or "").strip()
        if not term:
            return {"articles": []}
        # Polarity depends on our relationship with the firm, and the CALLER is what knows
        # it — the sweep holds the book. Anything other than "live" is a name we are
        # chasing, for which fresh funding really is good news.
        live = (exposure or "").strip().lower() in {"live", "borrower", "true", "1"}
        t0 = time.time()
        try:
            articles, sources = await request.app.state.search.search_detail(
                term, date_from, date_to, limit, live)
        except Exception as exc:  # noqa: BLE001 - a search must fail as a message
            log.exception("pulse_search_failed", extra={"term": term})
            return ORJSONResponse(status_code=502, content={
                "articles": [], "error": f"search failed: {exc}"})
        log.info("pulse_search", extra={"term": term, "count": len(articles),
                                        "seconds": round(time.time() - t0, 1)})
        # `sources` is the difference between "this firm is not in the news" and "this
        # container could not reach the news". Zero articles is a legitimate answer to
        # the first and a fault to be fixed in the second, and only the server knows
        # which happened — so it says, rather than leaving the screen to guess.
        down = [s for s in sources if not s["ok"]]
        body: dict[str, Any] = {"articles": articles, "count": len(articles),
                                "sources": sources}
        if down and not articles:
            body["error"] = ("no news source could be reached — "
                             + "; ".join(f"{s['name']}: {s['error']}" for s in down))
        return body

    @app.post("/v1/news/sweep", tags=["News Radar"],
              summary="Search MANY terms in one request (the all-firms sweep)")
    async def news_sweep(request: Request, payload: SweepIn,
                         x_api_key: str | None = Header(default=None,
                                                        alias="X-API-Key")) -> Any:
        """The sweep, done where the upstreams are.

        Sending one request per firm made the browser the bottleneck: every term waited
        for the one before it, and each paid its own TLS handshakes to the same three
        hosts. Here the terms overlap, share one connection pool, and share the cache
        and coalescing — two firms watching the same promoter cost one fetch.

        One row per term, in the order given, each with its own sources: a term that
        found nothing has to be distinguishable from a term whose sources were down,
        per term, or a sweep of four hundred reports "0 items" and says nothing about
        which half of that is a fault.
        """
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        if (denied := _mirror_refused(settings, "the all-firms search")) is not None:
            return denied
        t0 = time.time()
        try:
            rows = await request.app.state.search.sweep(
                payload.terms, dfrom=payload.date_from, dto=payload.date_to,
                limit=payload.limit, live_terms=set(payload.live_terms),
                strict=payload.strict)
        except Exception as exc:  # noqa: BLE001 - a sweep must fail as a message
            log.exception("pulse_sweep_failed", extra={"terms": len(payload.terms)})
            return ORJSONResponse(status_code=502, content={
                "results": [], "error": f"sweep failed: {exc}"})
        failed = [r for r in rows if r.get("error")]
        body: dict[str, Any] = {
            "results": rows, "terms": len(rows),
            "articles": sum(r["count"] for r in rows),
            "failed_terms": len(failed),
            "seconds": round(time.time() - t0, 1)}
        # EVERY term failing is one fault, not four hundred: say it once, in the words
        # the first term's sources used, so the screen shows a cause and not a tally.
        if failed and len(failed) == len(rows):
            body["error"] = str(failed[0].get("error") or "every term failed")
        return body

    @app.get("/v1/news/diagnostics", tags=["News Radar"],
             summary="Can this container reach the news? (per-source probe)")
    async def news_diagnostics(request: Request,
                               x_api_key: str | None = Header(default=None,
                                                              alias="X-API-Key")) -> Any:
        """Answers the question a search cannot.

        "No articles" reads the same whether the desk picked a quiet company or this
        container has no outbound HTTPS — and on a locked-down host it is always the
        second. That is a firewall rule somebody can add in five minutes once they
        know, and a fortnight of blaming the radar until they do.

        Probes each source with a fixed, always-newsworthy term, bypassing the cache,
        and times them separately.
        """
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        out = await request.app.state.search.probe()
        # EMAIL and the SCHEDULER ride along, because they fail the same silent way: a
        # digest that never arrives and a schedule that never fires look identical to a
        # desk, and both are usually one unset variable. One click, three answers.
        smtp = settings.smtp()
        rows = request.app.state.schedules.all()
        nxt = sorted(float(r.get("next_run") or 0) for r in rows if r.get("active", True))
        # The password is never cleaned automatically (a real one may end in a comma),
        # so when it carries the same stray punctuation as everything around it, the
        # desk sees "authentication failed" for a password they can see is correct.
        mangled = settings.smtp_password_looks_mangled()
        out["email"] = {
            "ok": smtp.ready and not mangled,
            "from": smtp.sender if smtp.ready else "",
            "detail": ("PULSE_SMTP_PASS ends in a comma — almost certainly a stray one "
                       "from the config block, and SMTP will reject it as a wrong "
                       "password. Remove it." if mangled else
                       f"configured — digests send from {smtp.sender}" if smtp.ready
                       else "not configured — set PULSE_SMTP_HOST, PULSE_SMTP_USER and "
                            "PULSE_SMTP_PASS (search and scanning work without it)"),
        }
        out["scheduler"] = {
            "ok": settings.scheduler_enabled,
            "schedules": len(rows),
            "active": sum(1 for r in rows if r.get("active", True)),
            "next_run": (datetime.fromtimestamp(nxt[0], UTC).isoformat()
                         if nxt and nxt[0] else None),
            "detail": ("off — PULSE_SCHEDULER_ENABLED is false, so no digest will fire"
                       if not settings.scheduler_enabled else
                       f"on — {len(rows)} schedule(s) stored"
                       + ("" if smtp.ready else ", but email is not configured so a "
                          "firing schedule cannot deliver")),
        }
        return ORJSONResponse(status_code=200 if out["ok"] else 503, content=out)

    @app.get("/v1/news/config", tags=["News Radar"],
             summary="What the radar can do here (is email configured, is GDELT on)")
    async def news_config(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        smtp = settings.smtp()
        # The sender is shown so a desk can see WHICH address a digest will come from
        # before sending one; the password is never echoed.
        return {"email": smtp.ready, "from": smtp.sender if smtp.ready else "",
                "gdelt": not settings.disable_gdelt, "scheduler": settings.scheduler_enabled,
                # The screen composes a policy sweep from these; publishing them keeps one
                # list of themes rather than a copy per client that drifts.
                "policy_themes": POLICY_THEMES}

    @app.post("/v1/news/email", tags=["News Radar"],
              summary="Search a term and email the digest")
    async def news_email(payload: dict, request: Request,
                         x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        term = (payload.get("q") or "").strip()
        recipients = _recipients(payload.get("recipients"))
        dfrom, dto = payload.get("from", ""), payload.get("to", "")
        articles = await request.app.state.search.search(term, dfrom, dto) if term else []
        subject = payload.get("subject") or f"PRISM news — {term}"
        ok, msg = await asyncio.to_thread(send_email, settings.smtp(), recipients, subject,
                                          digest_html(term, articles, dfrom, dto))
        return ORJSONResponse(status_code=200 if ok else 400,
                              content={"ok": ok, "message": msg, "count": len(articles)})

    @app.post("/v1/news/email-digest", tags=["News Radar"],
              summary="Email a digest the caller already assembled (an all-firms sweep)")
    async def news_email_digest(payload: dict,
                                x_api_key: str | None = Header(default=None,
                                                               alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        recipients = _recipients(payload.get("recipients"))
        adverse_only = bool(payload.get("adverse_only"))
        parts: list[tuple[str, list[dict[str, Any]]]] = []
        total = 0
        for group in payload.get("groups") or []:
            arts = group.get("articles") or []
            if adverse_only:
                arts = [a for a in arts if a.get("severity") in ("UGLY", "BAD")]
            if arts:                      # a firm with nothing to report is left out
                parts.append((group.get("term", ""), arts))
                total += len(arts)
        subject = payload.get("subject") or f"PRISM news digest — {len(parts)} firms"
        body = (digest_page(parts, str(payload.get("from") or ""),
                            str(payload.get("to") or ""), adverse_only=adverse_only)
                if parts else "<p>No news to send.</p>")
        ok, msg = await asyncio.to_thread(send_email, settings.smtp(), recipients,
                                          subject, body)
        return ORJSONResponse(status_code=200 if ok else 400,
                              content={"ok": ok, "message": msg, "firms": len(parts),
                                       "count": total})

    @app.post("/v1/news/email-test", tags=["News Radar"],
              summary="Send a test email, to prove the SMTP setup before relying on it")
    async def news_email_test(payload: dict,
                              x_api_key: str | None = Header(default=None,
                                                             alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        smtp = settings.smtp()
        body = ('<div style="font-family:Segoe UI,Arial,sans-serif">'
                '<h2 style="color:#1B2A4A">PRISM email is working</h2>'
                '<p>This is a test from the PRISM News Radar. Digests and scheduled '
                f'reports will be sent from <b>{smtp.sender or "(unset)"}</b>.</p></div>')
        ok, msg = await asyncio.to_thread(send_email, smtp, _recipients(payload.get("recipients")),
                                          "PRISM — test email", body)
        return ORJSONResponse(status_code=200 if ok else 400,
                              content={"ok": ok, "message": msg, "from": smtp.sender})

    @app.get("/v1/news/schedules", tags=["News Radar"],
             summary="The recurring digests on file for this tenant")
    async def list_schedules(request: Request, tenant: str = Depends(tenant_of),
                             x_api_key: str | None = Header(default=None,
                                                            alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        writable, why = request.app.state.schedules.probe()
        return {"schedules": request.app.state.schedules.all(tenant),
                "smtp": settings.smtp().ready,
                "store_ok": writable, "store_error": why}

    @app.post("/v1/news/schedules", tags=["News Radar"],
              summary="Create a recurring digest (daily or weekly)")
    async def create_schedule(payload: dict, request: Request,
                              tenant: str = Depends(tenant_of),
                              x_api_key: str | None = Header(default=None,
                                                             alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        if (denied := _mirror_refused(settings, "a digest schedule")) is not None:
            return denied
        recipients = _recipients(payload.get("recipients"))
        term = (payload.get("q") or "").strip()
        all_firms = (payload.get("scope") or "").strip() == "all-firms"
        # All-firms schedules read the register at send time, so typed terms are
        # optional there; a plain term schedule with no terms would search nothing.
        if (not term and not all_firms) or not recipients:
            return ORJSONResponse(status_code=400, content={
                "ok": False,
                "message": "Need a search term and at least one recipient."})
        cadence = "weekly" if payload.get("cadence") == "weekly" else "daily"
        hour = max(0, min(23, int(payload.get("hour", 8) or 0)))
        weekday = max(0, min(6, int(payload.get("weekday", 0) or 0)))
        schedule = {
            "id": "S" + str(int(time.time() * 1000)), "tenant": tenant, "q": term,
            "recipients": recipients, "cadence": cadence, "weekday": weekday, "hour": hour,
            "window_days": max(1, min(90, int(payload.get("window_days", 7) or 7))),
            "subject": (payload.get("subject") or "").strip(),
            "adverse_only": bool(payload.get("adverse_only")),
            # Off only when the desk asks for every matching story, repeats included.
            "only_new": payload.get("only_new", True) is not False,
            "scope": (payload.get("scope") or "").strip(), "active": True, "last_run": 0,
            "next_run": sched.next_run(cadence, hour, weekday)}
        try:
            request.app.state.schedules.add(schedule)
        except sched.ScheduleStoreError as exc:
            return ORJSONResponse(status_code=500,
                                  content={"ok": False, "message": str(exc)})
        log.info("pulse_schedule_created", extra={"id": schedule["id"], "tenant": tenant,
                                                  "cadence": cadence, "hour": hour,
                                                  "recipients": len(recipients)})
        return {"ok": True, "schedule": schedule}

    @app.post("/v1/news/schedules/update", tags=["News Radar"],
              summary="Edit a recurring digest in place (recipients, cadence, hour, …)")
    async def update_schedule(payload: dict, request: Request,
                              tenant: str = Depends(tenant_of),
                              x_api_key: str | None = Header(default=None,
                                                             alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        if (denied := _mirror_refused(settings, "a digest schedule")) is not None:
            return denied
        sid = str(payload.get("id") or "")
        current = request.app.state.schedules.get(sid, tenant)
        if current is None:
            return ORJSONResponse(status_code=404,
                                  content={"ok": False, "message": "No such schedule."})
        recipients = _recipients(payload.get("recipients"))
        term = (payload.get("q") or "").strip()
        all_firms = (payload.get("scope") or "").strip() == "all-firms"
        if (not term and not all_firms) or not recipients:
            return ORJSONResponse(status_code=400, content={
                "ok": False,
                "message": "Need a search term and at least one recipient."})
        cadence = "weekly" if payload.get("cadence") == "weekly" else "daily"
        hour = max(0, min(23, int(payload.get("hour", 8) or 0)))
        weekday = max(0, min(6, int(payload.get("weekday", 0) or 0)))
        fields = {
            "q": term, "recipients": recipients, "cadence": cadence,
            "weekday": weekday, "hour": hour,
            "window_days": max(1, min(90, int(payload.get("window_days", 7) or 7))),
            "subject": (payload.get("subject") or "").strip(),
            "adverse_only": bool(payload.get("adverse_only")),
            "only_new": payload.get("only_new", current.get("only_new", True)) is not False,
            "scope": (payload.get("scope") or "").strip(),
        }
        # The slot moves with the edit; identity and run history stay put.
        if (cadence, hour, weekday) != (current.get("cadence"), current.get("hour"),
                                        current.get("weekday")):
            fields["next_run"] = sched.next_run(cadence, hour, weekday)
        try:
            updated = request.app.state.schedules.update(sid, tenant, fields)
        except sched.ScheduleStoreError as exc:
            return ORJSONResponse(status_code=500,
                                  content={"ok": False, "message": str(exc)})
        log.info("pulse_schedule_updated", extra={"id": sid, "tenant": tenant,
                                                  "cadence": cadence, "hour": hour,
                                                  "recipients": len(recipients)})
        return {"ok": True, "schedule": updated}

    @app.post("/v1/news/schedules/delete", tags=["News Radar"],
              summary="Delete a recurring digest")
    async def delete_schedule(payload: dict, request: Request,
                              tenant: str = Depends(tenant_of),
                              x_api_key: str | None = Header(default=None,
                                                             alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        try:
            removed = request.app.state.schedules.remove(str(payload.get("id") or ""),
                                                         tenant)
        except sched.ScheduleStoreError as exc:
            return ORJSONResponse(status_code=500,
                                  content={"ok": False, "message": str(exc)})
        return {"ok": removed}

    @app.post("/v1/news/schedules/run", tags=["News Radar"],
              summary="Run a schedule now (send its digest immediately)")
    async def run_schedule_now(payload: dict, request: Request,
                               tenant: str = Depends(tenant_of),
                               x_api_key: str | None = Header(default=None,
                                                              alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        if (denied := _mirror_refused(settings, "a digest schedule")) is not None:
            return denied
        schedule = request.app.state.schedules.get(str(payload.get("id") or ""), tenant)
        if schedule is None:
            return ORJSONResponse(status_code=404,
                                  content={"ok": False, "message": "No such schedule."})
        # IN THE BACKGROUND. An all-firms digest paced to what Google tolerates takes
        # ~20 minutes; held inside the request it met the edge's 65 s limit first. The
        # run is started and the answer is immediate; the outcome lands in the
        # schedule's history ("Last run"), exactly like a scheduled run's.
        store = request.app.state.schedules
        running: set[str] = request.app.state.running_schedules
        sid = schedule["id"]
        if sid in running:
            return ORJSONResponse(status_code=409, content={
                "ok": False, "message": "Already running — its result will appear "
                                       "under Last run."})

        async def job() -> None:
            try:
                ok, msg, firms, items = await sched.run_schedule(
                    schedule,
                    search=lambda term, dfrom, dto, **kw: app.state.search.search_detail(
                        term, dfrom, dto, **kw),
                    send=lambda to, subject, body: send_email(settings.smtp(), to,
                                                              subject, body),
                    digest=digest_page,
                    firm_terms=_firm_terms_for(schedule),
                    already_sent=store.sent_keys(sid),
                    on_sent=lambda keys: store.remember_sent(sid, keys),
                    stored=_stored_for(schedule))
                store.record_run(sid, ok=ok, note=f"run now: {msg}", firms=firms,
                                 items=items, seconds=schedule.pop("_search_seconds", None))
            except Exception as exc:  # noqa: BLE001 - recorded, never raised into the loop
                log.exception("pulse_schedule_run_now_failed", extra={"id": sid})
                store.record_run(sid, ok=False, note=f"run now crashed: {exc}")
            finally:
                running.discard(sid)

        running.add(sid)
        task = asyncio.create_task(job())
        request.app.state.background_runs.add(task)
        task.add_done_callback(request.app.state.background_runs.discard)
        minutes = max(1, round(_lead(schedule) / 60))
        return ORJSONResponse(status_code=202, content={
            "ok": True, "started": True,
            "message": f"Running in the background (about {minutes} min); the result "
                       "will appear under Last run."})

    # ================= News Radar: the monitor =================
    @app.get("/v1/news/monitor", tags=["News Radar"],
             summary="The monitor's coverage: firms searched, gaps, official sources")
    async def monitor_status(request: Request, tenant: str = Depends(tenant_of),
                             x_api_key: str | None = Header(default=None,
                                                            alias="X-API-Key")) -> Any:
        """What the screen shows above the findings: how much of the book has been
        searched recently, which firms have not (and why), when the next hourly batch
        is, whether a full pass is running and how far it has got, and the official
        sources' last read. Names and counts only — the findings themselves are read
        from the Register as the signed-in user."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        writable, why = request.app.state.monitor_store.probe()
        return {**request.app.state.monitor.status(tenant),
                "store_ok": writable, "store_error": why, "mirror": _mirror_info(settings),
                # Set when the book outgrew PULSE_WATCHLIST_MAX_ENTITIES: firms past it
                # are not watched, and the screen says so.
                "watch_limit": getattr(request.app.state, "watchlist_cut", {}).get(tenant)}

    @app.get("/v1/news/live", tags=["News Radar"],
             summary="The live channel: feeds read, what was caught and how early")
    async def live_status(request: Request, tenant: str = Depends(tenant_of),
                          x_api_key: str | None = Header(default=None,
                                                         alias="X-API-Key")) -> Any:
        """Each feed's last read (failed ones named, with the reason), the last cycle's
        counts, today's totals and the last stories caught — firm names and public
        headlines only; the findings themselves are read from the Register as the
        signed-in user."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        return {**request.app.state.live.status(tenant), "mirror": _mirror_info(settings)}

    @app.post("/v1/news/monitor/recheck", tags=["News Radar"],
              summary="Judge every filed story again by today's rules (namesakes dismissed)")
    async def monitor_recheck(request: Request, tenant: str = Depends(tenant_of),
                              x_api_key: str | None = Header(default=None,
                                                             alias="X-API-Key")) -> Any:
        """Runs once a day on its own, before the night's first batch; this asks for it
        now. A story no longer about its firm is dismissed and a changed colour
        re-graded, each with the reason in its payload. Answers the counts."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        if (denied := _mirror_refused(settings, "judging the filed stories again")) is not None:
            return denied
        return {"ok": True, **await request.app.state.monitor.recheck(tenant)}

    @app.post("/v1/news/monitor/scan", tags=["News Radar"],
              summary="Scan all firms now (background), or one firm (waits up to 50 s)")
    async def monitor_scan(payload: dict, request: Request,
                           tenant: str = Depends(tenant_of),
                           x_api_key: str | None = Header(default=None,
                                                          alias="X-API-Key")) -> Any:
        """``{"scope": "all", "history": bool}`` starts a full pass in the background
        (409 while one runs); its progress is GET /v1/news/monitor. ``history`` searches
        every firm 12 months back and pages through IBBI's announcements.
        ``{"scope": "official"}`` checks every firm against the official records'
        history only (minutes, no Google). ``{"scope": "firm", "entity_id": …}``
        searches one firm and answers within 50 s, or says it is still going; with
        ``"deep": true`` the analyst also searches for the firm itself (a minute or
        two, and about 20 cents — refused plainly when no analyst is set up; the answer's
        ``search_desk`` says what that search came to, or why it did not run)."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        if (denied := _mirror_refused(settings, "the monitor's search")) is not None:
            return denied
        monitor: mon.Monitor = request.app.state.monitor
        if payload.get("scope") == "official":
            if not monitor.start(tenant, full=False, official_only=True):
                return ORJSONResponse(status_code=409, content={
                    "ok": False, "message": "A scan is already running."})
            return ORJSONResponse(status_code=202, content={
                "ok": True, "started": True,
                "message": "Checking every firm against the official records' history "
                           "(IBBI, SEBI) — a few minutes, no news search."})
        if (payload.get("scope") or "all") == "firm":
            entity_id = str(payload.get("entity_id") or "")
            deep = bool(payload.get("deep"))
            if deep and monitor.analyst is None:
                return ORJSONResponse(status_code=400, content={
                    "ok": False, "message": "The analyst is not set up on this server "
                                            "(no key), so it cannot search for a firm."})
            task = asyncio.create_task(monitor.scan_firm(tenant, entity_id, deep=True)
                                       if deep else monitor.scan_firm(tenant, entity_id))
            request.app.state.background_runs.add(task)
            task.add_done_callback(request.app.state.background_runs.discard)
            try:
                filed = await asyncio.wait_for(asyncio.shield(task), timeout=50)
            except TimeoutError:
                return ORJSONResponse(status_code=202, content={
                    "ok": True, "done": False,
                    "message": "Still searching (Google is paced) — the findings will "
                               "appear when it finishes."})
            if filed is None:
                return ORJSONResponse(status_code=404, content={
                    "ok": False, "message": "Not a watched firm of this tenant."})
            answer: dict[str, Any] = {"ok": True, "done": True, "filed": filed}
            if deep:
                # What the analyst's own search came to — or why it did not run (its
                # share of the day's budget spent, the provider down).
                answer["search_desk"] = monitor.search_desk_note(tenant, entity_id)
            return answer
        if not monitor.start(tenant, full=True, history=bool(payload.get("history"))):
            return ORJSONResponse(status_code=409, content={
                "ok": False, "message": "A scan is already running — its progress is "
                                        "shown above the findings."})
        return ORJSONResponse(status_code=202, content={
            "ok": True, "started": True,
            "message": "Scanning every firm in the background, paced to what Google "
                       "allows; findings appear as they are filed."})

    # ------------------------------------------------------------------ the Grok app's task
    @app.get("/v1/news/grok-task", tags=["News Radar"],
             summary="The prompt for the Grok app's daily scheduled sweep (one part of the book)")
    async def grok_task(request: Request, part: int = 1, size: int = grokmail.PART_SIZE,
                        days: int = 2, tenant: str = Depends(tenant_of),
                        x_api_key: str | None = Header(default=None, alias="X-API-Key"),
                        ) -> Any:
        """Paste it into a scheduled task in the Grok app (daily, results by e-mail to a
        connected mailbox). It names the whole book, so Admin or Management only. It holds
        public facts only: names, sector, place, CIN, website, promoters — the same the
        analyst sends. ``days=30`` for a first sweep, then 2."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        _, roles = _caller(request)
        if not _oversees(roles):
            return ORJSONResponse(status_code=403, content={"error": {
                "type": "forbidden", "title": "Forbidden",
                "detail": "The sweep's prompt names every watched firm: Admin or "
                          "Management only."}})
        firms = await request.app.state.monitor.watched(tenant)
        if not firms:
            return ORJSONResponse(status_code=404, content={"error": {
                "type": "not_found", "title": "Not Found",
                "detail": "No watched firm in this tenant."}})
        text, parts = grokmail.task_prompt(
            firms, part=part, size=min(max(5, size), 60), days=min(max(1, days), 30))
        return PlainTextResponse(text, headers={"X-Parts": str(parts)})

    # ------------------------------------------------------------------ the outside agent
    # Keys of a findings answer kept out of its log line: ``links`` is bulky, and
    # ``message`` is a name the logging module reserves (it raises, failing the request).
    unlogged = frozenset({"links", "message", "missing"})

    def _bot_denied(key: str | None) -> ORJSONResponse | None:
        """The Bot's own door. Off (404, the path is not advertised) without a long
        enough secret; 401 for a wrong one, compared in constant time. The gateway lets
        these paths through with no user sign-in; this check is the whole gate."""
        secret = settings.bot_key.strip()
        if len(secret) < 32:
            return ORJSONResponse(status_code=404, content={"error": {
                "type": "not_found", "title": "Not Found", "detail": "Not Found"}})
        given = (key or "").strip()
        # A network proxy that injects the key (Claude's cloud environments) may put
        # "Bearer " in front of it; the key itself is what is checked.
        if given[:7].lower() == "bearer ":
            given = given[7:].strip()
        if not given or not hmac.compare_digest(given, secret):
            # Why, without the value: an operator fixing a proxy needs to know whether
            # the length is wrong or only the characters.
            log.warning("pulse_bot_refused", extra={
                "has_key": bool(key), "key_len": len(given), "want_len": len(secret),
                "had_bearer": (key or "").strip()[:7].lower() == "bearer "})
            return ORJSONResponse(status_code=401, content={"error": {
                "type": "unauthorized", "title": "Unauthorized",
                "detail": "Missing or invalid X-Bot-Key."}})
        # Checked after the key, so the door says nothing about this box to a stranger.
        return _mirror_refused(settings, "the search agents' work (send it to that box)")

    def _bot_cfg() -> tuple[int, int]:
        cfg = settings.analyst_config()
        return cfg.first_sweep_days, cfg.discover_window_days

    @app.get("/v1/news/bot/skill", tags=["News Radar"], include_in_schema=False)
    async def bot_skill(x_bot_key: str | None = Header(default=None, alias="X-Bot-Key"),
                        x_bot_agent: str | None = Header(default=None, alias="X-Bot-Agent"),
                        ) -> Any:
        """The search agent's instructions — the analyst's rules and the run contract,
        served from the code so the Bot's method never drifts from PULSE's."""
        if (denied := _bot_denied(x_bot_key)) is not None:
            return denied
        base = settings.bot_base_url.rstrip("/") or "<PRISM address>/pulse/v1/news/bot"
        return PlainTextResponse(bot.instructions(base, x_bot_agent))

    @app.get("/v1/news/bot/sweep", tags=["News Radar"], include_in_schema=False)
    async def bot_sweep(request: Request,
                        x_bot_key: str | None = Header(default=None, alias="X-Bot-Key"),
                        x_bot_agent: str | None = Header(default=None, alias="X-Bot-Agent"),
                        ) -> Any:
        """Whether the agent has a sweep open, and how far it is. A scheduled batch asks
        this first and stops at once when there is none, so a schedule that fires every
        hour costs nothing once the sweep is done — and one refused for the agent's usage
        limit is simply taken up by the next."""
        if (denied := _bot_denied(x_bot_key)) is not None:
            return denied
        sw = request.app.state.monitor.sweeps(settings.bot_tenant).get(
            bot.agent_key(x_bot_agent) or "")
        if not sw or not sw.get("open"):
            return {"open": False, "deep": bool(sw and sw.get("deep")),
                    "covered": int((sw or {}).get("covered") or 0),
                    "total": int((sw or {}).get("total") or 0), "left": 0}
        total, covered = int(sw.get("total") or 0), int(sw.get("covered") or 0)
        return {"open": True, "deep": bool(sw.get("deep")), "days": sw.get("days"),
                "covered": covered, "total": total, "left": max(0, total - covered),
                "short": len(sw.get("short") or [])}

    @app.get("/v1/news/bot/worklist", tags=["News Radar"], include_in_schema=False)
    async def bot_worklist(request: Request, limit: int = 10,
                           x_bot_key: str | None = Header(default=None, alias="X-Bot-Key"),
                           x_bot_agent: str | None = Header(default=None,
                                                            alias="X-Bot-Agent"),
                           ) -> Any:
        """Tonight's next firms for the agent: public identity, the window to search,
        the events already known. Empty when everything due today is done."""
        if (denied := _bot_denied(x_bot_key)) is not None:
            return denied
        sweep, least = _bot_cfg()
        firms = await request.app.state.monitor.bot_worklist(
            settings.bot_tenant, max(1, min(int(limit), 25)), first_sweep_days=sweep,
            least_days=least, lease_s=settings.bot_lease_minutes * 60,
            per_night=settings.bot_firms_per_night, agent=bot.agent_key(x_bot_agent))
        log.info("pulse_bot_worklist", extra={"firms": len(firms)})
        return _worklist_answer(request, firms, bot.agent_key(x_bot_agent))

    @app.post("/v1/news/bot/findings", tags=["News Radar"], include_in_schema=False)
    async def bot_findings(payload: dict, request: Request,
                           x_bot_key: str | None = Header(default=None, alias="X-Bot-Key"),
                           x_bot_agent: str | None = Header(default=None,
                                                            alias="X-Bot-Agent"),
                           ) -> Any:
        """The agent's report for one firm. PULSE opens every link itself; what it
        cannot confirm is held for a person, saying why. Answers what was filed.
        ``"only_file": true`` files stories from another report without counting the firm
        as searched."""
        if (denied := _bot_denied(x_bot_key)) is not None:
            return denied
        entity_id = str(payload.get("firm") or "")
        out = await request.app.state.monitor.bot_findings(
            settings.bot_tenant, entity_id, payload, await request.app.state.search.http(),
            source=bot.agent_source(x_bot_agent), agent=bot.agent_key(x_bot_agent),
            only_file=payload.get("only_file") is True)
        if out is None:
            return ORJSONResponse(status_code=404, content={
                "ok": False, "message": "Not a watched firm — take firms from the worklist."})
        log.info("pulse_bot_findings", extra={"entity": entity_id, **{
            k: v for k, v in out.items() if k not in unlogged}})
        return {"ok": True, **out}

    @app.get("/v1/news/bot/reading", tags=["News Radar"], include_in_schema=False)
    async def bot_reading(request: Request, limit: int = 10, days: int = 7,
                          x_bot_key: str | None = Header(default=None, alias="X-Bot-Key"),
                          x_bot_agent: str | None = Header(default=None,
                                                           alias="X-Bot-Agent"),
                          ) -> Any:
        """Stories PULSE filed unread, for the agent to read: adverse first."""
        if (denied := _bot_denied(x_bot_key)) is not None:
            return denied
        stories = await request.app.state.monitor.reading_queue(
            settings.bot_tenant, bot.agent_key(x_bot_agent), limit, days=days)
        log.info("pulse_bot_reading", extra={"stories": len(stories)})
        return _reading_answer(stories)

    @app.post("/v1/news/bot/readings", tags=["News Radar"], include_in_schema=False)
    async def bot_readings(payload: dict, request: Request,
                           x_bot_key: str | None = Header(default=None, alias="X-Bot-Key"),
                           x_bot_agent: str | None = Header(default=None,
                                                            alias="X-Bot-Agent"),
                           ) -> Any:
        """The agent's verdicts on stories from the reading queue, applied to their rows."""
        if (denied := _bot_denied(x_bot_key)) is not None:
            return denied
        readings, problem_ = _readings_of(payload)
        if problem_:
            return ORJSONResponse(status_code=400, content={"ok": False, "message": problem_})
        out = await request.app.state.monitor.file_readings(
            settings.bot_tenant, bot.agent_key(x_bot_agent), readings,
            await request.app.state.search.http())
        return {"ok": True, **out}

    def _reading_answer(stories: list[dict[str, Any]]) -> dict[str, Any]:
        if stories:
            return {"stories": stories, "done": False}
        return {"stories": [], "done": True,
                "reason": "Every story filed in the window has been read. Stop reading."}

    def _readings_of(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
        given = payload.get("readings")
        readings = [r for r in given if isinstance(r, dict)] if isinstance(given, list) else []
        if not readings:
            return [], "Send readings: one per story read, each with its \"story\" id."
        if len(readings) > rd.READ_MAX:
            return [], f"At most {rd.READ_MAX} readings a call; send the rest in another."
        return readings, ""

    # The same three steps as an MCP server: a Grok Bot "custom connector" (Remote HTTPS,
    # header X-Bot-Key) calls these from the connector service, so a seat without the
    # Bot's cloud computer can still work the book. Stateless: one JSON answer a POST.
    def _worklist_answer(request: Request, firms: list[dict[str, Any]],
                         agent: str) -> dict[str, Any]:
        """The worklist, and when it is empty, why — so the agent stops, and does not
        keep asking (each ask spends the seat's weekly usage)."""
        if firms:
            return {"firms": firms, "done": False}
        monitor = request.app.state.monitor
        night = monitor.bot_night(settings.bot_tenant)
        last = (monitor.agent_runs(settings.bot_tenant, limit=60) or [])
        run = next((r for r in last if r["agent"] == agent), None)
        if run is not None and run.get("ended") == "cap":
            why = (f"This run's limit of {run['cap']} firms is reached; the rest are "
                   "searched on the next run. Stop now.")
        elif night.get("capped"):
            why = (f"Tonight's allowance of {night['capped']} firms is used; the rest are "
                   "searched on the next nights. Stop now.")
        else:
            why = "Every firm due today has been searched. Stop now."
        return {"firms": [], "done": True, "reason": why}

    async def _mcp_tool(request: Request, name: str, args: dict[str, Any]) -> dict[str, Any]:
        monitor = request.app.state.monitor
        source = bot.agent_source(request.headers.get("X-Bot-Agent"))
        agent = bot.agent_key(request.headers.get("X-Bot-Agent"))
        if name == "get_sweep_instructions":
            return {"instructions": newsmcp.instructions(agent)}
        if name == "get_next_firms":
            sweep, least = _bot_cfg()
            try:
                limit = max(1, min(int(args.get("limit") or 10), 25))
            except (TypeError, ValueError):
                limit = 5
            firms = await monitor.bot_worklist(
                settings.bot_tenant, limit, first_sweep_days=sweep, least_days=least,
                lease_s=settings.bot_lease_minutes * 60,
                per_night=settings.bot_firms_per_night, agent=agent)
            log.info("pulse_bot_worklist", extra={"firms": len(firms), "via": "mcp"})
            return _worklist_answer(request, firms, agent)
        if name == "file_findings_batch":
            given = args.get("reports")
            reports = [r for r in given if isinstance(r, dict)] if isinstance(
                given, list) else []
            if not reports:
                raise newsmcp.ToolError("Send reports: one per firm searched.")
            if len(reports) > newsmcp.BATCH_MAX:
                raise newsmcp.ToolError(f"At most {newsmcp.BATCH_MAX} reports a call; "
                                        "send the rest in another call.")
            client = await request.app.state.search.http()
            results: list[dict[str, Any]] = []
            for r in reports:
                rid = str(r.get("firm") or "")
                one = await monitor.bot_findings(settings.bot_tenant, rid, r, client,
                                                 source=source, agent=agent)
                if one is None:
                    results.append({"firm": rid, "ok": False, "error":
                                    "Not a watched firm: take firms from get_next_firms."})
                    continue
                log.info("pulse_bot_findings", extra={"entity": rid, "via": "mcp-batch", **{
                    k: v for k, v in one.items() if k not in unlogged}})
                results.append({"firm": rid, "ok": True, **one})
            return {"ok": all(x["ok"] for x in results), "results": results,
                    "filed": sum(int(x.get("filed") or 0) for x in results)}
        if name == "get_stories_to_read":
            try:
                limit = max(1, min(int(args.get("limit") or 10), rd.READ_MAX))
                days = int(args.get("days") or rd.READ_DAYS)
            except (TypeError, ValueError):
                limit, days = 10, rd.READ_DAYS
            stories = await monitor.reading_queue(settings.bot_tenant, agent, limit,
                                                  days=days)
            log.info("pulse_bot_reading", extra={"stories": len(stories), "via": "mcp"})
            return _reading_answer(stories)
        if name == "file_readings":
            readings, problem_ = _readings_of(args)
            if problem_:
                raise newsmcp.ToolError(problem_)
            return {"ok": True, **await monitor.file_readings(
                settings.bot_tenant, agent, readings, await request.app.state.search.http())}
        entity_id = str(args.get("firm") or "")
        out = await monitor.bot_findings(settings.bot_tenant, entity_id, args,
                                         await request.app.state.search.http(),
                                         source=source, agent=agent)
        if out is None:
            raise newsmcp.ToolError("Not a watched firm: take firms from get_next_firms.")
        log.info("pulse_bot_findings", extra={"entity": entity_id, "via": "mcp", **{
            k: v for k, v in out.items() if k not in unlogged}})
        return {"ok": True, **out}

    # ------------------------------------------- one firm's digital presence, on request
    def _research_denied(request: Request, key: str | None) -> ORJSONResponse | None:
        """For the orchestrator only: a run costs part of the Claude plan, so research is
        started by a CAM or an IRG report, never from a signed-in browser."""
        if (denied := _require_api_key(settings, key)) is not None:
            return denied
        if request.headers.get("X-User-Email") or request.headers.get("X-Internal-Context"):
            return ORJSONResponse(status_code=403, content={
                "ok": False, "message": "Research is started by a CAM or an IRG report."})
        return None

    @app.post("/v1/research/requests", tags=["News Radar"], include_in_schema=False)
    async def research_ask(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                           x_api_key: str | None = Header(default=None,
                                                          alias="X-API-Key")) -> Any:
        """One firm's digital presence for a report being written: the recent dossier, the
        run in progress, or a new run. ``{"entity_id", "name", …, "max_age_days"}``."""
        if (denied := _research_denied(request, x_api_key)) is not None:
            return denied
        if len(settings.bot_key.strip()) < 32 and not settings.mirror_of.strip():
            return ORJSONResponse(status_code=503, content={
                "ok": False, "message": "The research agent's door is off (PULSE_BOT_KEY)."})
        if tenant.upper() != settings.bot_tenant.upper():
            return ORJSONResponse(status_code=403, content={
                "ok": False, "message": "The search agents work for another tenant."})
        eid = str(payload.get("entity_id") or "").strip()
        if not eid or not str(payload.get("name") or payload.get("legal_name") or "").strip():
            return ORJSONResponse(status_code=422, content={
                "ok": False, "message": "Send entity_id and the firm's name."})
        try:
            age = max(0, min(int(payload.get("max_age_days", 14)), 90))
        except (TypeError, ValueError):
            age = 14
        client = await request.app.state.search.http()

        async def start(text: str) -> None:
            if settings.mirror_of.strip():
                # A copy answers with the dossier its source already made (it came over
                # with the copy); it never starts a run of its own, and says so.
                raise RuntimeError(f"research runs on {settings.mirror_of.strip()}, and this "
                                   "PRISM is a copy of it: a dossier made there arrives "
                                   "here with the next copy")
            await agentrun.start(client, settings.claude_research_fire_url,
                                 settings.claude_research_fire_token, text,
                                 "PULSE_CLAUDE_RESEARCH_FIRE")

        # Read without opening a record: a firm the news watch does not follow stays out of it.
        known = request.app.state.monitor_store.tenant(settings.bot_tenant)["firms"].get(eid)
        card = (known or {}).get("card")
        out = await request.app.state.presence.ask(
            settings.bot_tenant, {**payload, "entity_id": eid}, card, max_age_days=age,
            per_day=settings.claude_research_per_day, start=start)
        log.info("pulse_research_asked", extra={"entity": eid, "state": out["state"],
                                                "started": out["started"], "why": out["why"]})
        return out

    @app.get("/v1/research/requests/{rid}", tags=["News Radar"], include_in_schema=False)
    async def research_view(rid: str, request: Request, tenant: str = Depends(tenant_of),
                            x_api_key: str | None = Header(default=None,
                                                           alias="X-API-Key")) -> Any:
        if (denied := _research_denied(request, x_api_key)) is not None:
            return denied
        out = (request.app.state.presence.view(rid, settings.bot_tenant)
               if tenant.upper() == settings.bot_tenant.upper() else None)
        return out or ORJSONResponse(status_code=404, content={
            "ok": False, "message": "No such research request."})

    @app.get("/v1/news/bot/research/skill", tags=["News Radar"], include_in_schema=False)
    async def bot_research_skill(x_bot_key: str | None = Header(
            default=None, alias="X-Bot-Key")) -> Any:
        if (denied := _bot_denied(x_bot_key)) is not None:
            return denied
        base = settings.bot_base_url.rstrip("/") or "<PRISM address>/pulse/v1/news/bot"
        return PlainTextResponse(presence.instructions(base))

    @app.get("/v1/news/bot/research/next", tags=["News Radar"], include_in_schema=False)
    async def bot_research_next(request: Request,
                                rid: str = Query(default="", alias="request"),
                                x_bot_key: str | None = Header(
                                    default=None, alias="X-Bot-Key")) -> Any:
        """The firm a report is waiting on: its public identity and what to look for."""
        if (denied := _bot_denied(x_bot_key)) is not None:
            return denied
        row = request.app.state.presence.take(settings.bot_tenant, rid.strip())
        if row is None:
            return {"done": True, "reason": "No research request is waiting. Stop now."}
        log.info("pulse_research_taken", extra={"request": row["request"]})
        return {"done": False, **row}

    @app.post("/v1/news/bot/research/findings", tags=["News Radar"], include_in_schema=False)
    async def bot_research_findings(payload: dict, request: Request,
                                    x_bot_key: str | None = Header(
                                        default=None, alias="X-Bot-Key")) -> Any:
        """Part of a dossier. PULSE opens every page and says what it could confirm."""
        if (denied := _bot_denied(x_bot_key)) is not None:
            return denied
        out = await request.app.state.presence.report(
            settings.bot_tenant, payload, await request.app.state.search.http())
        if out is None:
            return ORJSONResponse(status_code=404, content={
                "ok": False, "message": "Not a request being worked: it is finished, has "
                                        "lapsed, or was never handed out. Stop now."})
        log.info("pulse_research_findings", extra={
            "request": str(payload.get("request"))[:40], "kept": out["kept"],
            "total": out["total"], "refused": len(out["refused"]), "finished": out["done"]})
        return {"ok": True, **out}

    # ------------------------------------------------------- the agents, from the screen
    @app.get("/v1/news/agents", tags=["News Radar"],
             summary="The search agents' runs, and whether Claude can be started here")
    async def agents_status(request: Request, tenant: str = Depends(tenant_of),
                            x_api_key: str | None = Header(default=None,
                                                           alias="X-API-Key")) -> Any:
        """Every agent run newest first — firms, the searches and pages the agent says
        it used, minutes, and what was filed — and whether the Run button works.
        Claude's service gives no token count per run; the answer says so rather than
        showing a number it does not have."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        ok, why = agentrun.ready(settings.claude_fire_url, settings.claude_fire_token)
        mine = tenant.upper() == settings.bot_tenant.upper()
        copy = _mirror_info(settings)
        if copy is not None:
            ok, why = False, f"This PRISM is a copy of {copy['of']}; the agents run there."
        return {"mirror": copy,
                "claude": {"can_start": ok and mine, "why": why if mine else
                           "The search agents work for another tenant.",
                           "firms_per_run": settings.claude_run_firms},
                "runs": request.app.state.monitor.agent_runs(tenant) if mine else [],
                "sweeps": request.app.state.monitor.sweeps(tenant) if mine else {},
                "tokens": ("Claude does not report tokens per run. Plan usage: "
                           "https://claude.ai/settings/usage")}

    @app.post("/v1/news/agents/claude/run", tags=["News Radar"],
              summary="Start the Claude search agent now (Admin or Management)")
    async def agents_claude_run(payload: dict, request: Request,
                                tenant: str = Depends(tenant_of),
                                x_api_key: str | None = Header(default=None,
                                                               alias="X-API-Key")) -> Any:
        """``{"firms": n}`` (optional, at most the server's limit). Refused while a
        Claude run is working, so a second press cannot double the spend."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        if (denied := _mirror_refused(settings, "a search agent's run")) is not None:
            return denied
        email, roles = _caller(request)
        if not _oversees(roles):
            return ORJSONResponse(status_code=403, content={
                "ok": False, "message": "Admin or Management only."})
        if tenant.upper() != settings.bot_tenant.upper():
            return ORJSONResponse(status_code=403, content={
                "ok": False, "message": "The search agents work for another tenant."})
        ok, why = agentrun.ready(settings.claude_fire_url, settings.claude_fire_token)
        if not ok:
            return ORJSONResponse(status_code=503, content={"ok": False, "message": why})
        monitor: mon.Monitor = request.app.state.monitor
        live = monitor.agent_run(tenant, "claude", open_one=False)
        if live is not None:
            return ORJSONResponse(status_code=409, content={
                "ok": False, "message": "A Claude run is already working "
                f"({live['reported']} firms reported so far).", "run": live})
        try:
            cap = int(payload.get("firms") or settings.claude_run_firms)
        except (TypeError, ValueError):
            cap = settings.claude_run_firms
        cap = max(1, min(cap, settings.claude_run_firms))
        try:
            started = await agentrun.fire(await request.app.state.search.http(),
                                          settings.claude_fire_url,
                                          settings.claude_fire_token, cap)
        except agentrun.FireError as exc:
            log.warning("pulse_claude_run_refused", extra={"why": str(exc)})
            return ORJSONResponse(status_code=502, content={"ok": False,
                                                            "message": str(exc)})
        run = monitor.start_agent_run(tenant, "claude", by=email or "screen", cap=cap,
                                      session_url=started["session_url"])
        log.info("pulse_claude_run_started", extra={"cap": cap})
        return ORJSONResponse(status_code=202, content={
            "ok": True, "run": run,
            "message": f"Claude is starting: up to {cap} firms. It shows here as it "
                       "reports."})

    @app.post("/v1/news/agents/{agent}/sweep", tags=["News Radar"],
              summary="Sweep every firm again over the last N days (Admin or Management)")
    async def agents_sweep(agent: str, payload: dict, request: Request,
                           tenant: str = Depends(tenant_of),
                           x_api_key: str | None = Header(default=None,
                                                          alias="X-API-Key")) -> Any:
        """``{"days": n, "deep": bool}`` (default 30, at most 90). Every watched firm is
        handed to the agent once more at full depth over that window — or, ``deep``, at
        the deep depth, covered only when the deep check passes — by its scheduled runs
        and any started from the screen, until all are covered. Opening a sweep spends
        nothing by itself; replacing an open one starts it over."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        if (denied := _mirror_refused(settings, "a search agents' sweep")) is not None:
            return denied
        email, roles = _caller(request)
        if not _oversees(roles):
            return ORJSONResponse(status_code=403, content={
                "ok": False, "message": "Admin or Management only."})
        if agent not in ("claude", "grok"):
            return ORJSONResponse(status_code=404, content={
                "ok": False, "message": "No such search agent."})
        if tenant.upper() != settings.bot_tenant.upper():
            return ORJSONResponse(status_code=403, content={
                "ok": False, "message": "The search agents work for another tenant."})
        try:
            days = int(payload.get("days") or 30)
        except (TypeError, ValueError):
            days = 30
        deep = payload.get("deep") is True
        sweep = await request.app.state.monitor.start_sweep(tenant, agent, days,
                                                            by=email or "screen", deep=deep)
        log.info("pulse_agent_sweep_opened", extra={"agent": agent, "days": sweep["days"],
                                                     "firms": sweep["total"], "deep": deep})
        return ORJSONResponse(status_code=201, content={
            "ok": True, "sweep": {k: v for k, v in sweep.items()
                                  if k not in ("done", "tries")},
            "message": f"{'Deep sweep' if deep else 'Sweep'} open: {sweep['total']} firms over the last "
                       f"{sweep['days']} days, worked through by the agent's runs."})

    @app.post("/v1/news/bot/mcp", tags=["News Radar"], include_in_schema=False)
    async def bot_mcp(request: Request,
                      x_bot_key: str | None = Header(default=None, alias="X-Bot-Key"),
                      ) -> Any:
        if (denied := _bot_denied(x_bot_key)) is not None:
            return denied
        try:
            body = await request.json()
        except ValueError:
            return ORJSONResponse(status_code=400, content={
                "jsonrpc": "2.0", "id": None,
                "error": {"code": -32700, "message": "Parse error"}})

        async def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
            return await _mcp_tool(request, name, args)

        if isinstance(body, list):          # a batch (older clients): answer each request
            # Twenty at most: each call can open fifteen links, and the door is one lane.
            # A longer batch is refused whole, with the reason, rather than half-done.
            if len(body) > 20:
                return ORJSONResponse(status_code=413, content={
                    "jsonrpc": "2.0", "id": None, "error": {
                        "code": -32600,
                        "message": f"A batch of {len(body)} calls; send at most 20 at a time."}})
            answers = [a for a in [await newsmcp.handle(m, call) for m in body] if a]
            return ORJSONResponse(answers) if answers else Response(status_code=202)
        answer = await newsmcp.handle(body, call)
        return ORJSONResponse(answer) if answer is not None else Response(status_code=202)

    @app.api_route("/v1/news/bot/mcp", methods=["GET", "DELETE"], include_in_schema=False)
    async def bot_mcp_other(x_bot_key: str | None = Header(default=None,
                                                           alias="X-Bot-Key")) -> Any:
        """No event stream and no session to end: the protocol's answer is 405."""
        if (denied := _bot_denied(x_bot_key)) is not None:
            return denied
        return Response(status_code=405, headers={"Allow": "POST"})

    # ------------------------------------------------------------------ the mailbox reader
    async def _mail_firms(tenant: str) -> list[Firm]:
        """The tenant's companies as the matcher needs them: names, aliases and the
        e-mail domains their people write from."""
        client = _tenant_client(app, tenant)
        firms: list[Firm] = []
        async for row in client.iterate("entities", page_size=200):
            f = firm_from_row(row)
            if f is not None:
                firms.append(f)
            if len(firms) >= settings.watchlist_max_entities:
                break
        return firms

    async def _mail_subject(tenant: str, entity_id: str) -> tuple[str, str]:
        """Where a conversation files: the company's live deal, else its active lead,
        else the company itself — the same order the website intake uses."""
        client = _tenant_client(app, tenant)
        with contextlib.suppress(RegisterError):
            async for deal in client.iterate("deals", page_size=50, entity_id=entity_id):
                stage = str(deal.get("stage") or "").lower()
                if not any(w in stage for w in ("closed", "lost", "dropped", "dead", "declined")):
                    return "Deal", str(deal["id"])
        with contextlib.suppress(RegisterError):
            async for lead in client.iterate("leads", page_size=50, entity_id=entity_id, status="Active"):
                return "Lead", str(lead["id"])
        return "Entity", entity_id

    async def _mail_file(tenant: str, key: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await _tenant_client(app, tenant).create("interactions", payload, idempotency_key=key)

    async def _ingest_document(tenant: str, entity_id: str, content: bytes, filename: str,
                               mime: str, fields: dict[str, Any]) -> dict[str, Any]:
        """Both readers' door into the Register: one copy per company (linked, versioned
        or new — the Register decides). The folder AND checklist row are chosen here —
        by the document's own words when its name and folders say nothing."""
        from app.docs.place import place_fields

        try:
            fields = await place_fields(fields, content, filename, mime,
                                        getattr(app.state, "mail_extractor", None),
                                        lessons=app.state.mail_store.tenant(tenant).get("place_lessons"))
        except Exception as exc:  # noqa: BLE001 - placing never stops a filing
            log.warning("pulse_place_failed", extra={"file": filename[:120],
                                                      "error": f"{type(exc).__name__}: {exc}"[:300]})
        client = _tenant_client(app, tenant)
        ans = await client.ingest_document(entity_id, content, filename, content_type=mime, **fields)
        # Nothing placed it — not its name, its folders, the reading above, nor the Register's
        # own look at its first page — and the Register hands that page's words back (a scan's
        # by OCR). When the file itself had no words to read, the model reads these.
        page = str((ans or {}).get("head") or "")
        if page.strip() and not fields.get("section"):
            try:
                from app.docs.content import place_by_content, text_of

                if not text_of(content, filename, mime).strip():
                    placed = await place_by_content(getattr(app.state, "mail_extractor", None),
                                                    filename, [], page)
                    doc_id = str(((ans or {}).get("document") or {}).get("id") or "")
                    if placed and doc_id:
                        await client.resection_documents([{
                            "id": doc_id, "section": placed["section"], "row": placed["row"],
                            "placed": placed["how"]}])
                        ans["document"].update(section=placed["section"])
            except Exception as exc:  # noqa: BLE001 - it stays in "To be sorted": filed all the same
                log.warning("pulse_place_scan_failed", extra={"file": filename[:120],
                                                              "error": f"{type(exc).__name__}: {exc}"[:300]})
        return ans

    async def _news_mail(tenant: str, message_id: str, sender: str,
                         text: str) -> dict[str, Any] | None:
        """The Grok app's e-mailed sweep, found by the mail reader: to the news monitor."""
        return await app.state.monitor.grok_mail(tenant, message_id, sender, text,
                                                 await app.state.search.http())

    async def _mail_intel(tenant: str, key: str, row: dict[str, Any]) -> Any:
        return await _tenant_client(app, tenant).create("external-intelligence", row, idempotency_key=key)

    async def _mail_add_domain(tenant: str, entity_id: str, domain: str) -> None:
        client = _tenant_client(app, tenant)
        ent = await client.get("entities", entity_id)
        domains = [str(d) for d in (ent.get("email_domains") or [])]
        if domain not in domains:
            await client.update("entities", entity_id,
                                {"email_domains": [*domains, domain][:12]},
                                expected_version=ent.get("row_version"))

    def _caller(request: Request) -> tuple[str, set[str]]:
        """The signed-in person, as the gateway states it. PULSE sits behind the
        gateway (its own API key), so these headers are the gateway's word."""
        email = (request.headers.get("X-User-Email") or "").strip().lower()
        roles = {r.strip() for r in (request.headers.get("X-User-Roles") or "").split(",") if r.strip()}
        return email, roles

    def _oversees(roles: set[str]) -> bool:
        return bool(roles & {"Admin", "Management"})

    def _mail_refused(exc: Exception) -> ORJSONResponse:
        status = 503 if isinstance(exc, NotConfiguredError) else 400
        return ORJSONResponse(status_code=status, content={"ok": False, "message": str(exc)})

    @app.get("/v1/mail/me", tags=["Mailbox"], summary="The caller's mailbox connection")
    async def mail_me(request: Request, tenant: str = Depends(tenant_of),
                      x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _ = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        out = request.app.state.mail_reader.status(tenant, email)
        out["enabled"] = settings.mail_enabled
        out["client_id"] = settings.google_client_id
        return out

    @app.post("/v1/mail/connect", tags=["Mailbox"],
              summary="Connect the caller's mailbox with the code from Google's consent screen")
    async def mail_connect(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                           x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        """``{"code": …, "since_months": 12, "name": "…"}``. The code comes from the GIS
        popup; it is exchanged here, and the token is accepted only if it opens the
        mailbox of the person signed in. The first pass starts in the background."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _ = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        if not settings.mail_enabled:
            return ORJSONResponse(status_code=503, content={
                "ok": False, "message": "The mailbox reader is off on this server."})
        code = str(payload.get("code") or "").strip()
        if not code:
            return ORJSONResponse(status_code=422, content={"ok": False, "message": "No consent code."})
        reader: mailr.MailReader = request.app.state.mail_reader
        try:
            status = await reader.connect(tenant, email, code,
                                          since_months=int(payload.get("since_months") or 12),
                                          display_name=str(payload.get("name") or ""))
        except (GoogleError, mailr.MailError, ValueError) as exc:
            return _mail_refused(exc)
        task = asyncio.create_task(reader.run_mailbox(tenant, email))
        request.app.state.background_runs.add(task)
        task.add_done_callback(request.app.state.background_runs.discard)
        return {"ok": True, **status}

    @app.post("/v1/mail/disconnect", tags=["Mailbox"], summary="Forget the caller's mailbox token")
    async def mail_disconnect(request: Request, tenant: str = Depends(tenant_of),
                              x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _ = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        held = request.app.state.mail_reader.store.mailbox(tenant, email)
        if held is not None and held.get("auth") == "workspace":
            return ORJSONResponse(status_code=403, content={
                "ok": False, "message": "Your mailbox is read through Google Workspace by your admin; "
                                        "ask them to stop it."})
        return {"ok": True, "disconnected": request.app.state.mail_reader.disconnect(tenant, email)}

    @app.post("/v1/mail/read-now", tags=["Mailbox"], summary="Read the caller's mailbox now (background)")
    async def mail_read_now(request: Request, tenant: str = Depends(tenant_of),
                            x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _ = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        reader: mailr.MailReader = request.app.state.mail_reader
        if reader.store.mailbox(tenant, email) is None:
            return ORJSONResponse(status_code=404, content={"ok": False, "message": "Mailbox not connected."})
        task = asyncio.create_task(reader.run_mailbox(tenant, email))
        request.app.state.background_runs.add(task)
        task.add_done_callback(request.app.state.background_runs.discard)
        return ORJSONResponse(status_code=202, content={"ok": True, "started": True})

    @app.get("/v1/mail/queue", tags=["Mailbox"],
             summary="Conversations waiting for a person to place them on a company")
    async def mail_queue(request: Request, tenant: str = Depends(tenant_of),
                         x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        """The caller's own mailbox's items; Admin and Management see every mailbox's."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, roles = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        reader: mailr.MailReader = request.app.state.mail_reader
        items = reader.queue(tenant, mailbox=None if _oversees(roles) else email)
        return {"items": items, "total": len(items)}

    @app.post("/v1/mail/queue/attach", tags=["Mailbox"], summary="Place a queued conversation on a company")
    async def mail_attach(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                          x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        """``{"key": …, "entity_id": …, "add_domain": true}`` files it now; ``add_domain``
        teaches the Register the outside domain so the next conversation files itself."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, roles = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        reader: mailr.MailReader = request.app.state.mail_reader
        key = str(payload.get("key") or "")
        entry = reader.store.queue(tenant).get(key)
        if entry is None:
            return ORJSONResponse(status_code=404, content={
                "ok": False, "message": "Not in the queue any more."})
        if email not in mailr.holders_of(entry) and not _oversees(roles):
            return ORJSONResponse(status_code=403, content={
                "ok": False, "message": "Not your mailbox's conversation."})
        try:
            row = await reader.attach(tenant, key, str(payload.get("entity_id") or ""), by=email,
                                      add_domain=bool(payload.get("add_domain")))
        except (GoogleError, ExtractError, mailr.MailError, RegisterError) as exc:
            return _mail_refused(exc)
        return {"ok": True, "interaction_id": row.get("id"), "subject_type": row.get("subject_type"),
                "subject_id": row.get("subject_id")}

    @app.post("/v1/mail/queue/ignore", tags=["Mailbox"], summary="Drop a queued conversation for good")
    async def mail_ignore(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                          x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, roles = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        reader: mailr.MailReader = request.app.state.mail_reader
        key = str(payload.get("key") or "")
        entry = reader.store.queue(tenant).get(key)
        # Only a conversation actually waiting can be dropped: an id that is not queued
        # could otherwise be ignored for everyone, by anyone, with no way back.
        if entry is None:
            return ORJSONResponse(status_code=404, content={
                "ok": False, "message": "No such conversation is waiting."})
        if email not in mailr.holders_of(entry) and not _oversees(roles):
            return ORJSONResponse(status_code=403, content={
                "ok": False, "message": "Not your mailbox's conversation."})
        return {"ok": True, "ignored": reader.ignore(tenant, key)}

    @app.post("/v1/mail/queue/ignore-domain", tags=["Mailbox"],
              summary="Never queue mail that comes only from this domain and names no company")
    async def mail_ignore_domain(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                                 x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        """``{"domain": "questoffices.com"}`` — an office landlord, a data vendor. Mail
        from it that names a company is still filed. Undo: /v1/mail/ignored-domains/remove."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _ = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        try:
            n = request.app.state.mail_reader.ignore_domain(tenant, str(payload.get("domain") or ""),
                                                            by=email)
        except mailr.MailError as exc:
            return _mail_refused(exc)
        return {"ok": True, "dequeued": n}

    @app.get("/v1/mail/ignored-domains", tags=["Mailbox"],
             summary="Domains whose mail naming no company is left out (built-in and chosen)")
    async def mail_ignored_domains(request: Request, tenant: str = Depends(tenant_of),
                                   x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        reader: mailr.MailReader = request.app.state.mail_reader
        chosen = reader.store.ignored_domains(tenant)
        return {"ok": True, "built_in": sorted(reader.config.service_domains),
                "chosen": [{"domain": d, **v} for d, v in sorted(chosen.items())],
                "lenders_built_in": sorted(reader.config.lender_domains),
                "lenders_chosen": [{"domain": d, **v}
                                   for d, v in sorted(reader.store.lender_domains(tenant).items())]}

    @app.post("/v1/mail/ignored-domains/remove", tags=["Mailbox"],
              summary="Stop leaving out a domain someone chose to ignore")
    async def mail_unignore_domain(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                                   x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _ = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        reader = request.app.state.mail_reader
        d = str(payload.get("domain") or "").strip().lower().lstrip("@")
        lender = reader.store.lender_domains(tenant).pop(d, None) is not None
        if lender:
            reader.store.save()
        return {"ok": True, "removed": reader.unignore_domain(tenant, d) or lender}

    @app.post("/v1/mail/queue/lender-domain", tags=["Mailbox"],
              summary="Mark a lender's domain: its mail naming no client is shown under Probably not needed")
    async def mail_lender_domain(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                                 x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _ = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        try:
            n = request.app.state.mail_reader.mark_lender(tenant, str(payload.get("domain") or ""), by=email)
        except mailr.MailError as exc:
            return _mail_refused(exc)
        return {"ok": True, "moved": n}

    @app.get("/v1/mail/left-out", tags=["Mailbox"],
             summary="Conversations the reader left out (last 30 days): subject, sender and why")
    async def mail_left_out(request: Request, tenant: str = Depends(tenant_of),
                            x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, roles = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        rows = request.app.state.mail_reader.left_out_list(tenant,
                                                           mailbox=None if _oversees(roles) else email)
        by: dict[str, int] = {}
        for r in rows:
            by[r["reason"]] = by.get(r["reason"], 0) + 1
        return {"items": rows[:1000], "total": len(rows), "by_reason": by}

    @app.post("/v1/mail/left-out/rescue", tags=["Mailbox"],
              summary="A left-out conversation that matters: send it to the review queue")
    async def mail_rescue(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                          x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, roles = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        reader: mailr.MailReader = request.app.state.mail_reader
        key = str(payload.get("key") or "")
        entry = reader.store.left_out(tenant).get(key)
        if entry is not None and email not in (entry.get("mailboxes") or []) and not _oversees(roles):
            return ORJSONResponse(status_code=403,
                                  content={"ok": False, "message": "Not your mailbox's conversation."})
        try:
            q = await reader.rescue(tenant, key, by=email)
        except (GoogleError, mailr.MailError) as exc:
            return _mail_refused(exc)
        return {"ok": True, "queued": {k: v for k, v in q.items() if k != "text"}}

    @app.get("/v1/mail/filed", tags=["Mailbox"],
             summary="What the reader filed by itself (last 30 days), for spot-checks")
    async def mail_filed(request: Request, tenant: str = Depends(tenant_of), days: int = 30,
                         x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, roles = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        rows = request.app.state.mail_reader.filed_list(
            tenant, mailbox=None if _oversees(roles) else email, days=max(1, min(int(days), 365)))
        return {"items": rows[:1000], "total": len(rows)}

    @app.get("/v1/mail/coverage", tags=["Mailbox"], summary="Admin: every connected mailbox and its state")
    async def mail_coverage(request: Request, tenant: str = Depends(tenant_of),
                            x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        _, roles = _caller(request)
        if not _oversees(roles):
            return ORJSONResponse(status_code=403, content={
                "ok": False, "message": "Admin or Management only."})
        reader: mailr.MailReader = request.app.state.mail_reader
        writable, why = reader.store.probe()
        return {"items": reader.coverage(tenant), "enabled": settings.mail_enabled,
                "configured": reader.google.configured, "engine": reader.extractor.engine,
                "store_ok": writable, "store_error": why,
                "queue": len(reader.store.queue(tenant))}

    @app.get("/v1/mail/fetch-list", tags=["Mailbox"],
             summary="Documents linked from filed conversations that PRISM could not open")
    async def mail_fetch_list(request: Request, tenant: str = Depends(tenant_of),
                              x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        """The caller's own mailbox's items; Admin and Management see everyone's."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, roles = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        reader: mailr.MailReader = request.app.state.mail_reader
        items = [e for e in reader.store.fetch_list(tenant)
                 if _oversees(roles) or e.get("mailbox") == email]
        items.sort(key=lambda e: e.get("first_seen") or 0, reverse=True)
        return {"items": items, "total": len(items)}

    @app.post("/v1/mail/fetch-list/dismiss", tags=["Mailbox"],
              summary="Take an item off the Fetch list (got it another way, or not needed)")
    async def mail_fetch_dismiss(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                                 x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, roles = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        reader: mailr.MailReader = request.app.state.mail_reader
        key = str(payload.get("key") or "")
        entry = next((e for e in reader.store.fetch_list(tenant) if e.get("key") == key), None)
        if entry is None:
            return ORJSONResponse(status_code=404, content={"ok": False, "message": "Not on the list."})
        if entry.get("mailbox") != email and not _oversees(roles):
            return ORJSONResponse(status_code=403,
                                  content={"ok": False, "message": "Not your mailbox's item."})
        gone = reader.store.drop_fetch(tenant, key)
        reader.store.save()
        return {"ok": True, "dismissed": gone}

    # ------------------------------------------------------------------ the Drive reader
    def _drive_refused(exc: Exception) -> ORJSONResponse:
        status = 503 if isinstance(exc, NotConfiguredError) else 400
        return ORJSONResponse(status_code=status, content={"ok": False, "message": str(exc)})

    def _background(request: Request, coro: Any) -> None:
        task = asyncio.create_task(coro)
        request.app.state.background_runs.add(task)
        task.add_done_callback(request.app.state.background_runs.discard)

    # ------------------------------------------------------------------ Workspace
    # An admin decides whose mailbox and Drive are read, through Google Workspace's
    # domain-wide delegation — no one has to connect anything. Admin or Management
    # only (the gateway gates these on edit_employee as well).
    def _admin(request: Request) -> tuple[str | None, ORJSONResponse | None]:
        email, roles = _caller(request)
        if not _oversees(roles):
            return None, ORJSONResponse(status_code=403, content={
                "ok": False, "message": "Admin or Management only."})
        return email, None

    def _ws_people(tenant: str) -> list[dict[str, Any]]:
        mr: mailr.MailReader = app.state.mail_reader
        dr: driver.DriveReader = app.state.drive_reader
        out: dict[str, dict[str, Any]] = {}
        for m in mr.coverage(tenant):
            out.setdefault(m["email"], {"email": m["email"]})["mail"] = m
        for d in dr.coverage(tenant):
            out.setdefault(d["email"], {"email": d["email"]})["drive"] = d
        return sorted(out.values(), key=lambda x: x["email"])

    @app.get("/v1/workspace", tags=["Workspace"],
             summary="Admin: Google Workspace reading — setup and who is read")
    async def workspace_status(request: Request, tenant: str = Depends(tenant_of),
                               x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        _, refused = _admin(request)
        if refused:
            return refused
        sched = app.state.mail_store.tenant(tenant).get("reading_schedule")
        return {"ok": True, **app.state.workspace.setup(), "mail_enabled": settings.mail_enabled,
                "drive_enabled": settings.drive_enabled, "engine": app.state.mail_extractor.engine,
                "schedule": sched, "schedule_text": rsched.describe(sched, settings.mail_interval_s),
                "every_hours": list(rsched.EVERY_HOURS), "people": _ws_people(tenant)}

    @app.post("/v1/workspace/schedule", tags=["Workspace"],
              summary="Admin: when mailboxes and Drives are read (every N hours, or daily at set times)")
    async def workspace_schedule(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                                 x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        """``{"mode": "every", "hours": 4}`` or ``{"mode": "daily", "times": ["09:00", "18:00"]}``
        (India time unless ``tz``), or ``{"mode": "default"}`` for every hour."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        by, refused = _admin(request)
        if refused:
            return refused
        t = app.state.mail_store.tenant(tenant)
        if str(payload.get("mode") or "") == "default":
            t.pop("reading_schedule", None)
            sched = None
        else:
            try:
                sched = rsched.clean(payload)
            except rsched.ScheduleError as exc:
                return ORJSONResponse(status_code=422, content={"ok": False, "message": str(exc)})
            t["reading_schedule"] = {**sched, "by": by, "at": time.time()}
        app.state.mail_store.save()
        log.info("pulse_reading_schedule_set", extra={"tenant": tenant, "by": by, "schedule": sched})
        return {"ok": True, "schedule": sched,
                "schedule_text": rsched.describe(sched, settings.mail_interval_s)}

    @app.post("/v1/workspace/check", tags=["Workspace"],
              summary="Admin: does Google Admin allow PRISM to read this person's Gmail and Drive?")
    async def workspace_check(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                              x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        _, refused = _admin(request)
        if refused:
            return refused
        who = str(payload.get("email") or "").strip().lower()
        ws: Workspace = app.state.workspace
        out: dict[str, Any] = {"ok": True, "email": who}
        for name, scope in (("gmail", GMAIL_SCOPE), ("drive", DRIVE_SCOPE)):
            try:
                await ws.token(who, scope)
                out[name] = {"ok": True}
            except GoogleError as exc:
                out[name] = {"ok": False, "message": str(exc)}
        return out

    @app.post("/v1/workspace/mail", tags=["Workspace"],
              summary="Admin: read these people's mailboxes through Google Workspace")
    async def workspace_mail(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                             x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        """``{"emails": [...], "since_months": 12, "names": {email: name}}``. Each is checked
        by opening the mailbox; the first pass starts in the background."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        by, refused = _admin(request)
        if refused:
            return refused
        if not settings.mail_enabled:
            return ORJSONResponse(status_code=503, content={
                "ok": False, "message": "The mailbox reader is off on this server."})
        names = payload.get("names") or {}
        results = []
        mr: mailr.MailReader = app.state.mail_reader
        for raw in list(payload.get("emails") or [])[:200]:
            who = str(raw or "").strip().lower()
            try:
                st = await mr.enrol(tenant, who, since_months=int(payload.get("since_months") or 12),
                                    by=by or "", display_name=str(names.get(who) or ""))
                _background(request, mr.run_mailbox(tenant, who))
                results.append({"email": who, "ok": True, "status": st.get("status")})
            except (GoogleError, mailr.MailError, ValueError) as exc:
                results.append({"email": who, "ok": False, "message": str(exc)})
        return {"ok": all(r["ok"] for r in results), "results": results}

    @app.post("/v1/workspace/mail/remove", tags=["Workspace"],
              summary="Admin: stop reading this person's mailbox")
    async def workspace_mail_remove(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                                    x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        by, refused = _admin(request)
        if refused:
            return refused
        who = str(payload.get("email") or "").strip().lower()
        gone = app.state.mail_reader.disconnect(tenant, who)
        log.info("pulse_mail_unenrolled", extra={"tenant": tenant, "mailbox": who, "by": by})
        return {"ok": True, "stopped": gone}

    @app.post("/v1/workspace/drive", tags=["Workspace"],
              summary="Admin: read this person's Drive folders through Google Workspace")
    async def workspace_drive(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                              x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        """``{"email": …, "folders": ["<folder link>", …], "name": …}`` — adds the folders
        (up to 10 per person) and starts a pass."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        by, refused = _admin(request)
        if refused:
            return refused
        if not settings.drive_enabled:
            return ORJSONResponse(status_code=503, content={
                "ok": False, "message": "The Drive reader is off on this server."})
        who = str(payload.get("email") or "").strip().lower()
        dr: driver.DriveReader = app.state.drive_reader
        try:
            st = await dr.enrol(tenant, who, [str(f) for f in payload.get("folders") or []],
                                by=by or "", display_name=str(payload.get("name") or ""),
                                only=bool(payload.get("only")))
        except (GoogleError, driver.DriveError) as exc:
            return _drive_refused(exc)
        if dr.roots_of(st):
            _background(request, dr.run_drive(tenant, who))
        return {"ok": True, **st}

    @app.post("/v1/workspace/drive/remove-folder", tags=["Workspace"],
              summary="Admin: stop reading one of this person's folders")
    async def workspace_drive_remove_folder(
            payload: dict, request: Request, tenant: str = Depends(tenant_of),
            x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        _, refused = _admin(request)
        if refused:
            return refused
        who = str(payload.get("email") or "").strip().lower()
        dr: driver.DriveReader = app.state.drive_reader
        rec = dr.drives(tenant).get(who)
        if rec is None:
            return ORJSONResponse(status_code=404, content={"ok": False, "message": "Drive not read."})
        rec["roots"] = [r for r in dr.roots_of(rec) if r["id"] != str(payload.get("id") or "")]
        rec["root"] = rec["roots"][0] if rec["roots"] else None
        dr.store.save()
        return {"ok": True, **dr.status(tenant, who)}

    @app.post("/v1/workspace/drive/remove", tags=["Workspace"],
              summary="Admin: stop reading this person's Drive")
    async def workspace_drive_remove(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                                     x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        by, refused = _admin(request)
        if refused:
            return refused
        who = str(payload.get("email") or "").strip().lower()
        gone = app.state.drive_reader.disconnect(tenant, who)
        log.info("pulse_drive_unenrolled", extra={"tenant": tenant, "drive": who, "by": by})
        return {"ok": True, "stopped": gone}

    @app.post("/v1/workspace/read-now", tags=["Workspace"],
              summary="Admin: read this person's mailbox and Drive now (background)")
    async def workspace_read_now(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                                 x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        _, refused = _admin(request)
        if refused:
            return refused
        who = str(payload.get("email") or "").strip().lower()
        started = []
        if app.state.mail_reader.store.mailbox(tenant, who) is not None:
            _background(request, app.state.mail_reader.run_mailbox(tenant, who))
            started.append("mail")
        if who in app.state.drive_reader.drives(tenant):
            _background(request, app.state.drive_reader.run_drive(tenant, who))
            started.append("drive")
        return ORJSONResponse(status_code=202, content={"ok": True, "started": started})

    @app.get("/v1/drive/me", tags=["Drive"], summary="The caller's Drive connection")
    async def drive_me(request: Request, tenant: str = Depends(tenant_of),
                       x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _ = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        out = request.app.state.drive_reader.status(tenant, email)
        out["enabled"] = settings.drive_enabled
        out["client_id"] = settings.google_client_id
        out["picker"] = bool(settings.google_picker_key)
        return out

    @app.get("/v1/drive/picker-token", tags=["Drive"],
             summary="A short-lived token to the caller's own Drive, for Google's folder picker")
    async def drive_picker_token(request: Request, tenant: str = Depends(tenant_of),
                                 x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _ = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        if not settings.google_picker_key:
            return ORJSONResponse(status_code=503, content={
                "ok": False, "message": "The folder picker is not set up on this server "
                                        "(PULSE_GOOGLE_PICKER_KEY) — paste a folder link instead."})
        try:
            token = await request.app.state.drive_reader.picker_token(tenant, email)
        except (GoogleError, driver.DriveError) as exc:
            return _drive_refused(exc)
        return {"ok": True, "access_token": token, "key": settings.google_picker_key,
                "app_id": settings.google_project_number}

    @app.post("/v1/drive/connect", tags=["Drive"],
              summary="Connect the caller's Drive with Google's consent code and the customers folder")
    async def drive_connect(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                            x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        """``{"code": …, "folder": "<a pasted link>", "folders": ["<id from the picker>", …]}``.
        Both are optional: the person may choose folders in the picker right after."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _ = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        if not settings.drive_enabled:
            return ORJSONResponse(status_code=503, content={
                "ok": False, "message": "The Drive reader is off on this server."})
        code = str(payload.get("code") or "").strip()
        if not code:
            return ORJSONResponse(status_code=422, content={"ok": False, "message": "No consent code."})
        dr: driver.DriveReader = request.app.state.drive_reader
        try:
            status = await dr.connect(tenant, email, code, str(payload.get("folder") or ""),
                                      display_name=str(payload.get("name") or ""),
                                      folders=[str(f) for f in (payload.get("folders") or [])][:10],
                                      only=bool(payload.get("only")))
        except (GoogleError, driver.DriveError) as exc:
            return _drive_refused(exc)
        _background(request, dr.run_drive(tenant, email))
        return {"ok": True, **status}

    @app.post("/v1/drive/folder", tags=["Drive"], summary="Change the caller's customers folder")
    async def drive_folder(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                           x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _ = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        dr: driver.DriveReader = request.app.state.drive_reader
        try:
            status = await dr.set_folder(tenant, email, str(payload.get("folder") or ""))
        except (GoogleError, driver.DriveError) as exc:
            return _drive_refused(exc)
        _background(request, dr.run_drive(tenant, email))
        return {"ok": True, **status}

    @app.post("/v1/drive/folders/add", tags=["Drive"], summary="Read another folder of customers")
    async def drive_folder_add(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                               x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _ = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        dr: driver.DriveReader = request.app.state.drive_reader
        try:
            many = [str(f) for f in (payload.get("folders") or [])][:10]
            status = (await dr.add_folders(tenant, email, many) if many
                      else await dr.add_folder(tenant, email, str(payload.get("folder") or "")))
        except (GoogleError, driver.DriveError) as exc:
            return _drive_refused(exc)
        _background(request, dr.run_drive(tenant, email))
        return {"ok": True, **status}

    @app.post("/v1/drive/folders/remove", tags=["Drive"], summary="Stop reading one of the caller's folders")
    async def drive_folder_remove(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                                  x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _ = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        try:
            status = request.app.state.drive_reader.remove_folder(tenant, email, str(payload.get("id") or ""))
        except driver.DriveError as exc:
            return _drive_refused(exc)
        return {"ok": True, **status}

    @app.post("/v1/drive/disconnect", tags=["Drive"], summary="Forget the caller's Drive token")
    async def drive_disconnect(request: Request, tenant: str = Depends(tenant_of),
                               x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _ = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        held = request.app.state.drive_reader.drives(tenant).get(email)
        if held is not None and held.get("auth") == "workspace":
            return ORJSONResponse(status_code=403, content={
                "ok": False, "message": "Your Drive is read through Google Workspace by your admin; "
                                        "ask them to stop it."})
        return {"ok": True, "disconnected": request.app.state.drive_reader.disconnect(tenant, email)}

    @app.post("/v1/drive/read-now", tags=["Drive"], summary="Read the caller's Drive now (background)")
    async def drive_read_now(request: Request, tenant: str = Depends(tenant_of),
                             x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _ = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        dr: driver.DriveReader = request.app.state.drive_reader
        if email not in dr.drives(tenant):
            return ORJSONResponse(status_code=404, content={"ok": False, "message": "Drive not connected."})
        _background(request, dr.run_drive(tenant, email))
        return ORJSONResponse(status_code=202, content={"ok": True, "started": True})

    @app.get("/v1/drive/queue", tags=["Drive"],
             summary="Customer folders waiting for a person to say which company they are")
    async def drive_queue(request: Request, tenant: str = Depends(tenant_of),
                          x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        """The caller's own folders; Admin and Management see everyone's."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, roles = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        items = request.app.state.drive_reader.queue(tenant, owner=None if _oversees(roles) else email)
        return {"items": items, "total": len(items)}

    @app.post("/v1/drive/queue/map", tags=["Drive"], summary="Say which company a customer folder is")
    async def drive_map(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                        x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        """``{"folder_id": …, "entity_id": …}`` — remembered by folder id, then the folder
        is read right away."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, roles = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        dr: driver.DriveReader = request.app.state.drive_reader
        fid = str(payload.get("folder_id") or "")
        entry = dr._sec(tenant, "drive_queue").get(fid)  # noqa: SLF001 - the route's own reader
        if entry is None:
            return ORJSONResponse(status_code=404, content={"ok": False, "message": "Not waiting any more."})
        if email not in driver.owners_of(entry) and not _oversees(roles):
            return ORJSONResponse(status_code=403, content={"ok": False, "message": "Not your folder."})
        try:
            entry = await dr.map_folder(tenant, fid, str(payload.get("entity_id") or ""), by=email)
        except (driver.DriveError, RegisterError) as exc:
            return _drive_refused(exc)
        # read it now from the Drive of whoever said so, else of a colleague who shows it
        who = next((o for o in (email, *driver.owners_of(entry)) if o in dr.drives(tenant)), None)
        if who:
            _background(request, dr.run_drive(tenant, who))
        return {"ok": True}

    @app.post("/v1/drive/queue/ignore", tags=["Drive"], summary="Never read this folder")
    async def drive_ignore(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                           x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, roles = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        dr: driver.DriveReader = request.app.state.drive_reader
        fid = str(payload.get("folder_id") or "")
        entry = dr._sec(tenant, "drive_queue").get(fid)  # noqa: SLF001
        if entry is None:      # the same rule as the mailbox: only a queued folder
            return ORJSONResponse(status_code=404, content={
                "ok": False, "message": "No such folder is waiting."})
        if email not in driver.owners_of(entry) and not _oversees(roles):
            return ORJSONResponse(status_code=403, content={"ok": False, "message": "Not your folder."})
        return {"ok": True, "ignored": dr.ignore_folder(tenant, fid)}

    # ------------------------------------------------------------------ placed by PRISM
    @app.get("/v1/placed", tags=["Documents"],
             summary="What PRISM placed (not reviewed): to spot-check, keep or move")
    async def placed_list(request: Request, tenant: str = Depends(tenant_of), days: int = 30,
                          x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        """Admin and Management see everyone's; a person sees what came from their own
        mailbox and Drive. Newest first."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, roles = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        since = datetime.fromtimestamp(time.time() - max(1, min(days, 365)) * 86400, tz=UTC).isoformat()
        try:
            page = await _tenant_client(app, tenant).placed_documents(since=since, limit=1000)
        except RegisterError as exc:
            return ORJSONResponse(status_code=502, content={"ok": False, "message": str(exc)[:300]})
        items = [i for i in page.get("items") or []
                 if _oversees(roles) or str(i.get("account") or "").lower() == email]
        return {"items": items, "total": len(items),
                "lessons": len(app.state.mail_store.tenant(tenant).get("place_lessons") or {})}

    @app.post("/v1/placed/move", tags=["Documents"],
              summary="Move a document PRISM placed — and teach PRISM where that kind of file goes")
    async def placed_move(payload: dict, request: Request, tenant: str = Depends(tenant_of),
                          x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        """``{"id": …, "section": "bank", "row": "bs12" | null, "name": "<file name>"}``. The
        next file with the same kind of name (dates and numbers aside) goes there too."""
        from app.docs import folders as doc_folders
        from app.docs.classify import ROWS
        from app.docs.place import learn

        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _roles = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        sec = str(payload.get("section") or "").strip()
        row = str(payload.get("row") or "").strip() or None
        # a folder of the structure (release 414), or one of the thirteen older codes
        if sec not in {*ROWS, "corr", "meet"} and not doc_folders.is_folder(sec):
            return ORJSONResponse(status_code=422, content={"ok": False, "message": "Choose a folder."})
        if row and row not in {*(r for r, _ in ROWS.get(sec, [])), *doc_folders.rows_of(sec)}:
            return ORJSONResponse(status_code=422,
                                  content={"ok": False, "message": "That row is not in that folder."})
        try:
            ans = await _tenant_client(app, tenant).resection_documents([{
                "id": str(payload.get("id") or ""), "section": sec, "row": row,
                "placed": f"moved by {email}"}])
        except RegisterError as exc:
            return ORJSONResponse(status_code=502, content={"ok": False, "message": str(exc)[:300]})
        learnt = None
        if payload.get("learn", True) and payload.get("name"):
            t = app.state.mail_store.tenant(tenant)
            learnt = learn(t.setdefault("place_lessons", {}), str(payload["name"]), sec, row, by=email)
            with contextlib.suppress(Exception):
                app.state.mail_store.save()
        return {"ok": True, **(ans or {}), "learnt": learnt}

    @app.get("/v1/drive/coverage", tags=["Drive"], summary="Admin: every connected Drive and its state")
    async def drive_coverage(request: Request, tenant: str = Depends(tenant_of),
                             x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Any:
        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        _, roles = _caller(request)
        if not _oversees(roles):
            return ORJSONResponse(status_code=403, content={
                "ok": False, "message": "Admin or Management only."})
        dr: driver.DriveReader = request.app.state.drive_reader
        return {"items": dr.coverage(tenant), "enabled": settings.drive_enabled,
                "configured": dr.google.configured, "queue": len(dr.queue(tenant))}

    return app



app = create_app()
