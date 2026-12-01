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
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.docs.classify import keep_reason, section_for
from app.drive.google import EXPORTS, FOLDER, SCOPE, SHORTCUT, GoogleDrive, folder_id_from
from app.mail.google import GoogleError, GoogleMail, TokenDeadError
from app.mail.match import _CORP_RX, Firm, Match, _norm, _short_names
from app.mail.store import MailStore

log = logging.getLogger("pulse.drive")

FirmsFn = Callable[[str], Awaitable[list[Firm]]]
IngestFn = Callable[[str, str, bytes, str, str, dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass
class DriveConfig:
    interval_s: int = 3600
    max_files_per_run: int = 300
    max_depth: int = 5
    min_confidence: float = 0.75


class DriveError(RuntimeError):
    pass


def match_folder(name: str, firms: list[Firm]) -> Match | None:
    """Which company a customer folder is named after.
      0.95  the folder name IS the company's name, legal name (without Pvt Ltd…), alias or code
      0.80  the folder name contains exactly one company's name (or the name contains the folder's)
    Two companies equally good → the better is returned at 0.6 (a person decides)."""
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
        return None
    partial.sort(key=lambda p: p[0], reverse=True)
    best = partial[0]
    if len(partial) > 1 and partial[1][0] == best[0] and partial[1][1].firm.id != best[1].firm.id:
        return Match(best[1].firm, 0.6, "folder name fits several companies")
    return best[1]


def _version(item: dict[str, Any]) -> str:
    """What changes when the file changes: its checksum (uploaded files), else Drive's
    own version counter (Google Docs and friends have no checksum)."""
    return str(item.get("md5Checksum") or (f"v{item['version']}" if item.get("version") else "")
               or item.get("modifiedTime") or "")


class DriveReader:
    def __init__(self, store: MailStore, google: GoogleMail, drive: GoogleDrive, firms: FirmsFn,
                 ingest: IngestFn, config: DriveConfig, tenants: list[str]) -> None:
        self.store = store
        self.google = google
        self.drive = drive
        self._firms = firms
        self._ingest = ingest
        self.config = config
        self.tenants = [t.upper() for t in tenants]
        self.running: dict[str, asyncio.Task] = {}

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

    async def connect(self, tenant: str, email: str, code: str, folder: str, *,
                      display_name: str = "") -> dict[str, Any]:
        email = email.lower().strip()
        tokens = await self.google.exchange_code(code, scope=SCOPE, what="Drive read-only access")
        access = str(tokens["access_token"])
        who = str((await self.drive.whoami(access)).get("emailAddress") or "").lower()
        if who != email:
            raise DriveError(f"The Drive you allowed is {who or 'another account'}, but you are "
                             f"signed in as {email}. Connect your own work Drive.")
        root = await self._resolve_root(access, folder)
        self.drives(tenant)[email] = {
            "email": email, "name": display_name, "token": self.store.seal(str(tokens["refresh_token"])),
            "connected_at": time.time(), "root": root, "status": "connected", "error": None,
            "last_run": None, "last_ok": None,
            "counts": {"files": 0, "documents": {}, "skipped": {}, "errors": 0},
        }
        self.store.save()
        log.info("pulse_drive_connected", extra={"tenant": tenant, "drive": email, "root": root["id"]})
        return self.status(tenant, email)

    async def set_folder(self, tenant: str, email: str, folder: str) -> dict[str, Any]:
        rec = self.drives(tenant).get(email.lower())
        if rec is None:
            raise DriveError("Drive not connected.")
        access = await self.google.access_token(self.store.open_token(rec["token"]) or "")
        rec["root"] = await self._resolve_root(access, folder)
        self.store.save()
        return self.status(tenant, email)

    def disconnect(self, tenant: str, email: str) -> bool:
        gone = self.drives(tenant).pop(email.lower(), None) is not None
        if gone:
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
                             if e.get("owner") == email.lower())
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
                                 "documents": {}, "skipped": {}, "errors": 0, "note": ""}
        rec["last_run"] = time.time()
        try:
            refresh = self.store.open_token(rec["token"])
            if not refresh:
                raise TokenDeadError("stored token unreadable")
            access = await self.google.access_token(refresh)
            firms = await self._firms(tenant)
            root = rec["root"]
            budget = [self.config.max_files_per_run]
            for item in await self.drive.children(access, root["id"], drive_id=root.get("drive_id")):
                if item.get("mimeType") != FOLDER:
                    continue
                stats["folders"] += 1
                mapping = self._mapping(tenant, email, item, firms, stats)
                if mapping is None:
                    continue
                stats["mapped"] += 1
                await self._walk(tenant, email, access, root, item, mapping, budget, stats)
            if budget[0] <= 0:
                stats["note"] = "More files wait for the next pass."
            rec["status"] = "connected"
            rec["error"] = None
            rec["last_ok"] = time.time()
        except TokenDeadError as exc:
            rec["status"] = "reconnect"
            rec["error"] = f"Google no longer accepts this Drive's permission ({exc}). Reconnect it."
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

    def _mapping(self, tenant: str, owner: str, item: dict[str, Any], firms: list[Firm],
                 stats: dict[str, Any]) -> dict[str, Any] | None:
        fid = item["id"]
        if fid in self._sec(tenant, "drive_ignored"):
            stats["skipped"]["ignored folder"] = stats["skipped"].get("ignored folder", 0) + 1
            return None
        maps = self._sec(tenant, "drive_folders")
        if fid in maps:
            return maps[fid]
        m = match_folder(str(item.get("name") or ""), firms)
        if m is not None and m.confidence >= self.config.min_confidence:
            maps[fid] = {"entity_id": m.firm.id, "entity_name": m.firm.name,
                         "name": item.get("name"), "how": m.how, "by": "auto", "at": time.time()}
            self._sec(tenant, "drive_queue").pop(fid, None)
            return maps[fid]
        q = self._sec(tenant, "drive_queue")
        if fid not in q:
            q[fid] = {"folder_id": fid, "name": item.get("name") or "", "owner": owner,
                      "link": item.get("webViewLink"), "queued_at": time.time(),
                      "suggested": ({"entity_id": m.firm.id, "name": m.firm.name,
                                     "confidence": m.confidence, "how": m.how} if m else None)}
        stats["waiting"] += 1
        return None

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
            return
        budget[0] -= 1
        stats["files"] += 1
        try:
            content, fname, fmime = await self.drive.content(access, item)
            if not content:
                raise DriveError("Drive returned no bytes")
            where = "/".join(x for x in (root.get("name"), folder.get("name"), *path) if x)
            ans = await self._ingest(tenant, mapping["entity_id"], content, fname, fmime, {
                "kind": "drive", "source_ref": f"drive:{item['id']}:{version}"[:300],
                "item_key": f"drive:{item['id']}", "account": owner,
                "section": section_for(fname, path),
                "meta": {"path": where, "link": item.get("webViewLink"),
                         "date": item.get("modifiedTime"), "drive": owner}})
            outcome = str(ans.get("outcome") or "new")
            files[item["id"]] = {"v": version, "entity_id": mapping["entity_id"], "outcome": outcome,
                                 "doc": (ans.get("document") or {}).get("id"), "at": time.time()}
            stats["documents"][outcome] = stats["documents"].get(outcome, 0) + 1
        except TokenDeadError:
            raise
        except Exception as exc:  # noqa: BLE001 - one file never sinks the pass; retried next time
            stats["errors"] += 1
            stats["documents"]["failed"] = stats["documents"].get("failed", 0) + 1
            log.warning("pulse_drive_file_failed", extra={"tenant": tenant, "drive": owner,
                                                          "file": name[:120],
                                                          "error": f"{type(exc).__name__}: {exc}"[:300]})

    # ------------------------------------------------------------------ the queue
    def queue(self, tenant: str, *, owner: str | None = None) -> list[dict[str, Any]]:
        items = [dict(e) for e in self._sec(tenant, "drive_queue").values()
                 if owner is None or e.get("owner") == owner.lower()]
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
            "how": f"mapped by {by}", "by": by, "at": time.time()}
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
                       if r.get("status") != "reconnect"
                       and now - float(r.get("last_run") or 0) >= self.config.interval_s]
                for email in due:
                    with contextlib.suppress(Exception):
                        await self.run_drive(tenant, email)
            await asyncio.sleep(tick_seconds)

