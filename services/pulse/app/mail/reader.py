"""The reader: connect, read, match, extract, file — and the queue for what it could
not place.

Everything that touches the outside world comes in as a callable so the tests can
hand in fakes: ``google`` (OAuth + Gmail), ``firms`` (the Register's companies with
their domains), ``subject`` (the lead, deal or company a conversation files
against), ``file`` (the interaction write), ``intel`` (the flagged-signal write),
``extractor`` (the model).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from evam_register_client.errors import ConflictError as RegisterConflict

from app.docs.archive import filed_as, ingest_file, is_zip
from app.docs.classify import evam_own_reason, keep_reason, section_for
from app.docs.fetch import DriveLinkFetcher, FetchError
from app.docs.passwords import passwords_in
from app.drive.google import EXPORTS, version_of
from app.google_workspace import Workspace, WorkspaceDeniedError, access_for
from app.google_workspace import due as _due
from app.mail.extract import EngineUnavailableError, Extractor
from app.mail.google import SCOPE as GMAIL_SCOPE
from app.mail.google import GoogleError, GoogleMail, RateLimitedError, TokenDeadError, decode_b64url
from app.mail.match import (
    MEETING_NAMED_MAX,
    Firm,
    Hints,
    Match,
    hints,
    match_thread,
    meeting_outsiders,
    named_in_meeting,
)
from app.mail.privacy import mask, mask_deep
from app.mail.store import MailStore
from app.mail.threads import PUBLIC_DOMAINS, SERVICE_SUBJECT_RX, Thread, parse_thread, skip_reason
from app.news import grokmail
from app.reading_schedule import describe as describe_schedule
from app.reading_schedule import next_run
from app.turns import Turns

log = logging.getLogger("pulse.mail")

INTERACTION_TYPE = "Email / Written Correspondence"
MEETING_TYPE = "Virtual Meeting / Video Call"      # Gemini's notes of a Google Meet meeting
# Reasons whose conversations are listed under "Left out" (subject and sender only).
# Never "internal only" (colleagues' own mail), Private/HR labels, spam or trash.
LEFT_OUT_LISTED = {"automated sender", "service provider", "service or marketing mail",
                   "personal address, no company named", "calendar reply", "multi-customer tracker",
                   "Evam fee record", "PRISM's own mail", "excluded subject", "no new information",
                   "internal meeting notes", "meeting invitation"}
RETRY_PASSES = 3               # a thread that fails is tried on this many passes
ATTACHMENT_SERVICE = "E-mail attachment"   # on the Fetch list: an attachment that never filed
QUEUE_SWEEP = 409              # bump to have every mailbox re-check its queued conversations once
# What a queued conversation is told again when it is re-read (a person's "this one
# matters" and the day it was queued are kept).
QUEUE_REFRESHED = ("subject", "last_at", "messages", "parties", "excerpt", "text", "suggested", "named",
                   "several", "files")
FirmsFn = Callable[[str], Awaitable[list[Firm]]]
SubjectFn = Callable[[str, str], Awaitable[tuple[str, str]]]
FileFn = Callable[[str, str, dict[str, Any]], Awaitable[dict[str, Any]]]
IntelFn = Callable[[str, str, dict[str, Any]], Awaitable[Any]]
DomainFn = Callable[[str, str, str], Awaitable[None]]
# The news monitor's reader of the Grok app's e-mailed sweep: (tenant, RFC Message-ID,
# sender, the whole text) → what was filed, or None when the text carries no sweep block.
NewsFn = Callable[[str, str, str, str], Awaitable["dict[str, Any] | None"]]
# (tenant, entity_id, bytes, filename, mime, fields) -> the Register's ingest answer
IngestFn = Callable[[str, str, bytes, str, str, dict[str, Any]], Awaitable[dict[str, Any]]]
DOC_OUTCOMES = ("new", "duplicate", "version", "seen", "left out", "failed")


@dataclass
class MailConfig:
    internal_domains: set[str]
    excluded_labels: set[str]
    interval_s: int = 3600
    max_threads_per_run: int = 150
    backfill_pages_per_run: int = 3
    min_confidence: float = 0.6
    queue_days: int = 60
    engine_concurrency: int = 4
    files_at_once: int = 4               # attachments downloaded and handed in together, desk-wide
    attachments: bool = True             # file the attachments of filed conversations
    links: bool = True                   # fetch Drive links in filed conversations
    exclude_subjects: str = ""           # an extra regex: subjects never read
    # Gemini's notes of the desk's OWN meetings (no outside invitee, no company in the
    # title): filed under each company the notes name. False: left out, as before 439.
    internal_meetings: bool = True
    attachment_backfill_threads: int = 300   # per pass, re-reading already-filed threads once
    service_domains: set[str] = field(default_factory=set)   # vendors: unmatched mail is left out
    lender_domains: set[str] = field(default_factory=set)    # lenders: unmatched mail is low priority
    # Who may send the news sweep (a domain covers its subdomains). The internal domains
    # count too, so a sweep forwarded by one of the desk is read.
    news_senders: frozenset[str] = frozenset({"x.ai", "grok.com"})


def holders_of(entry: dict[str, Any]) -> dict[str, str]:
    """Every connected colleague whose mailbox holds a waiting conversation, with its id in
    THEIR mailbox (release 442). A customer's mail usually reaches several people: any of
    them may place it, and it can still be placed after the one whose pass queued it has
    left. Entries queued before 442 name the one mailbox."""
    held = {str(k).lower(): str(v) for k, v in (entry.get("holders") or {}).items() if v}
    if entry.get("mailbox") and entry.get("thread_id"):
        held.setdefault(str(entry["mailbox"]).lower(), str(entry["thread_id"]))
    return held


class MailError(RuntimeError):
    pass


RFC_MEMORY = 400      # message identities remembered per conversation


def _rfc(m: Any) -> str:
    """A message's identity across mailboxes (its Message-ID), hashed."""
    return hashlib.sha256((m.message_id or m.id).strip().lower().encode()).hexdigest()[:16]


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def _gmail_date(d: datetime) -> str:
    return d.strftime("%Y/%m/%d")


def _count(docs: dict[str, int], answers: list[dict[str, Any]], left_out: int) -> list[str]:
    """Add the Register's answers (one per filed file; a zip gives one per document
    inside it) to the pass's document counts."""
    outcomes = [str(a.get("outcome") or "new") for a in answers]
    for o in outcomes:
        docs[o] = docs.get(o, 0) + 1
    if left_out:
        docs["left out"] = docs.get("left out", 0) + left_out
    return outcomes or ["left out"]


