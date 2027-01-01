"""The Drive reader: each analyst's folder per customer, filed in the Data Register.

A person connects their Drive once (read-only) and names the folder that holds one
folder per customer — in My Drive or on a Shared Drive. Every pass (hourly):

1. each folder directly inside it is matched to a company: by a mapping a person made
   before, else by name (the client master's name, legal name, code or a news alias).
   A folder whose name does not clearly name one company waits in the review queue
   until someone maps it — once; the mapping is kept by folder id, so renaming the
   folder later changes nothing;
2. each mapped folder is walked (subfolders too, a few levels deep) and every file not
   seen in this version is handed to the Register's ingest door with its Drive
   identity (``drive:<fileId>:<version>``). The Register keeps one copy per company:
   the same file emailed earlier, or visible in two analysts' Drives, is LINKED, not
   copied; an edited file becomes a new VERSION of its document.

A file is downloaded only when it is new or changed: the version each file was filed
at is remembered (shared by everyone — a folder two people can see is read once).
Google Docs, Sheets and Slides are exported (PDF / xlsx). Nothing is ever written to
Drive. A file deleted in Drive stays in the Register: the register is the record.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from evam_register_client.errors import ConflictError as RegisterConflict

from app.docs.archive import filed_as, ingest_file
from app.docs.classify import folders_say, keep_reason, section_for
from app.drive.google import EXPORTS, FOLDER, SCOPE, SHORTCUT, GoogleDrive, folder_id_from, version_of
from app.google_workspace import Workspace, WorkspaceDeniedError, access_for
from app.google_workspace import due as _due
from app.mail.google import GoogleError, GoogleMail, TokenDeadError
from app.mail.match import _CORP_RX, Firm, Match, _norm, _short_names
from app.mail.store import MailStore
from app.reading_schedule import describe as describe_schedule
from app.reading_schedule import next_run
from app.turns import Turns

log = logging.getLogger("pulse.drive")

FirmsFn = Callable[[str], Awaitable[list[Firm]]]
IngestFn = Callable[[str, str, bytes, str, str, dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass
class DriveConfig:
    interval_s: int = 3600
    max_files_per_run: int = 300
    max_depth: int = 5
    # How many files are downloaded and handed in at the same moment, over EVERY person's
    # Drive together (release 442). Thirty passes start side by side on the day the desk
    # connects, and a file may be 50 MB: without a cap they would all be in memory at once.
    files_at_once: int = 4
    min_confidence: float = 0.75


class DriveError(RuntimeError):
    pass


# Folders that are not customers: the register's own logs, prospect lists (many
# customers in one sheet), the unidentified pile, archives and templates.
SKIP_RX = re.compile(r"\bregister\b|processing logs?|prospect lists?|pending identification|"
                     r"\breview\b|\barchives?\b|\btemplates?\b|\bformats?\b|^\s*_|\bold\b|"
                     r"\btrash\b|\bpersonal\b|^\s*(untitled|new) folder\b|^\s*copy of\b", re.I)
# Folders that HOLD customers rather than being one ("01 Customer Groups",
# "02 Standalone Companies", "03 Asset Markets Transactions", "Clients", …).
# Folders named for a KIND of document or a deal STAGE, with the customers inside them
# ("NDA's / Oxyzo", "Mandate letters / Mukka", "Progressed Deals / Syndication / WOG").
# Read only when the name matches no company.
TYPE_RX = re.compile(r"\b(nda'?s?|non.?disclosure|mandates?|credit|cam|mom|minutes|meetings?|"
                     r"site visits?|visit reports?|reports?|letters?|agreements?|sanctions?|"
                     r"term sheets?|kyc|financials?|legal|progressed|syndication|"
                     r"lending|leasing|assets?|deals?|pipeline|closed|live|active|disbursed|"
                     r"rejected|dropped|onboarding|proposals?|teasers?|information memorandum|"
                     r"due diligence|valuations?|monitoring|own ?book|our book|book|portfolio|"
                     r"progressed deals?|"
                     r"pipeline deals?|sanctioned|live deals?|closed deals?)\b", re.I)
# Progressed Deals holds the deals by BOOK: "Own Book" — Evam lends itself (a lending
# deal); "Syndication" — a platform deal, arranged with other lenders. Every company
# folder under one carries its book onto the waiting list and its documents.
BOOKS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(own ?book|our book|lending)\b", re.I), "own_book"),
    (re.compile(r"\bsyndicat", re.I), "syndication"),
)


def book_of(trail: list[str]) -> str | None:
    """The book a folder sits in: the nearest "Own Book" / "Syndication" above it."""
    for seg in reversed(trail):
        for rx, book in BOOKS:
            if rx.search(seg or ""):
                return book
    return None


CONTAINER_RX = re.compile(r"\b(customer groups?|customers|clients|standalone|companies|groups|"
                          r"asset markets?|transactions|deals|prospects|portfolio|borrowers|"
                          r"live cases|closed cases)\b", re.I)


def match_folder(name: str, firms: list[Firm]) -> Match | None:
    """Which company a customer folder is named after.
      0.95  the folder name IS the company's name, legal name (without Pvt Ltd…), alias or code
      0.80  the folder name contains exactly one company's name (or the name contains the folder's)
    Two companies equally good → the better is returned at 0.6 (a person decides)."""
    # The standard names a company folder "Legal Name [CODE]": the code in brackets is
    # the exact key, whatever the spelling of the name before it.
    bracket = re.search(r"\[([^\]]{2,60})\]", name or "")
    if bracket:
        code = _norm(bracket.group(1))
        hits = [f for f in firms if f.code and _norm(f.code) == code]
        if len(hits) == 1:
            return Match(hits[0], 0.95, f"code [{hits[0].code}] in the folder name")
        name = (name[: bracket.start()] + name[bracket.end():]).strip()
    n = _norm(_CORP_RX.sub("", name))
    raw = _norm(name)
    if not n:
        return None
    exact: list[Match] = []
    partial: list[tuple[int, Match]] = []
    for f in firms:
        names = set(_short_names(f)) | {_norm(f.name), _norm(_CORP_RX.sub("", f.name))}
        names.discard("")
        if (f.code and _norm(f.code) in (n, raw)) or n in names or raw in names:
            exact.append(Match(f, 0.95, f"folder name = {f.name}"))
            continue
        for x in names:
            if len(x) >= 5 and (f" {x} " in f" {n} " or f" {n} " in f" {x} "):
                partial.append((len(x), Match(f, 0.80, f"folder name contains {x}")))
                break
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        return Match(exact[0].firm, 0.6, "folder name fits several companies")
    if not partial:
        return _close_match(name, firms)
    partial.sort(key=lambda p: p[0], reverse=True)
    best = partial[0]
    if len(partial) > 1 and partial[1][0] == best[0] and partial[1][1].firm.id != best[1].firm.id:
        return Match(best[1].firm, 0.6, "folder name fits several companies")
    return best[1]


# Words people add to a folder name that say nothing about the company.
_FOLDER_NOISE_RX = re.compile(r"\b(documents?|docs?|data|files?|folder|updated|update|new|latest|final|"
                              r"copy|old|details|papers?|india|group|services?)\b|[_\-]\d+$", re.I)


def _compact(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _close_match(name: str, firms: list[Firm]) -> Match | None:
    """Spacing, typos and extra words: "Sri Chakra polyplast" = Srichakra Polyplast,
    "CheckPower" = Chek Power, "INDENTIFYPLUS DELIVERY SERVICE" = Identifyplus Delivery
    Services, "Aapaavani New Updated" = Aapaavani Environmental Solutions. Close enough
    and only one company → filed (0.85, or 0.80 for a name inside a name); otherwise the
    best guess is offered to a person (0.6)."""
    from difflib import SequenceMatcher

    from app.mail.match import _COMMON_FIRST

    c = _compact(_FOLDER_NOISE_RX.sub(" ", _CORP_RX.sub(" ", name)))
    if len(c) < 5 or c in _COMMON_FIRST:
        return None
    scored: list[tuple[float, str, Firm]] = []
    for f in firms:
        best = 0.0
        how = ""
        # a name in brackets is the company's other name: "ANV Web Ventures (RidEV)"
        extra = re.findall(r"\(([^)]{3,40})\)", f"{f.name} {f.legal_name}")
        for raw in {f.name, f.legal_name, *f.aliases, f.code, *extra}:
            k = _compact(_FOLDER_NOISE_RX.sub(" ", _CORP_RX.sub(" ", raw or "")))
            if len(k) < 4:
                continue
            if k == c:
                best, how = 1.0, raw
                break
            if ((c in k or k in c) and min(len(c), len(k)) >= 5
                    and min(len(c), len(k)) / max(len(c), len(k)) >= 0.3):
                if best < 0.9:
                    best, how = 0.9, raw
                continue
            r = SequenceMatcher(None, c, k).ratio()
            if r > best:
                best, how = r, raw
        if best >= 0.78:
            scored.append((best, how, f))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    top, how, firm = scored[0]
    rival = next((x for x in scored[1:] if x[2].id != firm.id), None)
    if rival is not None and rival[0] >= top - 0.03:
        return Match(firm, 0.6, f"folder name is close to several companies ({firm.name}, {rival[2].name})")
    if top >= 1.0:
        return Match(firm, 0.95, f"folder name = {how} (spacing)")
    if top >= 0.92:
        return Match(firm, 0.85, f"folder name is close to {how}")
    if top >= 0.9:
        return Match(firm, 0.80, f"folder name contains {how}" if len(c) < len(_compact(how))
                     else f"{how} is in the folder name")
    return Match(firm, 0.6, f"folder name is like {how}")


# A subfolder named for a kind of document: its parent is ONE company's folder.
DOC_FOLDER_RX = re.compile(
    r"^\s*[\d.\-_ ]*(company kyc|individual kyc|kyc|financials?|financial statements?|audited|provisional|"
    r"bank ?statements?|banking|itr|income tax|gst( returns?)?|ppa|net ?worth( certificates?)?|"
    r"cma|projections?|dpr|land( documents?)?|legal|sanctions?|agreements?|stock statements?|cibil|"
    r"bureau|tax|compliance|promoters?|directors?|security|valuations?|cam|mom|minutes|"
    r"additional docs?|other docs?|others?|ratings?|credit rating|insurance|approvals?|business|operations|"
    r"projects?|funding|analyst|credit appraisal|monitoring|collections?|general correspondence|"
    r"meetings?|corporate documents?)\b[\w &,]{0,32}$",
    re.I)

_version = version_of


def owners_of(entry: dict[str, Any]) -> list[str]:
    """Everyone whose Drive shows a waiting folder (a shared folder sits in each
    colleague's Drive): any of them may say whose it is. Entries queued before release
    439 name one owner."""
    return list(entry.get("owners") or ([entry["owner"]] if entry.get("owner") else []))


class DriveReader:
    def __init__(self, store: MailStore, google: GoogleMail, drive: GoogleDrive, firms: FirmsFn,
                 ingest: IngestFn, config: DriveConfig, tenants: list[str], *,
                 workspace: Workspace | None = None) -> None:
        self.store = store
        self.workspace = workspace
        self.google = google
        self.drive = drive
        self._firms = firms
        self._ingest = ingest
        self.config = config
        self.tenants = [t.upper() for t in tenants]
        self.running: dict[str, asyncio.Task] = {}
        # the same shared folder sits in every colleague's Drive and their passes run
        # side by side: a file is fetched by one of them, the rest find it filed
        self._turns = Turns()
        self._files = asyncio.Semaphore(max(1, config.files_at_once))

    # ------------------------------------------------------------------ memory
    def _sec(self, tenant: str, name: str) -> dict[str, Any]:
        t = self.store.tenant(tenant)
        return t.setdefault(name, {})

    def drives(self, tenant: str) -> dict[str, dict[str, Any]]:
        return self._sec(tenant, "drives")

    # ------------------------------------------------------------------ connect
    async def _resolve_root(self, access: str, folder: str) -> dict[str, Any]:
        fid = folder_id_from(folder)
        if not fid:
            raise DriveError("Paste the link of the Drive folder that holds your customer "
                             "folders (it looks like https://drive.google.com/drive/folders/…).")
        try:
            item = await self.drive.file(access, fid)
        except GoogleError as exc:
            if "not found" in str(exc):
                raise DriveError("That folder cannot be opened with your Google account — "
                                 "check the link, and that it is shared with you.") from None
            raise
        if item.get("mimeType") != FOLDER or item.get("trashed"):
            raise DriveError(f"“{item.get('name') or fid}” is not a folder.")
        return {"id": item["id"], "name": item.get("name") or "", "drive_id": item.get("driveId"),
                "link": item.get("webViewLink")}

    async def connect(self, tenant: str, email: str, code: str, folder: str = "", *,
                      display_name: str = "", folders: list[str] | None = None,
                      only: bool = False) -> dict[str, Any]:
        """Connect the Drive. Folders may come now (a pasted link, or ids from Google's
        picker) or right after — until one is chosen, nothing is read. ``only``: the
        folders given REPLACE the ones read before (e.g. just "Progressed Deals")."""
        email = email.lower().strip()
        held = self.drives(tenant).get(email)
        if held is not None and held.get("auth") == "workspace":
            raise DriveError("Your Drive is already read through Google Workspace (set up by "
                             f"{held.get('enrolled_by') or 'an admin'}). Add folders below instead.")
        tokens = await self.google.exchange_code(code, scope=SCOPE, what="Drive read-only access")
        access = str(tokens["access_token"])
        who = str((await self.drive.whoami(access)).get("emailAddress") or "").lower()
        if who != email:
            raise DriveError(f"The Drive you allowed is {who or 'another account'}, but you are "
                             f"signed in as {email}. Connect your own work Drive.")
        wanted = [f for f in [folder, *(folders or [])] if str(f or "").strip()]
        before = self.drives(tenant).get(email)
        # A RECONNECT keeps the folders and counts it had; new ones are added.
        roots: list[dict[str, Any]] = self.roots_of(before) if before and not (only and wanted) else []
        for f in wanted[:10]:
            r = await self._resolve_root(access, f)
            if all(x["id"] != r["id"] for x in roots) and len(roots) < 10:
                roots.append(r)
        if before is not None:
            before.update({"token": self.store.seal(str(tokens["refresh_token"])), "status": "connected",
                           "error": None, "roots": roots, "root": roots[0] if roots else None,
                           "name": display_name or before.get("name", "")})
            self.store.save()
            log.info("pulse_drive_reconnected", extra={"tenant": tenant, "drive": email})
            return self.status(tenant, email)
        self.drives(tenant)[email] = {
            "email": email, "name": display_name, "token": self.store.seal(str(tokens["refresh_token"])),
            "connected_at": time.time(), "root": roots[0] if roots else None, "roots": roots,
            "status": "connected", "error": None,
            "last_run": None, "last_ok": None,
            "counts": {"files": 0, "documents": {}, "skipped": {}, "errors": 0},
        }
        self.store.save()
        log.info("pulse_drive_connected", extra={"tenant": tenant, "drive": email,
                                                 "folders": [r["id"] for r in roots]})
        return self.status(tenant, email)

    async def _access(self, rec: dict[str, Any]) -> str:
        return await access_for(rec, open_token=self.store.open_token, google=self.google,
                                workspace=self.workspace, scope=SCOPE)

    async def enrol(self, tenant: str, email: str, folders: list[str], *, by: str = "",
                    display_name: str = "", only: bool = False) -> dict[str, Any]:
        """An admin has this person's Drive read through Google Workspace, with the
        folders the admin names (links). A Drive the person connected themselves becomes
        a Workspace one and keeps its folders; the new ones are added."""
        email = email.lower().strip()
        if self.workspace is None or not self.workspace.configured:
            raise DriveError("Google Workspace reading is not set up on this server"
                             + (f": {self.workspace.error}" if self.workspace else "") + ".")
        access = await self.workspace.token(email, SCOPE)
        who = str((await self.drive.whoami(access)).get("emailAddress") or "").lower()
        if who != email:
            raise DriveError(f"Google opened the Drive of {who or 'another account'} instead of {email}.")
        rec = self.drives(tenant).get(email)
        given = [x for x in folders if str(x or "").strip()]
        roots = self.roots_of(rec) if rec and not (only and given) else []
        for f in given[:10]:
            try:
                r = await self._resolve_root(access, f)
            except DriveError as exc:
                raise DriveError(f"{email}: {exc}".replace("your Google account", "their Google account")
                                 .replace("shared with you", "shared with them")) from None
            if all(x["id"] != r["id"] for x in roots):
                if len(roots) >= 10:
                    raise DriveError("At most 10 folders per person.")
                roots.append(r)
        now = time.time()
        if rec is not None:
            rec.pop("token", None)
            rec.update({"auth": "workspace", "enrolled_by": by, "enrolled_at": now, "status": "connected",
                        "error": None, "roots": roots, "root": roots[0] if roots else None})
        else:
            self.drives(tenant)[email] = {
                "email": email, "name": display_name, "auth": "workspace", "token": None,
                "enrolled_by": by, "enrolled_at": now, "connected_at": now,
                "root": roots[0] if roots else None, "roots": roots,
                "status": "connected", "error": None, "last_run": None, "last_ok": None,
                "counts": {"files": 0, "documents": {}, "skipped": {}, "errors": 0},
            }
        self.store.save()
        log.info("pulse_drive_enrolled", extra={"tenant": tenant, "drive": email, "by": by,
                                                "folders": [r["id"] for r in roots]})
        return self.status(tenant, email)

    async def set_folder(self, tenant: str, email: str, folder: str) -> dict[str, Any]:
        rec = self.drives(tenant).get(email.lower())
        if rec is None:
            raise DriveError("Drive not connected.")
        access = await self._access(rec)
        root = await self._resolve_root(access, folder)
        rec["root"], rec["roots"] = root, [root]
        self.store.save()
        return self.status(tenant, email)

    @staticmethod
    def roots_of(rec: dict[str, Any]) -> list[dict[str, Any]]:
        return list(rec.get("roots") or ([rec["root"]] if rec.get("root") else []))

    async def add_folder(self, tenant: str, email: str, folder: str) -> dict[str, Any]:
        """Another folder of customers (a second Shared Drive, a team's intake folder)."""
        return await self.add_folders(tenant, email, [folder], strict=True)

    async def add_folders(self, tenant: str, email: str, folders: list[str], *,
                          strict: bool = False) -> dict[str, Any]:
        """Folders chosen in Google's picker (several at once) or pasted. One already
        read is passed over (refused when it is the only one, ``strict``)."""
        rec = self.drives(tenant).get(email.lower())
        if rec is None:
            raise DriveError("Drive not connected.")
        access = await self._access(rec)
        roots = self.roots_of(rec)
        added = 0
        for folder in folders:
            root = await self._resolve_root(access, folder)
            if any(r["id"] == root["id"] for r in roots):
                if strict:
                    raise DriveError(f"\u201c{root['name']}\u201d is already being read.")
                continue
            if len(roots) >= 10:
                raise DriveError("At most 10 folders per person.")
            roots.append(root)
            added += 1
        rec["roots"] = roots
        rec["root"] = roots[0] if roots else None
        self.store.save()
        out = self.status(tenant, email)
        out["added"] = added
        return out

    async def picker_token(self, tenant: str, email: str) -> str:
        """A short-lived access token to the caller's OWN Drive, for Google's folder
        picker in their browser (read-only, about an hour)."""
        rec = self.drives(tenant).get(email.lower())
        if rec is None:
            raise DriveError("Drive not connected.")
        try:
            return await self._access(rec)
        except TokenDeadError as exc:
            raise DriveError(f"The Drive connection can no longer be opened ({exc}).") from None

    def remove_folder(self, tenant: str, email: str, folder_id: str) -> dict[str, Any]:
        rec = self.drives(tenant).get(email.lower())
        if rec is None:
            raise DriveError("Drive not connected.")
        roots = [r for r in self.roots_of(rec) if r["id"] != folder_id]
        if not roots:
            raise DriveError("Keep at least one folder, or disconnect Drive.")
        rec["roots"], rec["root"] = roots, roots[0]
        self.store.save()
        return self.status(tenant, email)

    def _no_longer_shows(self, tenant: str, email: str, *, seen_in: Any = None) -> None:
        """Take a person off the waiting folders their Drive does not show any more (all
        of them, when they disconnect). A folder nobody's Drive shows leaves the list;
        one a colleague's Drive still shows stays, under the colleague."""
        q = self._sec(tenant, "drive_queue")
        for fid, e in list(q.items()):
            owners = owners_of(e)
            if email not in owners:
                continue
            seen = (e.get("seen") or {}).get(email, e.get("seen_pass") if e.get("owner") == email else None)
            if seen_in is not None and seen == seen_in:
                continue
            left = [o for o in owners if o != email]
            if not left:
                q.pop(fid, None)
                continue
            e["owners"] = left
            e.get("seen", {}).pop(email, None)
            if e.get("owner") == email:
                e["owner"] = left[0]

    def disconnect(self, tenant: str, email: str) -> bool:
        gone = self.drives(tenant).pop(email.lower(), None) is not None
        if gone:
            self._no_longer_shows(tenant, email.lower())
            self.store.save()
            log.info("pulse_drive_disconnected", extra={"tenant": tenant, "drive": email})
        return gone

    def status(self, tenant: str, email: str) -> dict[str, Any]:
        rec = self.drives(tenant).get(email.lower())
        if rec is None:
            return {"email": email.lower(), "connected": False, "configured": self.google.configured}
        out = {k: v for k, v in rec.items() if k != "token"}
        out["connected"] = True
        out["configured"] = self.google.configured
        out["reading"] = f"{tenant}:{email.lower()}" in self.running
        out["waiting"] = sum(1 for e in self._sec(tenant, "drive_queue").values()
                             if email.lower() in owners_of(e))
        sched = self.store.tenant(tenant).get("reading_schedule")
        out["schedule"] = describe_schedule(sched, self.config.interval_s)
        out["next_run"] = next_run(rec, time.time(), sched, self.config.interval_s)
        return out

    def coverage(self, tenant: str) -> list[dict[str, Any]]:
        return [self.status(tenant, e) for e in sorted(self.drives(tenant))]

    # ------------------------------------------------------------------ reading
    async def run_drive(self, tenant: str, email: str) -> dict[str, Any]:
        email = email.lower()
        rec = self.drives(tenant).get(email)
        if rec is None:
            raise DriveError("Drive not connected.")
        key = f"{tenant}:{email}"
        if key in self.running and not self.running[key].done():
            return {"note": "already running"}
        task = asyncio.current_task()
        if task is not None:
            self.running[key] = task
        stats: dict[str, Any] = {"folders": 0, "mapped": 0, "waiting": 0, "files": 0,
                                 "documents": {}, "skipped": {}, "errors": 0, "note": "",
                                 "pass_id": time.time()}
        rec["last_run"] = time.time()
        try:
            access = await self._access(rec)
            firms = await self._firms(tenant)
            budget = [self.config.max_files_per_run]
            if not self.roots_of(rec):
                stats["note"] = "No folder chosen yet — choose the folders that hold your customers."
            for root in self.roots_of(rec):
                await self._customers_in(tenant, email, access, root, root["id"], [], 0, firms,
                                         budget, stats)
            if budget[0] <= 0:
                stats["note"] = "More files wait for the next pass."
            # The whole tree was read: what this person's Drive no longer shows as waiting
            # (renamed, now matched, now skipped, moved away) leaves the waiting list.
            self._no_longer_shows(tenant, email, seen_in=stats["pass_id"])
            rec["status"] = "connected"
            rec["error"] = None
            rec["last_ok"] = time.time()
        except TokenDeadError as exc:
            rec["status"] = "reconnect"
            rec["error"] = (f"Google Workspace refused to open this Drive: {exc}"
                            if rec.get("auth") == "workspace" or isinstance(exc, WorkspaceDeniedError)
                            else f"Google no longer accepts this Drive's permission ({exc}). Reconnect it.")
            log.warning("pulse_drive_token_dead", extra={"tenant": tenant, "drive": email})
        except GoogleError as exc:
            rec["error"] = f"Drive could not be read: {exc}"
            stats["errors"] += 1
            log.warning("pulse_drive_run_failed", extra={"tenant": tenant, "drive": email,
                                                         "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - a pass that dies must say so, not vanish
            why = f"{type(exc).__name__}: {exc}"[:300]
            rec["error"] = f"The pass failed: {why}"
            stats["errors"] += 1
            log.exception("pulse_drive_pass_crashed", extra={"tenant": tenant, "drive": email,
                                                             "error": why})
        finally:
            c = rec.setdefault("counts", {"files": 0, "documents": {}, "skipped": {}, "errors": 0})
            c["files"] = c.get("files", 0) + stats["files"]
            c["errors"] = c.get("errors", 0) + stats["errors"]
            for sect in ("documents", "skipped"):
                cs = c.setdefault(sect, {})
                for k, n in stats[sect].items():
                    cs[k] = cs.get(k, 0) + n
            rec["folders"] = {"seen": stats["folders"], "mapped": stats["mapped"],
                              "waiting": stats["waiting"]}
            rec["last_pass"] = stats
            log.info("pulse_drive_pass", extra={"tenant": tenant, "drive": email,
                                                "folders": stats["folders"], "mapped": stats["mapped"],
                                                "files": stats["files"], "documents": stats["documents"],
                                                "errors": stats["errors"], "ok": rec.get("error") is None})
            with contextlib.suppress(Exception):
                self.store.save()
            self.running.pop(key, None)
        return stats

    async def _customers_in(self, tenant: str, owner: str, access: str, root: dict[str, Any],
                            folder_id: str, trail: list[str], level: int, firms: list[Firm],
                            budget: list[int], stats: dict[str, Any], *, under: str = "root",
                            guess: Match | None = None) -> None:
        """Each folder here is a customer (matched or waiting), a folder that HOLDS
        customers — a container ("Customer Groups"), a kind of document ("NDA's"), a deal
        stage ("Progressed Deals / Syndication") or a group whose subfolders are its
        companies — read one level down, up to three levels, or not a customer at all.
        A FILE lying here, outside any company folder ("Credit Notes / MFT.docx"), is
        tied to the company its name names, or waits for a person."""
        for item in await self.drive.children(access, folder_id, drive_id=root.get("drive_id")):
            if item.get("mimeType") != FOLDER:
                await self._loose_file(tenant, owner, access, root, item, trail, firms, budget, stats,
                                       under=under, guess=guess)
                continue
            name = str(item.get("name") or "")
            if item["id"] in self._sec(tenant, "drive_ignored"):
                self._skip(stats, "ignored folder")
                continue
            if SKIP_RX.search(name) and item["id"] not in self._sec(tenant, "drive_folders"):
                self._skip(stats, "not a customer folder")
                continue
            maps = self._sec(tenant, "drive_folders")
            if item["id"] in maps:
                stats["folders"] += 1
                stats["mapped"] += 1
                await self._walk(tenant, owner, access, root, {**item, "_trail": trail},
                                 maps[item["id"]], budget, stats)
                continue
            m = match_folder(name, firms)
            exact = m is not None and m.confidence >= 0.95
            # A group is often named after its flagship ("Srichakra" holds "Srichakra
            # Polymers"): unless the name IS a company's, a folder holding company
            # folders is read as a group, not filed as one company.
            matched = m is not None and m.confidence >= self.config.min_confidence
            looks_like_holder = (bool(CONTAINER_RX.search(name))
                                 or (not matched and bool(TYPE_RX.search(name))))
            # What the folder holds decides what it is: KYC, Financials, ITR, PPA… inside
            # = ONE company's folder (it waits as one item, never opened as a group);
            # a known company's folder inside = a group.
            kind = None if exact or level >= 3 else await self._folder_kind(tenant, access, root, item, firms)
            if level < 3 and not exact and kind != "company" and (looks_like_holder or kind == "group"):
                stats["groups"] = stats.get("groups", 0) + 1
                as_group = kind == "group" and not looks_like_holder
                await self._customers_in(
                    tenant, owner, access, root, item["id"], [*trail, name], level + 1, firms, budget,
                    stats, under="group" if as_group else "container",
                    # what lies loose in a group is most likely its flagship's (a guess)
                    guess=(m if as_group and m is not None else guess))
                continue
            if m is not None and m.confidence >= self.config.min_confidence:
                maps[item["id"]] = {"entity_id": m.firm.id, "entity_name": m.firm.name,
                                    "name": name, "how": m.how, "by": "auto", "at": time.time(),
                                    "book": book_of(trail)}
                self._sec(tenant, "drive_queue").pop(item["id"], None)
                stats["folders"] += 1
                stats["mapped"] += 1
                await self._walk(tenant, owner, access, root, {**item, "_trail": trail},
                                 maps[item["id"]], budget, stats)
                continue
            stats["folders"] += 1
            self._wait(tenant, owner, item, trail, m or guess, stats, under=under)

    async def _folder_kind(self, tenant: str, access: str, root: dict[str, Any],
                           item: dict[str, Any], firms: list[Firm]) -> str | None:
        """"company" — its subfolders are kinds of document (KYC, Financials, Bank
        Statement, ITR, PPA…): one company's folder; "group" — a known or matching
        company's folder sits inside; else None."""
        maps = self._sec(tenant, "drive_folders")
        kids = [c for c in await self.drive.children(access, item["id"], drive_id=root.get("drive_id"))
                if c.get("mimeType") == FOLDER]
        docs = sum(1 for c in kids if DOC_FOLDER_RX.search(str(c.get("name") or "")))
        if docs >= 2 and docs * 5 >= len(kids) * 2:
            return "company"
        for c in kids:
            if c["id"] in maps:
                return "group"
            cm = match_folder(str(c.get("name") or ""), firms)
            if cm is not None and cm.confidence >= 0.95:
                return "group"
        return None

    async def _holds_customers(self, tenant: str, access: str, root: dict[str, Any],
                               item: dict[str, Any], firms: list[Firm]) -> bool:
        """A group folder: at least one of its subfolders is a known or matching company."""
        maps = self._sec(tenant, "drive_folders")
        for child in await self.drive.children(access, item["id"], drive_id=root.get("drive_id")):
            if child.get("mimeType") != FOLDER:
                continue
            if child["id"] in maps:
                return True
            m = match_folder(str(child.get("name") or ""), firms)
            if m is not None and m.confidence >= 0.95:
                return True
        return False

    async def _loose_file(self, tenant: str, owner: str, access: str, root: dict[str, Any],
                          item: dict[str, Any], trail: list[str], firms: list[Firm],
                          budget: list[int], stats: dict[str, Any], *, under: str = "root",
                          guess: Match | None = None) -> None:
        """A file outside any company folder: filed under the company its name names
        ("Hyworth.docx" in Credit Notes), else it waits for a person, like a folder."""
        fid = item["id"]
        if fid in self._sec(tenant, "drive_ignored"):
            self._skip(stats, "ignored file")
            return
        mime = str(item.get("mimeType") or "")
        if mime == SHORTCUT or (mime.startswith("application/vnd.google-apps.") and mime not in EXPORTS):
            self._skip(stats, "not a document")
            return
        name = str(item.get("name") or "")
        holder = {"name": "", "_trail": trail}
        maps = self._sec(tenant, "drive_folders")
        mapping = maps.get(fid)
        m = None
        if mapping is None:
            stem = re.sub(r"\.[A-Za-z0-9]{1,6}$", "", name)
            m = match_folder(stem, firms)
            if m is not None and m.confidence >= self.config.min_confidence:
                mapping = {"entity_id": m.firm.id, "entity_name": m.firm.name, "name": name,
                           "how": m.how.replace("folder name", "file name"), "by": "auto",
                           "book": book_of(trail)}
        if mapping is not None:
            self._sec(tenant, "drive_queue").pop(fid, None)
            await self._one_file(tenant, owner, access, root, holder, mapping, item, [], budget, stats)
            return
        if keep_reason(name, mime, int(item.get("size") or 0)) is None:
            stats["loose"] = stats.get("loose", 0) + 1
            self._wait(tenant, owner, item, trail, m or guess, stats, kind="file", under=under)

    def _wait(self, tenant: str, owner: str, item: dict[str, Any], trail: list[str],
              m: Match | None, stats: dict[str, Any], *, kind: str = "folder", under: str = "root") -> None:
        """``under``: "group" — inside a group folder (decide them together);
        "container"/"root" — inside a folder of many companies (each its own)."""
        q = self._sec(tenant, "drive_queue")
        fid = item["id"]
        if fid in q:
            # seen again — this pass, or in a colleague's Drive (the same shared folder):
            # refresh what the reader now thinks, and it waits for this person too
            e = q[fid]
            e.update({"under": under, "seen_pass": stats.get("pass_id"), "book": book_of(trail),
                      "path": "/".join([*trail, str(item.get("name") or "")]),
                      "suggested": ({"entity_id": m.firm.id, "name": m.firm.name,
                                     "confidence": m.confidence, "how": m.how} if m else None)})
            if owner not in owners_of(e):
                e["owners"] = [*owners_of(e), owner]
        else:
            q[fid] = {"folder_id": fid, "kind": kind, "name": item.get("name") or "", "owner": owner,
                      "owners": [owner],
                      "path": "/".join([*trail, str(item.get("name") or "")]),
                      "link": item.get("webViewLink"), "queued_at": time.time(),
                      "under": under, "seen_pass": stats.get("pass_id"), "book": book_of(trail),
                      "suggested": ({"entity_id": m.firm.id, "name": m.firm.name,
                                     "confidence": m.confidence, "how": m.how} if m else None)}
        q[fid].setdefault("seen", {})[owner] = stats.get("pass_id")
        stats["waiting"] += 1

    async def _walk(self, tenant: str, owner: str, access: str, root: dict[str, Any],
                    folder: dict[str, Any], mapping: dict[str, Any], budget: list[int],
                    stats: dict[str, Any]) -> None:
        stack: list[tuple[str, list[str], int]] = [(folder["id"], [], 0)]
        seen_folders: set[str] = set()
        while stack:
            fid, path, depth = stack.pop()
            if fid in seen_folders:
                continue
            seen_folders.add(fid)
            for item in await self.drive.children(access, fid, drive_id=root.get("drive_id")):
                mime = str(item.get("mimeType") or "")
                if mime == FOLDER:
                    if depth < self.config.max_depth:
                        stack.append((item["id"], [*path, str(item.get("name") or "")], depth + 1))
                    else:
                        # Not walked, and counted: what is below it is not read this pass.
                        self._skip(stats, f"subfolder deeper than {self.config.max_depth} "
                                          "levels, not read")
                    continue
                await self._one_file(tenant, owner, access, root, folder, mapping, item, path,
                                     budget, stats)

    def _skip(self, stats: dict[str, Any], why: str) -> None:
        stats["skipped"][why] = stats["skipped"].get(why, 0) + 1

    async def _one_file(self, tenant: str, owner: str, access: str, root: dict[str, Any],
                        folder: dict[str, Any], mapping: dict[str, Any], item: dict[str, Any],
                        path: list[str], budget: list[int], stats: dict[str, Any]) -> None:
        mime = str(item.get("mimeType") or "")
        name = str(item.get("name") or "")
        if mime == SHORTCUT:
            self._skip(stats, "shortcut")
            return
        if mime.startswith("application/vnd.google-apps.") and mime not in EXPORTS:
            self._skip(stats, "not a document")
            return
        async with self._turns.of(f"{tenant}:{item['id']}"):
            await self._one_document(tenant, owner, access, root, folder, mapping, item, path,
                                     budget, stats, mime, name)

    async def _one_document(self, tenant: str, owner: str, access: str, root: dict[str, Any],
                            folder: dict[str, Any], mapping: dict[str, Any], item: dict[str, Any],
                            path: list[str], budget: list[int], stats: dict[str, Any],
                            mime: str, name: str) -> None:
        """One file, in its turn: whether it is filed already is read HERE, after any
        colleague's pass that reached the same file first has handed it in."""
        files = self._sec(tenant, "drive_files")
        version = _version(item)
        known = files.get(item["id"])
        if known and known.get("v") == version and known.get("entity_id") == mapping["entity_id"]:
            stats["documents"]["seen"] = stats["documents"].get("seen", 0) + 1
            return
        shown = name + (EXPORTS[mime][1] if mime in EXPORTS and not name.lower().endswith(
            EXPORTS[mime][1]) else "")
        why = keep_reason(shown, EXPORTS.get(mime, (mime, ""))[0], int(item.get("size") or 0))
        if why:
            self._skip(stats, why)
            files[item["id"]] = {"v": version, "entity_id": mapping["entity_id"], "left": why}
            return
        if budget[0] <= 0:
            # Read on the next pass; counted, so a big folder's tail is seen to be waiting.
            self._skip(stats, f"past this pass's {self.config.max_files_per_run} files, "
                              "read next pass")
            return
        budget[0] -= 1
        stats["files"] += 1
        await self._files.acquire()          # a few files at a time, over the whole desk
        try:
            content, fname, fmime = await self.drive.content(access, item)
            if not content:
                raise DriveError("Drive returned no bytes")
            where = "/".join(x for x in (root.get("name"), *(folder.get("_trail") or []),
                                         folder.get("name"), *path) if x)
            # The folders above the company count too: "NDA's / Oxyzo / x.pdf" is an NDA.
            hints = [*(folder.get("_trail") or []), *path]
            answers, left = await ingest_file(self._ingest, tenant, mapping["entity_id"], content,
                                              fname, fmime, {
                "kind": "drive", "source_ref": f"drive:{item['id']}:{version}"[:300],
                "item_key": f"drive:{item['id']}", "account": owner,
                "section": section_for(fname, hints, [mapping.get("entity_name") or ""]),
                "meta": {"path": where, "link": item.get("webViewLink"),
                         "date": item.get("modifiedTime"), "drive": owner,
                         # Own Book (lending) or Syndication (platform deal), from the folder
                         **({"book": b} if (b := mapping.get("book") or book_of(
                             [*(folder.get("_trail") or [])])) else {}),
                         # the team's own customer folder: on file without review — and
                         # when one of its folders says where the file belongs, that is the
                         # team's filing: it stands over a place PRISM worked out from a
                         # copy that came by mail first (release 425)
                         "team_folder": True, "folder_placed": folders_say(hints)}}, folders=hints)
            outcomes = [str(a.get("outcome") or "new") for a in answers]
            for o in outcomes:
                stats["documents"][o] = stats["documents"].get(o, 0) + 1
            if left:
                stats["documents"]["left out"] = stats["documents"].get("left out", 0) + left
            files[item["id"]] = {"v": version, "entity_id": mapping["entity_id"],
                                 **filed_as(outcomes, answers),
                                 "at": time.time()}
        except TokenDeadError:
            raise
        except RegisterConflict:
            # Already filed for another company in the Register: counted and remembered,
            # never retried against this one.
            files[item["id"]] = {"v": version, "entity_id": mapping["entity_id"],
                                 "outcome": "on another company", "at": time.time()}
            stats["documents"]["on another company"] = (
                stats["documents"].get("on another company", 0) + 1)
        except Exception as exc:  # noqa: BLE001 - one file never sinks the pass; retried next time
            stats["errors"] += 1
            stats["documents"]["failed"] = stats["documents"].get("failed", 0) + 1
            log.warning("pulse_drive_file_failed", extra={"tenant": tenant, "drive": owner,
                                                          "file": name[:120],
                                                          "error": f"{type(exc).__name__}: {exc}"[:300]})
        finally:
            self._files.release()

    # ------------------------------------------------------------------ the queue
    def queue(self, tenant: str, *, owner: str | None = None) -> list[dict[str, Any]]:
        items = [dict(e) for e in self._sec(tenant, "drive_queue").values()
                 if owner is None or owner.lower() in owners_of(e)]
        items.sort(key=lambda e: e.get("queued_at") or 0, reverse=True)
        return items

    async def map_folder(self, tenant: str, folder_id: str, entity_id: str, *, by: str) -> dict[str, Any]:
        entry = self._sec(tenant, "drive_queue").get(folder_id)
        if entry is None:
            raise DriveError("That folder is no longer waiting.")
        firms = await self._firms(tenant)
        firm = next((f for f in firms if f.id == entity_id), None)
        if firm is None:
            raise DriveError("No such company.")
        self._sec(tenant, "drive_folders")[folder_id] = {
            "entity_id": firm.id, "entity_name": firm.name, "name": entry.get("name"),
            "how": f"mapped by {by}", "by": by, "at": time.time(), "book": entry.get("book")}
        self._sec(tenant, "drive_queue").pop(folder_id, None)
        self.store.save()
        return entry

    def ignore_folder(self, tenant: str, folder_id: str) -> bool:
        gone = self._sec(tenant, "drive_queue").pop(folder_id, None) is not None
        self._sec(tenant, "drive_ignored")[folder_id] = time.time()
        self.store.save()
        return gone

    # ------------------------------------------------------------------ the loop
    async def loop(self, *, tick_seconds: float = 60.0) -> None:
        while True:
            for tenant in self.tenants:
                now = time.time()
                due = [e for e, r in list(self.drives(tenant).items())
                       if _due(r, now, self.config.interval_s,
                               self.store.tenant(tenant).get("reading_schedule"))]
                for email in due:
                    with contextlib.suppress(Exception):
                        await self.run_drive(tenant, email)
            await asyncio.sleep(tick_seconds)

