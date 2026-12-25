"""Studio conversations, kept on the server with their versions.

They used to live in the Admin's browser only — a refresh after the browser's few MB
filled up, another machine, or cleared site data lost them. Now each Admin's chats are
saved here, and every save that changes a chat is a new VERSION: the history of a chat
can be listed and any earlier version opened again (restoring saves it as the newest
version, so nothing is ever overwritten).

Rules this module keeps:

* **One Admin's chats are theirs.** Each Admin has a folder named by a hash of their
  e-mail; every route is behind Studio's gate and reads only the caller's folder.
* **A version is a whole conversation**, written atomically (temp file, then rename),
  so a crash never leaves half a version. A save identical to the newest version is not
  a new version. The newest ``keep`` versions are kept (50 by default).
* **A deleted chat is moved aside**, not destroyed — ``.deleted-<time>-<id>`` stays in
  the Admin's folder until an operator clears it.
* **Off unless a folder is configured** (``WORKFLOWS_STUDIO_DATA_DIR``, a volume that is
  backed up). Without it the routes answer 404 and the screen keeps chats in the browser,
  saying so.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import hashlib
import json
import os
import re
import tempfile
import time as _time
from pathlib import Path
from typing import Any

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from evam_backend_core.logging import get_logger

log = get_logger("studio.store")

_ID = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
# What the conversation list shows of each chat (the turns stay in the versions).
_HEAD = ("id", "title", "model", "effort", "system", "compare", "updated")


def _now() -> str:
    return _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds")


def _write(path: Path, data: bytes) -> None:
    """Atomically: a reader sees the old file or the new one, never half of one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class ChatStore:
    """Versioned conversations on disk, one folder per Admin."""

    def __init__(self, root: str, *, keep: int = 50, max_bytes: int = 25 * 1024 * 1024) -> None:
        self.root = Path(root)
        self.keep = max(1, keep)
        self.max_bytes = max_bytes
        self._locks: dict[str, asyncio.Lock] = {}

    def _folder(self, who: str) -> Path:
        return self.root / hashlib.sha256(who.strip().lower().encode()).hexdigest()[:24]

    def _lock(self, who: str) -> asyncio.Lock:
        return self._locks.setdefault(who.strip().lower(), asyncio.Lock())

    # -- sync helpers (run in a thread) -------------------------------------------
    def _index(self, who: str) -> dict[str, Any]:
        try:
            return json.loads((self._folder(who) / "index.json").read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            return {}

    def _versions(self, who: str, cid: str) -> list[Path]:
        d = self._folder(who) / cid
        return sorted(d.glob("v*.json")) if d.is_dir() else []

    def _read(self, path: Path) -> dict[str, Any]:
        return json.loads(path.read_text("utf-8"))

    def _save(self, who: str, cid: str, conv: dict[str, Any], reason: str) -> dict[str, Any]:
        body = json.dumps(conv, ensure_ascii=False, sort_keys=True).encode()
        sha = hashlib.sha256(body).hexdigest()
        versions = self._versions(who, cid)
        if versions and self._read(versions[-1]).get("sha") == sha:
            n = int(versions[-1].stem[1:])
            return {"id": cid, "version": n, "versions": len(versions), "saved": False}
        n = int(versions[-1].stem[1:]) + 1 if versions else 1
        row = {"version": n, "at": _now(), "reason": reason, "sha": sha,
               "turns": len(conv.get("turns") or []), "bytes": len(body), "conversation": conv}
        _write(self._folder(who) / cid / f"v{n:06d}.json",
               json.dumps(row, ensure_ascii=False).encode())
        # Keep the newest ``keep`` (the one just written included); drop the oldest.
        for old in versions[:max(0, len(versions) + 1 - self.keep)]:
            old.unlink(missing_ok=True)
        index = self._index(who)
        index[cid] = {**{k: conv.get(k) for k in _HEAD}, "id": cid, "version": n,
                      "versions": min(len(versions) + 1, self.keep), "saved_at": row["at"]}
        _write(self._folder(who) / "index.json", json.dumps(index, ensure_ascii=False).encode())
        return {"id": cid, "version": n, "versions": index[cid]["versions"], "saved": True}

    def _delete(self, who: str, cid: str) -> bool:
        index = self._index(who)
        d = self._folder(who) / cid
        found = cid in index or d.is_dir()
        if d.is_dir():
            d.rename(self._folder(who) / f".deleted-{int(_time.time())}-{cid}")
        if cid in index:
            index.pop(cid)
            _write(self._folder(who) / "index.json",
                   json.dumps(index, ensure_ascii=False).encode())
        return found

    # -- async API ------------------------------------------------------------------
    async def chats(self, who: str) -> list[dict[str, Any]]:
        index = await asyncio.to_thread(self._index, who)
        return sorted(index.values(), key=lambda r: str(r.get("updated") or ""), reverse=True)

    async def get(self, who: str, cid: str, version: int | None = None) -> dict[str, Any] | None:
        def go() -> dict[str, Any] | None:
            versions = self._versions(who, cid)
            if not versions:
                return None
            pick: Path | None = versions[-1]
            if version is not None:
                pick = next((v for v in versions if int(v.stem[1:]) == version), None)
            return self._read(pick) if pick is not None else None
        return await asyncio.to_thread(go)

    async def versions(self, who: str, cid: str) -> list[dict[str, Any]]:
        def go() -> list[dict[str, Any]]:
            out = []
            for v in reversed(self._versions(who, cid)):
                row = self._read(v)
                conv = row.get("conversation") or {}
                out.append({"version": row["version"], "at": row["at"],
                            "reason": row.get("reason", ""), "turns": row.get("turns", 0),
                            "bytes": row.get("bytes", 0), "title": conv.get("title", "")})
            return out
        return await asyncio.to_thread(go)

    async def save(self, who: str, cid: str, conv: dict[str, Any], reason: str) -> dict[str, Any]:
        async with self._lock(who):
            return await asyncio.to_thread(self._save, who, cid, conv, reason)

    async def put_extra(self, who: str, cid: str, name: str, data: dict[str, Any]) -> None:
        """A file kept beside a chat's versions, not versioned (a Studio CAM's sources)."""
        body = json.dumps(data, ensure_ascii=False).encode()
        async with self._lock(who):
            await asyncio.to_thread(_write, self._folder(who) / cid / f"{name}.extra.json", body)

    async def get_extra(self, who: str, cid: str, name: str) -> dict[str, Any] | None:
        def go() -> dict[str, Any] | None:
            try:
                return json.loads((self._folder(who) / cid / f"{name}.extra.json")
                                  .read_text("utf-8"))
            except (FileNotFoundError, ValueError):
                return None
        return await asyncio.to_thread(go)

    async def delete(self, who: str, cid: str) -> bool:
        async with self._lock(who):
            return await asyncio.to_thread(self._delete, who, cid)


class SaveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # The conversation as the screen holds it (pictures left out — they are not kept).
    conversation: dict[str, Any]
    # Why this version: "answer", "settings", "restored v3", "imported from this browser"…
    reason: str = Field(default="", max_length=120)


def mount_studio_store(app: Any, settings: Any, *, admin: Any, problem: Any) -> ChatStore | None:
    """Register the conversation routes. Returns the store (None when no folder is set)."""
    root = (getattr(settings, "studio_data_dir", "") or "").strip()
    store = (ChatStore(root, keep=int(getattr(settings, "studio_chat_versions", 50)),
                       max_bytes=int(getattr(settings, "studio_chat_max_mb", 25)) * 1024 * 1024)
             if root else None)

    async def gate(request: Request, cid: str | None = None) -> tuple[str, Any]:
        who, refused = await admin(request)
        if refused is not None:
            return "", refused
        if store is None:
            return "", problem(404, "Not kept on the server",
                               "This deployment keeps Studio chats in the browser only "
                               "(WORKFLOWS_STUDIO_DATA_DIR is not set).")
        if cid is not None and not _ID.match(cid):
            return "", problem(422, "Bad conversation id", "Ids are 4–64 letters, digits, - or _.")
        return who, None

    @app.get("/v1/studio/conversations", tags=["Studio"],
             summary="Your Studio chats kept on the server, newest first")
    async def conv_list(request: Request) -> Any:
        who, bad = await gate(request)
        if bad is not None:
            return bad
        assert store is not None
        return {"conversations": await store.chats(who), "keep_versions": store.keep}

    @app.get("/v1/studio/conversations/{cid}", tags=["Studio"],
             summary="A chat as last saved (or one of its versions, ?version=n)")
    async def conv_get(cid: str, request: Request, version: int | None = None) -> Any:
        who, bad = await gate(request, cid)
        if bad is not None:
            return bad
        assert store is not None
        row = await store.get(who, cid, version)
        if row is None:
            return problem(404, "No such chat", "Not on the server (or that version was "
                           "pruned — the newest versions are kept).")
        return row

    @app.get("/v1/studio/conversations/{cid}/versions", tags=["Studio"],
             summary="Every kept version of a chat, newest first")
    async def conv_versions(cid: str, request: Request) -> Any:
        who, bad = await gate(request, cid)
        if bad is not None:
            return bad
        assert store is not None
        return {"versions": await store.versions(who, cid), "keep_versions": store.keep}

    @app.put("/v1/studio/conversations/{cid}", tags=["Studio"],
             summary="Save a chat — a new version when it changed")
    async def conv_save(cid: str, payload: SaveIn, request: Request) -> Any:
        who, bad = await gate(request, cid)
        if bad is not None:
            return bad
        assert store is not None
        conv = payload.conversation
        if str(conv.get("id") or "") != cid or not isinstance(conv.get("turns"), list):
            return problem(422, "Not this chat", "The conversation's id must match the URL and "
                           "it must carry its turns.")
        size = len(json.dumps(conv, ensure_ascii=False).encode())
        if size > store.max_bytes:
            return problem(413, "Chat too large to keep",
                           f"This chat is {size // (1024 * 1024)} MB with its files' text; the "
                           f"server keeps up to {store.max_bytes // (1024 * 1024)} MB a chat. "
                           "Start a new chat for more documents.")
        try:
            return await store.save(who, cid, conv, payload.reason)
        except OSError as exc:
            log.warning("studio_chat_save_failed", extra={"error": str(exc)})
            return problem(503, "Could not save", f"The server could not write the chat ({exc}).")

    @app.delete("/v1/studio/conversations/{cid}", tags=["Studio"],
                summary="Delete a chat (moved aside on the server, not destroyed)")
    async def conv_delete(cid: str, request: Request) -> Any:
        who, bad = await gate(request, cid)
        if bad is not None:
            return bad
        assert store is not None
        return {"deleted": await store.delete(who, cid)}

    return store