class MailReader:
    def __init__(self, store: MailStore, google: GoogleMail, extractor: Extractor,
                 firms: FirmsFn, subject: SubjectFn, file: FileFn, intel: IntelFn,
                 config: MailConfig, tenants: list[str], *, add_domain: DomainFn | None = None,
                 ingest: IngestFn | None = None, links: DriveLinkFetcher | None = None,
                 workspace: Workspace | None = None, news: NewsFn | None = None) -> None:
        self.store = store
        self.workspace = workspace
        self.google = google
        self.extractor = extractor
        self._firms = firms
        self._subject = subject
        self._file = file
        self._intel = intel
        self._add_domain = add_domain
        self._ingest = ingest
        self._links = links
        self._extra_subjects = (re.compile(config.exclude_subjects, re.I)
                                if config.exclude_subjects.strip() else None)
        self._news = news
        self.config = config
        self.tenants = [t.upper() for t in tenants]
        self.running: dict[str, asyncio.Task] = {}
        self._sem = asyncio.Semaphore(max(1, config.engine_concurrency))
        # every colleague's mailbox holds its own copy of a conversation, and their
        # passes run side by side: one copy is read at a time, the rest find it filed
        self._turns = Turns()
        self._files = asyncio.Semaphore(max(1, config.files_at_once))

    # ------------------------------------------------------------------ connect
    async def connect(self, tenant: str, email: str, code: str, *, since_months: int = 12,
                      display_name: str = "") -> dict[str, Any]:
        """Exchange the consent code, check the token opens THIS person's mailbox (not
        some other account picked in the popup), and remember the connection."""
        email = email.lower().strip()
        held = self.store.mailbox(tenant, email)
        if held is not None and held.get("auth") == "workspace":
            raise MailError("Your mailbox is already read through Google Workspace (set up by "
                            f"{held.get('enrolled_by') or 'an admin'}). Nothing to connect.")
        tokens = await self.google.exchange_code(code)
        access = str(tokens["access_token"])
        profile = await self.google.profile(access)
        opened = str(profile.get("emailAddress") or "").lower()
        if opened != email:
            raise MailError(f"The mailbox you allowed is {opened or 'another account'}, "
                            f"but you are signed in as {email}. Connect your own work mailbox.")
        since_months = max(0, min(int(since_months), 36))
        since = (datetime.now(UTC) - timedelta(days=30 * since_months)).date() if since_months else None
        rec = {
            "email": email, "name": display_name, "token": self.store.seal(str(tokens["refresh_token"])),
            "connected_at": time.time(), "since": since.isoformat() if since else None,
            "history_id": str(profile.get("historyId") or ""),
            "backfill": {"done": since is None, "page": None, "pages": 0, "threads": 0},
            # A mailbox connected from this release on reads attachments in its first pass;
            # only mailboxes connected before it need the one-time re-read.
            "att_backfill": {"done": True, "page": None, "threads": 0},
            "status": "connected", "error": None, "last_run": None, "last_ok": None,
            "counts": {"seen": 0, "filed": 0, "queued": 0, "skipped": {}, "errors": 0},
        }
        self.store.put_mailbox(tenant, email, rec)
        self.store.save()
        log.info("pulse_mail_connected", extra={"tenant": tenant, "mailbox": email,
                                                "since": rec["since"]})
        return self.status(tenant, email)

    # ------------------------------------------------------------------ Workspace
    async def enrol(self, tenant: str, email: str, *, since_months: int = 12, by: str = "",
                    display_name: str = "") -> dict[str, Any]:
        """An admin has this person's mailbox read through Google Workspace (domain-wide
        delegation): no consent popup, no token of theirs. Checked by opening the
        mailbox now. A mailbox the person connected themselves becomes a Workspace one
        and keeps its place (history read so far, conversations filed)."""
        email = email.lower().strip()
        if self.workspace is None or not self.workspace.configured:
            raise MailError("Google Workspace reading is not set up on this server"
                            + (f": {self.workspace.error}" if self.workspace else "") + ".")
        access = await self.workspace.token(email, GMAIL_SCOPE)
        opened = str((await self.google.profile(access)).get("emailAddress") or "").lower()
        if opened != email:
            raise MailError(f"Google opened {opened or 'another mailbox'} instead of {email}.")
        rec = self.store.mailbox(tenant, email)
        now = time.time()
        if rec is not None:
            rec.pop("token", None)
            rec.update({"auth": "workspace", "enrolled_by": by, "enrolled_at": now,
                        "status": "connected" if (rec.get("backfill") or {}).get("done") else "backfill",
                        "error": None})
            if display_name and not rec.get("name"):
                rec["name"] = display_name
        else:
            since_months = max(0, min(int(since_months), 36))
            since = (datetime.now(UTC) - timedelta(days=30 * since_months)).date() if since_months else None
            profile = await self.google.profile(access)
            rec = {
                "email": email, "name": display_name, "auth": "workspace", "token": None,
                "enrolled_by": by, "enrolled_at": now, "connected_at": now,
                "since": since.isoformat() if since else None,
                "history_id": str(profile.get("historyId") or ""),
                "backfill": {"done": since is None, "page": None, "pages": 0, "threads": 0},
                "att_backfill": {"done": True, "page": None, "threads": 0},
                "status": "connected", "error": None, "last_run": None, "last_ok": None,
                "counts": {"seen": 0, "filed": 0, "queued": 0, "skipped": {}, "errors": 0},
            }
        self.store.put_mailbox(tenant, email, rec)
        self.store.save()
        log.info("pulse_mail_enrolled", extra={"tenant": tenant, "mailbox": email, "by": by})
        return self.status(tenant, email)

    async def _access(self, rec: dict[str, Any]) -> str:
        return await access_for(rec, open_token=self.store.open_token, google=self.google,
                                workspace=self.workspace, scope=GMAIL_SCOPE)

    def disconnect(self, tenant: str, email: str) -> bool:
        gone = self.store.drop_mailbox(tenant, email)
        if gone:
            self.store.save()
            log.info("pulse_mail_disconnected", extra={"tenant": tenant, "mailbox": email})
        return gone

    def status(self, tenant: str, email: str) -> dict[str, Any]:
        rec = self.store.mailbox(tenant, email)
        if rec is None:
            return {"email": email.lower(), "connected": False, "configured": self.google.configured,
                    "engine": self.extractor.engine}
        out = {k: v for k, v in rec.items() if k != "token"}
        out["connected"] = True
        out["configured"] = self.google.configured
        out["engine"] = self.extractor.engine
        out["reading"] = f"{tenant}:{email.lower()}" in self.running
        sched = self.store.tenant(tenant).get("reading_schedule")
        out["schedule"] = describe_schedule(sched, self.config.interval_s)
        out["next_run"] = next_run(rec, time.time(), sched, self.config.interval_s)
        return out

    def coverage(self, tenant: str) -> list[dict[str, Any]]:
        return [self.status(tenant, e) for e in sorted(self.store.mailboxes(tenant))]

    # ------------------------------------------------------------------ reading
    async def run_mailbox(self, tenant: str, email: str, *, force_backfill: bool = False) -> dict[str, Any]:
        """One pass over one mailbox: the backfill's next pages (if any are left) and
        everything new since the last pass. Returns the pass's counts."""
        email = email.lower()
        rec = self.store.mailbox(tenant, email)
        if rec is None:
            raise MailError("mailbox not connected")
        key = f"{tenant}:{email}"
        if key in self.running and not self.running[key].done():
            return {"note": "already running"}
        task = asyncio.current_task()
        if task is not None:
            self.running[key] = task
        stats: dict[str, Any] = {"seen": 0, "filed": 0, "queued": 0, "skipped": {}, "errors": 0,
                                 "news_sweeps": 0, "note": "",
                                 "documents": {}}
        rec["last_run"] = time.time()
        try:
            access = await self._access(rec)
            firms = await self._firms(tenant)
            budget = self.config.max_threads_per_run
            # 0. new matching rules, or a company added / renamed / given a domain since
            #    the last pass: what waits in the queue is read again
            self._sweep_queue(tenant, email, rec, firms)
            # 1. what an earlier pass owes: threads it listed but did not reach, or
            #    could not finish (a refusal, retried up to RETRY_PASSES times) — first.
            retry = rec.setdefault("retry", {})
            thread_ids: list[str] = list(retry)
            # 2. what is new since the last pass
            new_ids, new_hist = await self._new_threads(access, rec)
            thread_ids.extend(x for x in new_ids if x not in thread_ids)
            # 3. the backfill, a few pages at a time — only while the pass has room, so
            #    what is owed never piles up past what a pass can read
            bf = rec.setdefault("backfill", {"done": True})
            if ((not bf.get("done") or force_backfill) and rec.get("since")
                    and len(thread_ids) < budget):
                bf_ids = await self._backfill_page(access, rec, pages=self.config.backfill_pages_per_run)
                thread_ids.extend(x for x in bf_ids if x not in thread_ids)
            reached = 0
            paused: str | None = None
            for tid in thread_ids[:budget]:
                reached += 1
                stats["seen"] += 1
                try:
                    await self._one_thread(tenant, email, access, tid, firms, stats)
                    retry.pop(tid, None)
                except TokenDeadError:
                    raise
                except (EngineUnavailableError, RateLimitedError) as exc:
                    # The model is down for everyone (no credit, bad key, quota): every
                    # thread would fail alike. Stop, keep this one and the rest owed
                    # WITHOUT counting a retry, and pick up from here next pass.
                    paused = str(exc)[:300]
                    retry.setdefault(tid, int(retry.get(tid, 0)))
                    stats["seen"] -= 1
                    break
                except Exception as exc:  # noqa: BLE001 - one thread never ends the pass
                    stats["errors"] += 1
                    why = f"{type(exc).__name__}: {exc}"[:300]
                    rec["last_error"] = {"at": time.time(), "thread": tid, "error": why}
                    n = int(retry.get(tid, 0)) + 1
                    if n < RETRY_PASSES:
                        retry[tid] = n
                    else:
                        retry.pop(tid, None)
                    log.warning("pulse_mail_thread_failed",
                                extra={"tenant": tenant, "mailbox": email, "thread_id": tid,
                                       "attempt": n, "error": why})
            # Everything listed but not reached is OWED, never dropped: the history
            # cursor and the backfill page have already moved past it.
            for tid in thread_ids[reached:]:
                retry.setdefault(tid, 0)
            owed = len(thread_ids) - reached + (1 if paused else 0)
            if owed > 0:
                stats["note"] = f"{owed} more conversations wait for the next pass"
            if paused:
                stats["errors"] += 1
                rec["last_error"] = {"at": time.time(), "thread": None, "error": paused}
                log.warning("pulse_mail_paused", extra={"tenant": tenant, "mailbox": email,
                                                        "owed": owed, "error": paused})
            # 4. once per mailbox connected before attachments were read: go back over the
            #    window and file the attachments of the conversations already filed.
            await self._attachment_backfill(tenant, email, access, rec, firms, stats)
            # 5. links that could not be opened before, tried again now and then
            await self._retry_fetch_list(tenant, email, stats)
            if new_hist:
                rec["history_id"] = new_hist
            rec["status"] = "connected" if rec["backfill"].get("done") else "backfill"
            if paused:
                what = ("Gmail asked PRISM to slow down" if "slow down" in paused
                        else f"the model that reads conversations is unavailable ({paused})")
                rec["error"] = (f"Paused: {what}. Nothing is lost — reading resumes from here "
                                "on the next pass.")
            else:
                rec["error"] = None
                rec["last_ok"] = time.time()
        except TokenDeadError as exc:
            rec["status"] = "reconnect"
            rec["error"] = (f"Google Workspace refused to open this mailbox: {exc}"
                            if rec.get("auth") == "workspace" or isinstance(exc, WorkspaceDeniedError)
                            else f"Google no longer accepts this mailbox's permission ({exc}). Reconnect it.")
            log.warning("pulse_mail_token_dead", extra={"tenant": tenant, "mailbox": email})
        except RateLimitedError as exc:
            rec["error"] = ("Paused: Gmail asked PRISM to slow down. Nothing is lost — reading "
                            "resumes on the next pass.")
            log.warning("pulse_mail_rate_limited", extra={"tenant": tenant, "mailbox": email,
                                                          "error": str(exc)})
        except GoogleError as exc:
            rec["error"] = f"Google could not be read: {exc}"
            stats["errors"] += 1
            log.warning("pulse_mail_run_failed", extra={"tenant": tenant, "mailbox": email,
                                                        "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - a pass that dies must say so, not vanish
            why = f"{type(exc).__name__}: {exc}"[:300]
            rec["error"] = f"The pass failed: {why}"
            rec["last_error"] = {"at": time.time(), "thread": None, "error": why}
            stats["errors"] += 1
            log.exception("pulse_mail_pass_crashed", extra={"tenant": tenant, "mailbox": email,
                                                            "error": why})
        finally:
            c = rec.setdefault("counts", {"seen": 0, "filed": 0, "queued": 0, "skipped": {}, "errors": 0})
            for k in ("seen", "filed", "queued", "errors", "news_sweeps"):
                c[k] = c.get(k, 0) + stats[k]
            for why, n in stats["skipped"].items():
                c.setdefault("skipped", {})[why] = c["skipped"].get(why, 0) + n
            cd = c.setdefault("documents", {})
            for what, n in stats["documents"].items():
                cd[what] = cd.get(what, 0) + n
            rec["last_pass"] = stats
            log.info("pulse_mail_pass", extra={"tenant": tenant, "mailbox": email, "seen": stats["seen"],
                                               "filed": stats["filed"], "queued": stats["queued"],
                                               "errors": stats["errors"], "skipped": stats["skipped"],
                                               "documents": stats["documents"],
                                               "ok": rec.get("error") is None})
            self.store.put_mailbox(tenant, email, rec)
            self.store.expire_queue(tenant, self.config.queue_days)
            self.store.expire_left_out(tenant, 30)
            with contextlib.suppress(Exception):
                self.store.save()
            self.running.pop(key, None)
        return stats

    async def _new_threads(self, access: str, rec: dict[str, Any]) -> tuple[list[str], str | None]:
        hist = rec.get("history_id")
        if hist:
            try:
                ids: set[str] = set()
                token = None
                newest = None
                for _ in range(20):
                    page, newest, token = await self.google.history(access, hist, page_token=token)
                    ids |= page
                    if not token:
                        break
                return sorted(ids), newest or hist
            except GoogleError as exc:
                if "not found" not in str(exc):
                    raise
                # history id too old (Gmail keeps about a week): list by date instead
        since = datetime.now(UTC) - timedelta(days=7)
        ids_l, _ = await self.google.list_threads(access, f"after:{_gmail_date(since)}", max_results=100)
        profile = await self.google.profile(access)
        return ids_l, str(profile.get("historyId") or "") or None

    async def _backfill_page(self, access: str, rec: dict[str, Any], *, pages: int) -> list[str]:
        bf = rec["backfill"]
        out: list[str] = []
        q = f"after:{rec['since'].replace('-', '/')}"
        for _ in range(max(1, pages)):
            ids, nxt = await self.google.list_threads(access, q, page_token=bf.get("page"), max_results=100)
            out.extend(ids)
            bf["pages"] = int(bf.get("pages") or 0) + 1
            bf["threads"] = int(bf.get("threads") or 0) + len(ids)
            bf["page"] = nxt
            if not nxt:
                bf["done"] = True
                break
        return out

    async def _one_thread(self, tenant: str, mailbox: str, access: str, thread_id: str,
                          firms: list[Firm], stats: dict[str, Any], *,
                          attachments_only: bool = False) -> None:
        raw = await self.google.thread(access, thread_id)
        t = parse_thread(raw)
        if t is None:
            self._skip(stats, "no text")
            return
        if self._news is not None and any(grokmail.BEGIN in m.body for m in t.messages):
            await self._news_sweep(tenant, t, stats)
            return
        why = skip_reason(t, self.config.internal_domains, self.config.excluded_labels,
                          self._extra_subjects)
        if why:
            self._skip(stats, why)
            self._note_left_out(tenant, mailbox, t, why)
            return
        key = t.key
        if t.legacy_key != key and self.store.conversation(tenant, key) is None and (
                self.store.conversation(tenant, t.legacy_key) is not None
                or self.store.queue(tenant).get(t.legacy_key) is not None
                or self.store.is_ignored(tenant, t.legacy_key)):
            # filed, queued or ignored before under this copy's own first message
            t.key_override = key = t.legacy_key
        async with self._turns.of(f"{tenant}:{key}"):
            await self._one_conversation(tenant, mailbox, access, t, key, firms, stats,
                                         attachments_only=attachments_only)

    async def _one_conversation(self, tenant: str, mailbox: str, access: str, t: Thread, key: str,
                                firms: list[Firm], stats: dict[str, Any], *,
                                attachments_only: bool) -> None:
        """One conversation, in its turn: what is known of it is read HERE, after any
        colleague's copy that was ahead of this one has been filed."""
        if self.store.is_ignored(tenant, key):
            self._skip(stats, "ignored")
            return
        known = self.store.conversation(tenant, key)
        if t.is_meeting_notes:
            await self._meeting_notes(tenant, mailbox, t, firms, known, stats,
                                      attachments_only=attachments_only)
            return
        last_rfc = t.last.message_id or ""
        unchanged = bool(known and (
            (known.get("last_message_id") == t.last.id and known.get("last_message_rfc") == last_rfc)
            # same conversation seen from another mailbox, nothing newer
            or (known.get("last_message_rfc") and known.get("last_message_rfc") == last_rfc)
            # every message here was filed already — from whichever mailbox: two people's
            # copies hold different messages, and that is not the conversation growing
            or (known.get("rfcs") and all(_rfc(m) in set(known["rfcs"]) for m in t.messages))
            # filed before release 388 (no message list): nothing later than what was filed
            or (not known.get("rfcs") and known.get("last_at") and _iso(t.last.date) <= known["last_at"])))
        if attachments_only and not (known and known.get("entity_id")):
            self._skip(stats, "not filed")
            return
        if unchanged or attachments_only:
            # Filed already. Its attachments may still be owed: filed before attachments
            # were read, or a filing that could not finish them (retried here).
            if (known and known.get("entity_id") and not known.get("attachments_done")
                    and self.config.attachments and self._ingest is not None):
                await self._attachments_of(tenant, mailbox, access, t, key,
                                           self._firm(firms, known), stats)
            else:
                self._skip(stats, "already filed")
            return
        match = match_thread(t, firms, self.config.internal_domains,
                             skip_domains=self._not_company_domains(tenant))
        if known and known.get("entity_id"):
            # a conversation that grew: keep the company it was filed under
            firm = next((f for f in firms if f.id == known["entity_id"]), None)
            if firm is not None:
                match = Match(firm, 1.0, "continued")
        weak = match is None or match.confidence < self.config.min_confidence
        # What the queue is told: a company the subject writes out that PRISM does not
        # have yet, or that the text names several companies.
        hint = hints(t, firms, self.config.internal_domains) if weak else Hints()
        if match is None and not hint:
            # Nothing names a company. Only personal addresses (gmail.com and the like),
            # or a service / marketing mail: not a customer conversation, so it does
            # not go to a person's queue — it is left out and counted.
            outsiders = t.outsiders(self.config.internal_domains)
            if outsiders and all(p.domain in PUBLIC_DOMAINS for p in outsiders):
                self._skip(stats, "personal address, no company named")
                self._note_left_out(tenant, mailbox, t, "personal address, no company named")
                return
            if SERVICE_SUBJECT_RX.search(t.subject):
                self._skip(stats, "service or marketing mail")
                self._note_left_out(tenant, mailbox, t, "service or marketing mail")
                return
        if weak:
            if self._from_service(tenant, t.outsiders(self.config.internal_domains)):
                # An office landlord, an expense card, a data vendor: names no company.
                self._skip(stats, "service provider")
                self._note_left_out(tenant, mailbox, t, "service provider")
                return
            self._to_queue(tenant, key, self._queue_entry(t, mailbox, match, tenant=tenant, hint=hint), stats)
            return
        assert match is not None                # not weak: a match was found
        await self.file_conversation(tenant, mailbox, t, match, known)
        stats["filed"] += 1
        await self._learn_domain(tenant, match)
        await self._attachments_of(tenant, mailbox, access, t, key, match.firm, stats)

    def _to_queue(self, tenant: str, key: str, entry: dict[str, Any], stats: dict[str, Any]) -> None:
        """Queue a conversation, or — already waiting — tell its entry what is known now
        (it grew, a company was added, the rules changed)."""
        old = self.store.queue(tenant).get(key)
        if old is None:
            entry["holders"] = holders_of(entry)
            self.store.enqueue(tenant, key, entry)
            stats["queued"] += 1
            return
        # another colleague's copy of a conversation already waiting: they hold it too
        old["holders"] = {**holders_of(old), **holders_of(entry)}
        for f in QUEUE_REFRESHED:
            old[f] = entry.get(f)
        if not old.get("rescued_by"):
            old["priority"], old["why_low"] = entry.get("priority"), entry.get("why_low")

    def _service_domains(self, tenant: str) -> set[str]:
        return self.config.service_domains | set(self.store.ignored_domains(tenant))

    def _lender_domains(self, tenant: str) -> set[str]:
        return self.config.lender_domains | set(self.store.lender_domains(tenant))

    def _not_company_domains(self, tenant: str) -> set[str]:
        """Domains that never name a customer by looking like its name."""
        return self._service_domains(tenant) | self._lender_domains(tenant)

    def _note_left_out(self, tenant: str, mailbox: str, t: Thread, why: str) -> None:
        # Waiting in the queue and now left out (new rules, a domain ignored): it leaves
        # the queue — unless a person sent it there ("This one matters"), then it stays.
        q = self.store.queue(tenant)
        for k in dict.fromkeys((t.key, t.legacy_key)):
            e = q.get(k)
            if e is not None and e.get("rescued_by"):
                return
            if e is not None:
                self.store.dequeue(tenant, k)
        if why not in LEFT_OUT_LISTED:
            return
        outsiders = t.outsiders(self.config.internal_domains)
        sender = next((m.sender for m in t.messages if m.sender.domain not in self.config.internal_domains),
                      t.first.sender)
        self.store.note_left_out(tenant, t.key, {
            "key": t.key, "mailbox": mailbox, "thread_id": t.thread_id,
            "subject": mask(t.meeting_title if t.is_meeting_notes else t.subject)[:200],
            "from": sender.email, "from_name": sender.name, "reason": why,
            "parties": [p.email for p in outsiders][:5], "messages": len(t.messages),
            "last_at": _iso(t.last.date), "at": time.time()})

    def _priority(self, tenant: str, t: Thread, match: Match | None,
                  hint: Hints | None = None) -> tuple[str, str | None]:
        """"normal" — a person should place it; "low" — shown under Probably not needed:
        a lender's mail naming no client, or one short note with no company and no files."""
        if match is not None or hint:
            return "normal", None
        doms = {p.domain for p in t.outsiders(self.config.internal_domains) if p.domain}
        business = doms - PUBLIC_DOMAINS
        files = sum(1 for m in t.messages for a in m.attachments if not a.inline) + sum(
            len(m.links) for m in t.messages)
        if business and business <= self._lender_domains(tenant) and not files:
            return "low", "a lender's mail that names no client"
        words = sum(len(m.text.split()) for m in t.messages)
        if len(t.messages) == 1 and not files and words < 40:
            return "low", "one short note, no company named, no files"
        return "normal", None

    def mark_lender(self, tenant: str, domain: str, *, by: str = "") -> int:
        """A lender's domain: its mail naming no client moves to Probably not needed."""
        domain = domain.strip().lower().lstrip("@")
        if (not domain or "." not in domain or domain in PUBLIC_DOMAINS
                or domain in self.config.internal_domains):
            raise MailError("Give a lender's own domain, such as orixindia.com.")
        self.store.lender_domains(tenant)[domain] = {"by": by, "at": time.time()}
        moved = 0
        for e in self.store.queue(tenant).values():
            doms = {str(p.get("email") or "").rsplit("@", 1)[-1].lower() for p in e.get("parties") or []}
            if (domain in doms and not e.get("suggested") and not e.get("files")
                    and doms - PUBLIC_DOMAINS <= self._lender_domains(tenant)):
                e["priority"], e["why_low"] = "low", "a lender's mail that names no client"
                moved += 1
        self.store.save()
        return moved

    def left_out_list(self, tenant: str, *, mailbox: str | None = None) -> list[dict[str, Any]]:
        rows = [dict(e) for e in self.store.left_out(tenant).values()
                if mailbox is None or mailbox in (e.get("mailboxes") or [e.get("mailbox")])]
        rows.sort(key=lambda e: e.get("last_at") or "", reverse=True)
        return rows

    async def rescue(self, tenant: str, key: str, *, by: str = "") -> dict[str, Any]:
        """A left-out conversation that matters: it goes to the review queue (Needs you)
        for a person to place on its company."""
        entry = self.store.left_out(tenant).get(key)
        if entry is None:
            raise MailError("That conversation is no longer in the Left out list.")
        rec = self.store.mailbox(tenant, entry["mailbox"])
        if rec is None:
            raise MailError("The mailbox it came from is no longer read.")
        try:
            access = await self._access(rec)
        except TokenDeadError as exc:
            raise MailError(f"The mailbox can no longer be opened ({exc}).") from None
        t = parse_thread(await self.google.thread(access, entry["thread_id"]))
        if t is None:
            raise MailError("The conversation could not be read again from Gmail.")
        t.key_override = key          # placed under the identity it was left out under
        firms = await self._firms(tenant)
        match = match_thread(t, firms, self.config.internal_domains,
                             skip_domains=self._not_company_domains(tenant))
        q = self._queue_entry(t, entry["mailbox"], match, tenant=tenant,
                              hint=hints(t, firms, self.config.internal_domains))
        q.update({"priority": "normal", "why_low": None, "rescued_by": by})
        self.store.enqueue(tenant, t.key, q)
        self.store.left_out(tenant).pop(key, None)
        self.store.save()
        return q

    def filed_list(self, tenant: str, *, mailbox: str | None = None, days: int = 30) -> list[dict[str, Any]]:
        """What the reader filed by itself, newest first: for a person to spot-check."""
        cutoff = time.time() - days * 86400
        rows = []
        for key, c in self.store.tenant(tenant).get("conversations", {}).items():
            if not c.get("entity_id") or float(c.get("filed_at") or 0) < cutoff:
                continue
            if mailbox is not None and mailbox not in (c.get("mailboxes") or []):
                continue
            if str(c.get("matched_on") or "").startswith("attached by"):
                continue                     # placed by a person, not by the reader
            rows.append({"key": key, "entity_id": c["entity_id"], "entity_name": c.get("entity_name"),
                         "subject": c.get("subject"), "kind": c.get("kind") or "email",
                         "matched_on": c.get("matched_on"), "filed_at": c.get("filed_at"),
                         "last_at": c.get("last_at"), "messages": c.get("messages"),
                         "mailboxes": c.get("mailboxes") or [], "signal": c.get("signal"),
                         "interaction_ids": c.get("interaction_ids") or []})
        rows.sort(key=lambda r: r.get("filed_at") or 0, reverse=True)
        return rows

    def _from_service(self, tenant: str, outsiders: list[Any]) -> bool:
        """Every outside party is a service provider (or a personal address next to
        one): nothing here is a customer conversation."""
        svc = self._service_domains(tenant)
        doms = {p.domain for p in outsiders if p.domain}
        return bool(doms & svc) and doms <= (svc | PUBLIC_DOMAINS)

    async def _learn_domain(self, tenant: str, match: Match) -> None:
        """Filed because the sender's domain looks like the company's name
        (inframat.in → Inframat Alloys): the domain is added to the company, so the
        next mail from it files at once."""
        if not match.how.startswith("domain looks like") or self._add_domain is None:
            return
        domain = match.how.rsplit(" ", 1)[-1]
        if domain and domain not in match.firm.domains:
            with contextlib.suppress(Exception):
                await self._add_domain(tenant, match.firm.id, domain)
                match.firm.domains.append(domain)

    def ignore_domain(self, tenant: str, domain: str, *, by: str = "") -> int:
        """Never queue mail again that comes only from ``domain`` and names no company;
        the conversations from it waiting now leave the queue. Returns how many left."""
        domain = domain.strip().lower().lstrip("@")
        if not domain or "." not in domain:
            raise MailError("Give a domain such as questoffices.com.")
        if domain in PUBLIC_DOMAINS or domain in self.config.internal_domains:
            raise MailError(f"{domain} cannot be ignored: it is a personal-mail or the firm's own domain.")
        self.store.ignored_domains(tenant)[domain] = {"by": by, "at": time.time()}
        svc = self._service_domains(tenant)
        q = self.store.queue(tenant)
        gone = [k for k, e in q.items()
                if (doms := {str(p.get("email") or "").rsplit("@", 1)[-1].lower()
                             for p in e.get("parties") or []})
                and domain in doms and doms <= (svc | PUBLIC_DOMAINS)]
        for k in gone:
            self.store.dequeue(tenant, k)
        self.store.save()
        log.info("pulse_mail_domain_ignored", extra={"tenant": tenant, "domain": domain, "by": by,
                                                     "dequeued": len(gone)})
        return len(gone)

    def unignore_domain(self, tenant: str, domain: str) -> bool:
        gone = self.store.ignored_domains(tenant).pop(domain.strip().lower().lstrip("@"), None) is not None
        if gone:
            self.store.save()
        return gone

    @staticmethod
    def _book_mark(firms: list[Firm]) -> str:
        """Changes when a company is added, renamed, or given an alias or a domain."""
        h = hashlib.sha256()
        for f in sorted(firms, key=lambda f: f.id):
            h.update("|".join([f.id, f.name, f.legal_name, *sorted(f.aliases), *sorted(f.domains)]).encode())
        return h.hexdigest()[:16]

    def _sweep_queue(self, tenant: str, email: str, rec: dict[str, Any],
                     firms: list[Firm] | None = None) -> None:
        """This mailbox's queued conversations are read again (owed, first in the next
        passes) whenever they could now be placed: once per new set of matching rules,
        and whenever the book changed — a company added under Clients or from the queue,
        renamed, or given a domain. What can now be placed is filed; what the rules now
        leave out leaves the queue; the rest stays where it is, with its guess refreshed.
        Nothing is taken off the queue here: a conversation Gmail cannot give back for a
        few passes keeps waiting for a person instead of vanishing (it used to be
        dequeued first and re-queued on reading)."""
        mark = self._book_mark(firms) if firms is not None else rec.get("book_mark")
        if int(rec.get("queue_sweep") or 0) >= QUEUE_SWEEP and rec.get("book_mark") == mark:
            return
        retry = rec.setdefault("retry", {})
        for e in self.store.queue(tenant).values():
            if e.get("mailbox") == email and e.get("thread_id"):
                retry.setdefault(str(e["thread_id"]), 0)
        rec["queue_sweep"] = QUEUE_SWEEP
        rec["book_mark"] = mark

    async def _meeting_notes(self, tenant: str, mailbox: str, t: Thread, firms: list[Firm],
                             known: dict[str, Any] | None, stats: dict[str, Any], *,
                             attachments_only: bool) -> None:
        """Gemini's notes of a meeting, filed as a MEETING interaction. Every attendee
        gets their own copy, so the meeting (title and day) is filed once; the notes'
        links (the notes document, the recording) are Evam's, never filed."""
        if known is not None or attachments_only:
            self._skip(stats, "meeting already filed" if known else "not filed")
            return
        match = match_thread(t, firms, self.config.internal_domains,
                             skip_domains=self._not_company_domains(tenant))
        weak = match is None or match.confidence < self.config.min_confidence
        if weak and not meeting_outsiders(t, self.config.internal_domains):
            # No outside invitee and no company in the title: the desk's own meeting.
            # It appears under each company its notes name (release 439) — one entry per
            # company, each keeping to that company's part. Naming none, it is left out;
            # naming a long list (a roll call of clients), it waits for a person.
            named = named_in_meeting(t, firms) if self.config.internal_meetings else []
            if 1 <= len(named) <= MEETING_NAMED_MAX:
                await self._internal_meeting(tenant, mailbox, t, named, stats)
                return
            if not named:
                self._skip(stats, "internal meeting notes")
                self._note_left_out(tenant, mailbox, t, "internal meeting notes")
                return
        if weak:
            self._to_queue(tenant, t.key, self._queue_entry(
                t, mailbox, match, tenant=tenant, hint=hints(t, firms, self.config.internal_domains)), stats)
            return
        assert match is not None
        await self.file_conversation(tenant, mailbox, t, match, None)
        stats["filed"] += 1
        stats["meetings"] = int(stats.get("meetings") or 0) + 1

    async def _internal_meeting(self, tenant: str, mailbox: str, t: Thread,
                                named: list[tuple[Firm, str]], stats: dict[str, Any]) -> None:
        """The desk's own meeting, filed once under each company its notes name. Each
        company's entry has its own identity (the meeting and the company), so a pass
        that stopped half-way files the rest next time and nothing twice."""
        meeting = t.key
        parts: list[str] = []
        for firm, name in named:
            part = Thread(t.thread_id, t.messages, key_override=hashlib.sha256(
                f"{meeting}:{firm.id}".encode()).hexdigest()[:32])
            if self.store.conversation(tenant, part.key) is None:
                await self.file_conversation(
                    tenant, mailbox, part, Match(firm, 0.6, f"named in the meeting's notes: {name}"),
                    None, only=name)
                stats["filed"] += 1
            parts.append(part.key)
        last = t.last
        # the meeting itself: every other attendee's copy finds it here, already filed
        self.store.put_conversation(tenant, meeting, {
            "kind": "meeting", "entity_id": None, "parts": parts,
            "entity_name": ", ".join(f.name for f, _ in named), "interaction_ids": [],
            "last_message_id": last.id, "last_message_rfc": last.message_id or "",
            "messages": len(t.messages), "rfcs": [_rfc(m) for m in t.messages][-RFC_MEMORY:],
            "filed_at": time.time(), "mailboxes": [mailbox], "attachments_done": True,
            "matched_on": "named in the meeting's notes", "subject": mask(t.meeting_title)[:200],
            "last_at": _iso(last.date)})
        self.store.dequeue(tenant, meeting)
        stats["meetings"] = int(stats.get("meetings") or 0) + 1

    def _sweep_sender(self, email: str) -> bool:
        domain = email.rpartition("@")[2].lower()
        return any(domain == d or domain.endswith("." + d)
                   for d in (*self.config.news_senders, *self.config.internal_domains))

    async def _news_sweep(self, tenant: str, t: Thread, stats: dict[str, Any]) -> None:
        """A thread carrying the Grok app's news sweep: handed to the news monitor, never
        filed as a conversation. The daily e-mails may thread together; each message is
        read once (the monitor keeps their ids). A sweep from anyone else is not read and
        is counted, so a spoofed or mis-sent one is seen, not silently dropped."""
        assert self._news is not None
        for m in t.messages:
            if grokmail.BEGIN not in m.body:
                continue
            if not self._sweep_sender(m.sender.email):
                self._skip(stats, "news sweep from an unexpected sender")
                log.warning("pulse_mail_sweep_sender", extra={
                    "tenant": tenant, "domain": m.sender.email.rpartition("@")[2]})
                continue
            out = await self._news(tenant, m.message_id or m.id, m.sender.email, m.body)
            if out is None or out.get("already"):
                self._skip(stats, "news sweep already read")
            else:
                stats["news_sweeps"] = int(stats.get("news_sweeps") or 0) + 1

    @staticmethod
    def _skip(stats: dict[str, Any], why: str) -> None:
        stats["skipped"][why] = stats["skipped"].get(why, 0) + 1

    @staticmethod
    def _firm(firms: list[Firm], known: dict[str, Any]) -> Firm:
        found: Firm | None = next((f for f in firms if f.id == known["entity_id"]), None)
        return found if found is not None else Firm(
            id=known["entity_id"], name=known.get("entity_name") or "")

    # ------------------------------------------------------------------ attachments
    @staticmethod
    def attachment_ref(message_rfc: str, message_id: str, index: int, filename: str, size: int) -> str:
        """One attachment's identity ACROSS mailboxes: the message's Message-ID (the
        same in every recipient's box) and the part's position, name and size."""
        msg = hashlib.sha256((message_rfc or message_id).strip().lower().encode()).hexdigest()[:24]
        part = hashlib.sha256(f"{index}|{filename}|{size}".encode()).hexdigest()[:12]
        return f"email:{msg}:{part}"

    async def _attachments_of(self, tenant: str, mailbox: str, access: str, t: Thread, key: str,
                              firm: Firm, stats: dict[str, Any]) -> None:
        """File every kept attachment of a filed conversation through the Register's
        ingest door. The Register keeps one copy per company; here we only avoid
        fetching what has been handed over before."""
        if not (self.config.attachments and self._ingest is not None):
            return
        docs = stats.setdefault("documents", {})
        failures: list[str] = []
        # Release 440: the password the customer wrote in the mail opens a locked
        # attachment. It goes to the Register with the file and is kept nowhere.
        passwords = passwords_in((m.body or m.text) for m in t.messages)
        for m in t.messages:
            from_us = m.sender.domain in self.config.internal_domains
            for i, a in enumerate(m.attachments):
                why = (keep_reason(a.filename, a.mime, a.size, inline=a.inline)
                       or evam_own_reason(a.filename, from_us=from_us))
                if why:
                    docs["left out"] = docs.get("left out", 0) + 1
                    continue
                ref = self.attachment_ref(m.message_id, m.id, i, a.filename, a.size)
                if self.store.attachment_seen(tenant, ref) and not (
                        passwords and (self.store.attachment_mark(tenant, ref) or {}).get("locked")):
                    # (a file still locked is handed in again when the conversation has
                    # a password to try — it may have come in a later mail)
                    docs["seen"] = docs.get("seen", 0) + 1
                    continue
                await self._files.acquire()      # a few files at a time, over the whole desk
                try:
                    content = (decode_b64url(a.data) if a.data
                               else await self.google.attachment(access, m.id, a.attachment_id))
                    if not content:
                        raise MailError("Gmail returned no bytes")
                    answers, left = await ingest_file(
                        self._ingest, tenant, firm.id, content, a.filename,
                        a.mime or "application/octet-stream", {
                            "kind": "email", "source_ref": ref, "account": mailbox,
                            "section": section_for(a.filename, None, [firm.name, firm.legal_name]),
                            "meta": {"subject": t.subject, "from": m.sender.email,
                                     "date": _iso(m.date), "mailbox": mailbox, "conversation": key}},
                        passwords=passwords)
                    outcomes = _count(docs, answers, left)
                    opened = sum(1 for x in answers if x.get("unlocked"))
                    if opened:
                        docs["unlocked"] = docs.get("unlocked", 0) + opened
                    still = len(answers) == 1 and not answers[0].get("unlocked") and bool(
                        ((answers[0].get("document") or {}).get("meta") or {}).get("locked")) \
                        and not is_zip(a.filename, content)
                    if still:
                        docs["locked"] = docs.get("locked", 0) + 1
                    self.store.mark_attachment(tenant, ref, {
                        **filed_as(outcomes, answers), **({"locked": True} if still else {}),
                        "entity_id": firm.id, "at": time.time()})
                except (TokenDeadError, RateLimitedError):
                    raise
                except RegisterConflict:
                    # Already filed for another company in the Register: counted and remembered,
                    # never retried against this one.
                    self.store.mark_attachment(tenant, ref, {
                        "outcome": "on another company", "entity_id": firm.id, "at": time.time()})
                    docs["on another company"] = docs.get("on another company", 0) + 1
                except Exception as exc:  # noqa: BLE001 - one file never sinks the others
                    docs["failed"] = docs.get("failed", 0) + 1
                    why = f"{a.filename}: {type(exc).__name__}: {exc}"[:200]
                    fails = self.store.tenant(tenant).setdefault("attachment_fails", {})
                    fails[ref] = int(fails.get(ref, 0)) + 1
                    if fails[ref] < RETRY_PASSES:
                        failures.append(why)
                        continue
                    # Release 440: it failed on every try. It used to be dropped with only
                    # a log line; now it is listed for a person (Review queue → Files to
                    # fetch) with the mail it came in, and not tried again.
                    fails.pop(ref, None)
                    self.store.mark_attachment(tenant, ref, {
                        "outcome": "failed", "entity_id": firm.id, "at": time.time()})
                    self._fetch_later(tenant, firm, f"mail-attachment:{ref}", ATTACHMENT_SERVICE, {
                        "mailbox": mailbox, "from": m.sender.email, "subject": t.subject,
                        "date": _iso(m.date)},
                        f"{a.filename} could not be filed after {RETRY_PASSES} tries "
                        f"({type(exc).__name__}) — ask for it again or upload it")
                finally:
                    self._files.release()
        failures += await self._links_of(tenant, mailbox, t, firm, docs)
        known = self.store.conversation(tenant, key)
        if known is not None:
            known["attachments_done"] = not failures
            self.store.put_conversation(tenant, key, known)
        if failures:
            # Raised AFTER the conversation is filed: the thread goes on the retry list,
            # and the retry files only what is still owed (the rest is remembered).
            raise MailError(f"{len(failures)} attachment(s) not filed: " + "; ".join(failures[:3]))

    # ------------------------------------------------------------------ links
    async def _links_of(self, tenant: str, mailbox: str, t: Thread, firm: Firm,
                        docs: dict[str, int]) -> list[str]:
        """The documents a filed conversation LINKS to. A Google Drive file or folder is
        opened with the mailbox owner's own Drive connection and filed like an
        attachment (as a Drive item, so the Drive reader and this agree on its
        identity). What cannot be opened goes on the Fetch list with the reason."""
        if not self.config.links:
            return []
        failures: list[str] = []
        done: set[str] = set()
        for m in t.messages:
            for link in m.links:
                if link.url in done:
                    continue
                done.add(link.url)
                where = {"subject": t.subject, "from": m.sender.email, "date": _iso(m.date),
                         "mailbox": mailbox}
                if link.kind == "external" or self._links is None or self._ingest is None:
                    self._fetch_later(tenant, firm, link.url, link.ref if link.kind == "external"
                                      else "Google Drive", where,
                                      f"PRISM cannot open {link.ref} links" if link.kind == "external"
                                      else "Drive links are not read on this server")
                    docs["to fetch"] = docs.get("to fetch", 0) + 1
                    continue
                try:
                    n_failed = await self._file_link(tenant, mailbox, firm, link.kind, link.ref,
                                                     link.url, where, docs)
                except FetchError as exc:
                    self._fetch_later(tenant, firm, link.url, "Google Drive", where, str(exc))
                    docs["to fetch"] = docs.get("to fetch", 0) + 1
                    continue
                except TokenDeadError:
                    raise
                except Exception as exc:  # noqa: BLE001 - retried with the thread
                    failures.append(f"{link.url[:80]}: {type(exc).__name__}: {exc}"[:200])
                    continue
                if n_failed:
                    failures.append(f"{n_failed} file(s) behind {link.url[:80]}")
                else:
                    self.store.drop_fetch(tenant, link.url)
        return failures

    async def _file_link(self, tenant: str, mailbox: str, firm: Firm, kind: str, ref: str,
                         url: str, where: dict[str, Any], docs: dict[str, int]) -> int:
        assert self._links is not None and self._ingest is not None
        access, items = await self._links.items(tenant, mailbox, kind, ref)
        seen = self.store.tenant(tenant).setdefault("drive_files", {})
        failed = 0
        for item in items:
            version = version_of(item)
            known = seen.get(item["id"])
            if known and known.get("v") == version and known.get("entity_id") == firm.id:
                docs["seen"] = docs.get("seen", 0) + 1
                continue
            mime = str(item.get("mimeType") or "")
            name = str(item.get("name") or "")
            shown = name + (EXPORTS[mime][1] if mime in EXPORTS and not name.lower().endswith(
                EXPORTS[mime][1]) else "")
            why = keep_reason(shown, EXPORTS.get(mime, (mime, ""))[0], int(item.get("size") or 0))
            if why:
                docs["left out"] = docs.get("left out", 0) + 1
                continue
            try:
                content, fname, fmime = await self._links.content(access, item)
                answers, left = await ingest_file(self._ingest, tenant, firm.id, content, fname, fmime, {
                    "kind": "drive", "source_ref": f"drive:{item['id']}:{version}"[:300],
                    "item_key": f"drive:{item['id']}", "account": mailbox,
                    "section": section_for(fname, None, [firm.name, firm.legal_name]),
                    "meta": {**where, "via": "link in an e-mail", "link": item.get("webViewLink") or url}})
            except TokenDeadError:
                raise
            except Exception:  # noqa: BLE001 - counted; the thread is retried
                failed += 1
                docs["failed"] = docs.get("failed", 0) + 1
                continue
            outcomes = _count(docs, answers, left)
            seen[item["id"]] = {"v": version, "entity_id": firm.id,
                                **filed_as(outcomes, answers),
                                "at": time.time()}
        return failed

    def _fetch_later(self, tenant: str, firm: Firm, url: str, service: str,
                     where: dict[str, Any], reason: str) -> None:
        self.store.put_fetch(tenant, url, {
            "entity_id": firm.id, "entity_name": firm.name, "url": url, "service": service,
            "reason": reason, "mailbox": where.get("mailbox"), "who": where.get("from"),
            "subject": where.get("subject"), "date": where.get("date")})

    async def _retry_fetch_list(self, tenant: str, mailbox: str, stats: dict[str, Any], *,
                                limit: int = 20, every_s: int = 6 * 3600) -> None:
        """Google links that could not be opened are tried again now and then — the
        person may have connected Drive since, or the sender shared the file."""
        if not (self.config.links and self._links is not None and self._ingest is not None):
            return
        from app.docs.links import classify

        now = time.time()
        due = [e for e in self.store.fetch_list(tenant)
               if e.get("mailbox") == mailbox and e.get("service") == "Google Drive"
               and now - float(e.get("last_try") or 0) >= every_s][:limit]
        docs = stats.setdefault("documents", {})
        for e in due:
            link = classify(e["url"])
            if link is None or link.kind == "external":
                continue
            e["last_try"] = now
            e["tries"] = int(e.get("tries") or 0) + 1
            firm = Firm(id=e["entity_id"], name=e.get("entity_name") or "")
            try:
                failed = await self._file_link(tenant, mailbox, firm, link.kind, link.ref, e["url"],
                                               {k: e.get(k) for k in ("subject", "date", "mailbox")}
                                               | {"from": e.get("who")}, docs)
            except FetchError as exc:
                e["reason"] = str(exc)
                continue
            except TokenDeadError:
                raise
            except Exception:  # noqa: BLE001, S112 - stays on the list
                continue
            if not failed:
                self.store.drop_fetch(tenant, e["url"])

    async def _attachment_backfill(self, tenant: str, email: str, access: str, rec: dict[str, Any],
                                   firms: list[Firm], stats: dict[str, Any]) -> None:
        if not (self.config.attachments and self._ingest is not None and rec.get("since")):
            return
        ab = rec.get("att_backfill")
        if ab is None:          # connected before this release: owed one re-read
            ab = rec["att_backfill"] = {"done": False, "page": None, "threads": 0}
        if ab.get("done"):
            return
        q = f"after:{rec['since'].replace('-', '/')}"
        budget = self.config.attachment_backfill_threads
        while budget > 0:
            ids, nxt = await self.google.list_threads(access, q, page_token=ab.get("page"),
                                                      max_results=min(100, budget))
            for n_done, tid in enumerate(ids):
                try:
                    await self._one_thread(tenant, email, access, tid, firms, stats,
                                           attachments_only=True)
                except TokenDeadError:
                    raise
                except RateLimitedError:
                    # Keep this page's rest owed (the normal pass files what is still
                    # due) and stop; the page itself is done.
                    for owed in ids[n_done:]:
                        rec.setdefault("retry", {}).setdefault(owed, 0)
                    ab["threads"] = int(ab.get("threads") or 0) + n_done
                    ab["page"] = nxt
                    if not nxt:
                        ab["done"] = True
                    raise
                except Exception as exc:  # noqa: BLE001 - a thread that fails is retried
                    stats["errors"] += 1
                    rec.setdefault("retry", {})[tid] = int(rec.get("retry", {}).get(tid, 0))
                    log.warning("pulse_mail_attachments_failed",
                                extra={"tenant": tenant, "mailbox": email, "thread_id": tid,
                                       "error": f"{type(exc).__name__}: {exc}"[:300]})
            budget -= len(ids)
            ab["threads"] = int(ab.get("threads") or 0) + len(ids)
            ab["page"] = nxt
            if not nxt:
                ab["done"] = True
                break

    def _queue_entry(self, t: Thread, mailbox: str, match: Match | None, *,
                     tenant: str | None = None, hint: Hints | None = None) -> dict[str, Any]:
        outsiders = (meeting_outsiders(t, self.config.internal_domains) if t.is_meeting_notes
                     else t.outsiders(self.config.internal_domains))
        return {
            "key": t.key, "mailbox": mailbox, "thread_id": t.thread_id,
            "subject": f"Meeting: {t.meeting_title}" if t.is_meeting_notes else t.subject,
            "kind": "meeting" if t.is_meeting_notes else "email",
            "first_at": _iso(t.first.date), "last_at": _iso(t.last.date), "messages": len(t.messages),
            "parties": [{"email": p.email, "name": p.name} for p in outsiders][:8],
            "excerpt": mask(re.sub(r"\s+", " ", t.last.text)[:300]),
            "text": mask(t.text(4000)),
            "suggested": ({"entity_id": match.firm.id, "name": match.firm.name,
                           "confidence": match.confidence, "how": match.how} if match else None),
            # a company the subject writes out that PRISM does not have; several named
            "named": list(hint.named) if hint else [],
            "several": list(hint.several) if hint else [],
            "files": sum(1 for m in t.messages for a in m.attachments if not a.inline)
            + sum(len(m.links) for m in t.messages),
            **dict(zip(("priority", "why_low"),
                       self._priority(tenant, t, match, hint) if tenant else ("normal", None),
                       strict=True)),
            "queued_at": time.time(),
        }

    # ------------------------------------------------------------------ filing
    async def file_conversation(self, tenant: str, mailbox: str, t: Thread, match: Match,
                                known: dict[str, Any] | None, *, only: str = "") -> dict[str, Any]:
        firm = match.firm
        meeting = t.is_meeting_notes
        async with self._sem:
            # ``only``: the desk's own meeting — the note keeps to this company's part
            note = await (self.extractor.note(t, firm.name, meeting=meeting, only=only) if only
                          else self.extractor.note(t, firm.name, meeting=meeting))
        # Account numbers, Aadhaar, OTPs and passwords never reach the timeline.
        note = mask_deep(note)
        subject_type, subject_id = await self._subject(tenant, firm.id)
        last = t.last
        if meeting:
            outsiders = meeting_outsiders(t, self.config.internal_domains)
            direction = "Outbound" if outsiders else "Internal"
        else:
            outsiders = t.outsiders(self.config.internal_domains)
            direction = "Inbound" if last.sender.domain not in self.config.internal_domains else "Outbound"
        # The outside party, never one of ours: the model's name is kept unless it is
        # an insider's, else the first outsider's name or address.
        insiders = {p.name.lower() for p in t.insiders(self.config.internal_domains) if p.name}
        named = note.get("counterparty_name")
        contact = named if named and named.lower() not in insiders else (
            outsiders[0].name or outsiders[0].email if outsiders else None)
        continued = bool(known and known.get("interaction_ids"))
        lines = [note["summary"]]
        for label, k in (("Discussed", "discussed"), ("Decisions", "decisions"),
                         ("Asks", "asks"), ("Amounts and terms", "amounts")):
            if note.get(k):
                lines.append(f"{label}: " + "; ".join(note[k]))
        if note.get("evidence_quote"):
            lines.append(f'Quote: "{note["evidence_quote"]}"')
        if note.get("signal") and note["signal"] != "NONE":
            lines.append(f"Signal {note['signal']}: {note.get('signal_reason') or ''}".strip())
        if meeting:
            lines.append(f"Meeting \u201c{t.meeting_title}\u201d on {t.first.date.strftime('%d %b %Y')} "
                         f"\u00b7 from Gemini's meeting notes in the mailbox of {mailbox}")
        else:
            lines.append(f"From the mailbox of {mailbox} · {len(t.messages)} message(s), "
                         f"{t.first.date.strftime('%d %b %Y')} to {last.date.strftime('%d %b %Y')}"
                         + (" · continues an earlier filing" if continued else ""))
        source_ref = f"mail:{t.key[:16]}:{(last.message_id or last.id)[:60]}"[:200]
        payload = {
            "subject_type": subject_type, "subject_id": subject_id,
            "interaction_type": MEETING_TYPE if meeting else INTERACTION_TYPE, "direction": direction,
            "occurred_at": _iso(t.first.date if meeting else last.date),
            "summary": (("Re: " if continued else "") + note["summary"])[:300],
            "notes": "\n".join(lines), "performed_by": mailbox, "contact_name": contact,
            "next_action": note.get("next_step"), "next_action_date": note.get("next_step_date"),
            "attendees": [{"name": p.name, "email": p.email} for p in (
                [*t.insiders(self.config.internal_domains), *outsiders] if meeting else t.parties())][:20],
            "key_intel": note, "source": "Email", "source_ref": source_ref,
            "meta": {"conversation": t.key, "thread_id": t.thread_id, "mailbox": mailbox,
                     "subject": t.meeting_title if meeting else t.subject,
                     "kind": "meeting notes" if meeting else "email",
                     "matched_on": match.how, "confidence": match.confidence,
                     "engine": self.extractor.engine, "messages": [m.id for m in t.messages]},
        }
        tail = hashlib.sha256((last.message_id or last.id).encode()).hexdigest()[:16]
        idem = f"pulse:mail:{tenant}:{t.key}:{tail}"
        row = await self._file(tenant, idem, payload)
        if note.get("signal") in ("RED", "AMBER", "GREEN"):
            with contextlib.suppress(Exception):
                await self._intel(tenant, idem + ":intel", {
                    "entity_id": firm.id, "intel_type": "Email",
                    "source": f"PULSE:mail:{mailbox}", "signal": note["signal"],
                    "title": (f"Meeting: {t.meeting_title}" if meeting else f"E-mail: {t.subject}")[:400],
                    "summary": note.get("signal_reason") or note["summary"],
                    "observed_at": _iso(last.date),
                    "payload": {"conversation": t.key, "interaction_id": row.get("id"),
                                "evidence": note.get("evidence_quote"), "mailbox": mailbox}})
        record = {
            "entity_id": firm.id, "entity_name": firm.name, "subject_type": subject_type,
            "subject_id": subject_id, "last_message_id": last.id,
            "last_message_rfc": last.message_id or "", "messages": len(t.messages),
            "interaction_ids": list(dict.fromkeys([*(known or {}).get("interaction_ids", []),
                                                   row.get("id")])),
            # every message filed, from every mailbox (hashed): "nothing new" is decided on these
            "rfcs": list(dict.fromkeys([*((known or {}).get("rfcs") or []),
                                        *(_rfc(m) for m in t.messages)]))[-RFC_MEMORY:],
            "filed_at": time.time(), "mailboxes": sorted({*((known or {}).get("mailboxes") or []), mailbox}),
            "signal": note.get("signal"), "matched_on": match.how,
            "subject": mask(t.meeting_title if meeting else t.subject)[:200], "last_at": _iso(last.date),
        }
        if meeting:
            record["kind"] = "meeting"
            record["attachments_done"] = True     # the notes' links are never filed
        self.store.put_conversation(tenant, t.key, record)
        self.store.dequeue(tenant, t.key)
        return row

    # ------------------------------------------------------------------ the queue
    def queue(self, tenant: str, *, mailbox: str | None = None) -> list[dict[str, Any]]:
        items = [dict(e) for e in self.store.queue(tenant).values()
                 if mailbox is None or mailbox.lower() in holders_of(e)]
        for e in items:
            e.pop("text", None)
            e["holders"] = sorted(holders_of(e))     # who holds it; not their thread ids
        items.sort(key=lambda e: e.get("last_at") or "", reverse=True)
        return items

    async def attach(self, tenant: str, key: str, entity_id: str, *, by: str,
                     add_domain: bool = False) -> dict[str, Any]:
        """A person placed a queued conversation on a company: file it now, and if
        asked, teach the Register the outside domain so the next one files itself."""
        entry = self.store.queue(tenant).get(key)
        if entry is None:
            raise MailError("that conversation is no longer in the queue")
        firms = await self._firms(tenant)
        firm = next((f for f in firms if f.id == entity_id), None)
        if firm is None:
            raise MailError("no such company")
        # Read again from the mailbox of whoever is placing it, else the one whose pass
        # queued it, else any colleague's that still holds it and can be opened.
        held = holders_of(entry)
        order = [m for m in (by.lower(), str(entry.get("mailbox") or "").lower()) if m in held]
        order += [m for m in held if m not in order]
        t, source, access, why = None, "", "", "the mailbox this came from is no longer connected"
        for m in order:
            rec = self.store.mailbox(tenant, m)
            if rec is None or rec.get("status") == "reconnect":
                continue
            try:
                access = await self._access(rec)
                t = parse_thread(await self.google.thread(access, held[m]))
            except TokenDeadError as exc:
                why = f"the mailbox can no longer be opened ({exc})"
                continue
            except GoogleError as exc:
                if m == order[-1]:
                    raise
                why = f"the conversation could not be read again from Gmail ({exc})"
                continue
            if t is not None:
                source = m
                break
            why = "the conversation could not be read again from Gmail"
        if t is None:
            raise MailError(why)
        t.key_override = key          # filed under the identity it waited under
        if add_domain and self._add_domain is not None:
            outsiders = (meeting_outsiders(t, self.config.internal_domains) if t.is_meeting_notes
                         else t.outsiders(self.config.internal_domains))
            for p in outsiders:
                d = p.domain
                # A lender's or a service provider's domain is never one client's: its mail
                # is about many companies (placing one conversation teaches nothing).
                if d and d not in firm.domains and d not in PUBLIC_DOMAINS \
                        and d not in self._not_company_domains(tenant):
                    await self._add_domain(tenant, firm.id, d)
                    firm.domains.append(d)
                    break
        row = await self.file_conversation(tenant, source, t,
                                           Match(firm, 1.0, f"attached by {by}"), None)
        with contextlib.suppress(MailError):   # a file that fails is retried with the thread
            await self._attachments_of(tenant, source, access, t, t.key, firm,
                                       {"documents": {}})
        self.store.save()
        return row

    def ignore(self, tenant: str, key: str) -> bool:
        gone = self.store.dequeue(tenant, key) is not None
        self.store.ignore(tenant, key)
        self.store.save()
        return gone

    # ------------------------------------------------------------------ the loop
    async def run_tenant(self, tenant: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for email, rec in self.store.mailboxes(tenant).items():
            if rec.get("status") == "reconnect":
                continue
            out[email] = await self.run_mailbox(tenant, email)
        return out

    async def loop(self, *, tick_seconds: float = 60.0) -> None:
        last: dict[str, float] = {}
        while True:
            for tenant in self.tenants:
                now = time.time()
                due = [e for e, r in self.store.mailboxes(tenant).items()
                       if _due(r, now, self.config.interval_s,
                               self.store.tenant(tenant).get("reading_schedule"))]
                for email in due:
                    with contextlib.suppress(Exception):
                        await self.run_mailbox(tenant, email)
                last[tenant] = now
            await asyncio.sleep(tick_seconds)
