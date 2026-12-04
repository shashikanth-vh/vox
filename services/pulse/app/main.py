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
from fastapi.responses import ORJSONResponse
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
from app.news import monitor as mon
from app.news import schedules as sched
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
        app.state.monitor = mon.Monitor(
            app.state.monitor_store, app.state.search, _monitor_firms, _file_finding,
            settings.monitor_config(), settings.monitor_tenant_list(),
            rows=_monitor_rows, update=_update_finding)
        app.state.monitor_task = None
        if settings.monitor_enabled:
            app.state.monitor_task = asyncio.create_task(
                app.state.monitor.loop(tick_seconds=settings.scheduler_tick_s))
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
            ingest=_ingest_document,
            links=DriveLinkFetcher(app.state.mail_store, app.state.google_mail, app.state.google_drive,
                                   workspace=app.state.workspace),
            workspace=app.state.workspace)
        app.state.mail_task = None
        if settings.mail_enabled:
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
                try:
                    stats = await place_found(
                        tenant,
                        lambda tn, after: _tenant_client(app, tn).found_documents(after=after),
                        lambda tn, doc_id: _tenant_client(app, tn).found_content(doc_id),
                        lambda tn, moves: _tenant_client(app, tn).resection_documents(moves),
                        getattr(app.state, "mail_extractor", None),
                        memo=t.setdefault("place_memo", {}), lessons=t.get("place_lessons"))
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
        app.state.drive_task = None
        if settings.drive_enabled:
            app.state.drive_task = asyncio.create_task(
                app.state.drive_reader.loop(tick_seconds=settings.scheduler_tick_s))
        app.state.scheduler_task = None
        if settings.scheduler_enabled:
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
        for task in (app.state.scheduler_task, app.state.monitor_task, app.state.mail_task,
                     app.state.drive_task, app.state.resort_task, *app.state.monitor.running.values()):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        app.state.monitor_store.save()
        with contextlib.suppress(Exception):
            app.state.mail_store.save()
        await app.state.google_mail.aclose()
        await app.state.google_drive.aclose()
        await app.state.workspace.aclose()
        await app.state.mail_extractor.aclose()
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
                          "group": row.get("promoter_group_code") or "",
                          "watch": row.get("news_watch") is not False})
            if len(firms) >= settings.watchlist_max_entities:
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
                                   dfrom, dto)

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
                "store_ok": writable, "store_error": why}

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
        searches one firm and answers within 50 s, or says it is still going."""
        if (denied := _require_api_key(settings, x_api_key)) is not None:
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
            task = asyncio.create_task(monitor.scan_firm(tenant, entity_id))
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
            return {"ok": True, "done": True, "filed": filed}
        if not monitor.start(tenant, full=True, history=bool(payload.get("history"))):
            return ORJSONResponse(status_code=409, content={
                "ok": False, "message": "A scan is already running — its progress is "
                                        "shown above the findings."})
        return ORJSONResponse(status_code=202, content={
            "ok": True, "started": True,
            "message": "Scanning every firm in the background, paced to what Google "
                       "allows; findings appear as they are filed."})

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
        return await _tenant_client(app, tenant).ingest_document(
            entity_id, content, filename, content_type=mime, **fields)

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
        if entry.get("mailbox") != email and not _oversees(roles):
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
        if entry is not None and entry.get("mailbox") != email and not _oversees(roles):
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
            n = request.app.state.mail_reader.ignore_domain(tenant, str(payload.get("domain") or ""), by=email)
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
                "lenders_chosen": [{"domain": d, **v} for d, v in sorted(reader.store.lender_domains(tenant).items())]}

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
        rows = request.app.state.mail_reader.left_out_list(tenant, mailbox=None if _oversees(roles) else email)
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
            return ORJSONResponse(status_code=403, content={"ok": False, "message": "Not your mailbox's conversation."})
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
            return ORJSONResponse(status_code=403, content={"ok": False, "message": "Not your mailbox's item."})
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
        return {"ok": True, "schedule": sched, "schedule_text": rsched.describe(sched, settings.mail_interval_s)}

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
        if entry.get("owner") != email and not _oversees(roles):
            return ORJSONResponse(status_code=403, content={"ok": False, "message": "Not your folder."})
        try:
            entry = await dr.map_folder(tenant, fid, str(payload.get("entity_id") or ""), by=email)
        except (driver.DriveError, RegisterError) as exc:
            return _drive_refused(exc)
        if entry.get("owner") in dr.drives(tenant):
            _background(request, dr.run_drive(tenant, entry["owner"]))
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
        if entry is not None and entry.get("owner") != email and not _oversees(roles):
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
        from app.docs.classify import ROWS
        from app.docs.place import learn

        if (denied := _require_api_key(settings, x_api_key)) is not None:
            return denied
        email, _roles = _caller(request)
        if not email:
            return ORJSONResponse(status_code=401, content={"ok": False, "message": "Sign in first."})
        sec = str(payload.get("section") or "").strip()
        row = str(payload.get("row") or "").strip() or None
        if sec not in {*ROWS, "corr", "meet"}:
            return ORJSONResponse(status_code=422, content={"ok": False, "message": "Choose a folder."})
        if row and row not in {r for r, _ in ROWS.get(sec, [])}:
            return ORJSONResponse(status_code=422, content={"ok": False, "message": "That row is not in that folder."})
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
            return ORJSONResponse(status_code=403, content={"ok": False, "message": "Admin or Management only."})
        dr: driver.DriveReader = request.app.state.drive_reader
        return {"items": dr.coverage(tenant), "enabled": settings.drive_enabled,
                "configured": dr.google.configured, "queue": len(dr.queue(tenant))}

    return app



app = create_app()
