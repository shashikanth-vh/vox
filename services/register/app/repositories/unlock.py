"""Open a locked document with a password and keep the unlocked copy (release 440).

See :mod:`app.repositories.locked`. The unlocked copy is filed in the locked file's own
place as its successor: the locked file becomes *Superseded* (kept, as it came), and
everything known about it — where it came from, whose it is, its year — goes with the
copy. Now that PRISM can read it, it is fingerprinted, named and placed like any other
file; a copy the company already holds unlocked takes its place instead of a second one.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import AuditLog
from app.models import Document
from app.repositories import locked
from app.repositories.dedupe import _bytes_of
from app.repositories.documents import analyse_file, store_and_register

DEAD = ("Superseded", "Removed", "Rejected")
# what the reading of the unlocked copy works out afresh; the rest is carried over
_FRESH = ("locked", "fp_v", "repaired", "file_modified", "name_v")


def is_locked(doc: Any) -> bool:
    return bool((doc.meta or {}).get("locked")) and doc.status not in DEAD and doc.deleted_at is None


async def notice_lock(doc: Document) -> str | None:
    """A file stored before PRISM marked locked files (anything on record before release
    440): look at its bytes, and mark it when it is locked. Returns its kind, or None."""
    meta = doc.meta or {}
    if meta.get("locked"):
        return str(meta["locked"])
    if doc.status in DEAD or doc.deleted_at is not None:
        return None
    data = await _bytes_of(doc)
    kind = await asyncio.to_thread(locked.kind_of, data, doc.original_filename or doc.title) if data else None
    if kind:
        doc.meta = {**meta, "locked": kind}
    return kind


async def unlock_document(session: AsyncSession, tenant_id: uuid.UUID, actor: str, doc: Document,
                          passwords: list[str], *, how: str) -> Document | None:
    """Try ``passwords`` on a locked document. Returns the document people now open (the
    unlocked copy), or None when none of them opens it. The passwords are not kept."""
    from app.repositories.ingest import place_from_page, waits_unsorted

    data = await _bytes_of(doc)
    if not data:
        return None
    name = doc.original_filename or doc.title
    opened: bytes | None = None
    for pw in list(dict.fromkeys(p for p in passwords if p))[:locked.MAX_TRIES]:
        opened = await asyncio.to_thread(locked.open_with, data, name, pw)
        if opened:
            break
    if not opened:
        return None
    was = dict(doc.meta or {})
    note = {"at": datetime.now(UTC).isoformat(), "by": actor, "how": how, "locked_copy": str(doc.id)}
    analysis = await analyse_file(opened, name, read_pictures=waits_unsorted(doc))
    body: bytes = analysis["data"]
    checksum = hashlib.sha256(body).hexdigest()
    same = [Document.checksum == checksum]
    if analysis.get("content_key"):
        same.append(Document.content_key == analysis["content_key"])
    held = (await session.execute(select(Document).where(
        Document.tenant_id == tenant_id, Document.entity_id == doc.entity_id, Document.id != doc.id,
        Document.deleted_at.is_(None), Document.status.notin_(DEAD), or_(*same)).order_by(
            Document.created_at.asc()).limit(1))).scalar_one_or_none()
    if held is not None:
        # the company already holds this paper unlocked: that one stands, with this
        # file's sources added to it
        m = dict(held.meta or {})
        seen = [s for s in (m.get("sources") or []) if isinstance(s, dict)]
        m["sources"] = [*seen, *[s for s in (was.get("sources") or []) if s not in seen]]
        m.setdefault("unlocked", {**note, "already_held": True})
        held.meta = m
        new = held
    else:
        new = await store_and_register(
            session, tenant_id, actor, subject_type=doc.subject_type, subject_id=doc.subject_id,
            data=body, filename=name, content_type=doc.content_type, slot_key=doc.slot_key,
            section=doc.section, title=doc.title, doc_type=doc.doc_type,
            is_required=doc.is_required, status=doc.status, notes=doc.notes,
            allow_duplicate=True, analysis=analysis)
        m = {**{k: v for k, v in was.items() if k not in _FRESH}, **dict(new.meta or {}), "unlocked": note}
        if waits_unsorted(new):
            await place_from_page(session, tenant_id, new, analysis.get("head"), m, actor=actor)
        new.meta = m
    if doc.status not in DEAD:               # no slot to supersede it by itself
        doc.status = "Superseded"
        doc.superseded_by = new.id
        doc.updated_by = actor
    session.add(AuditLog(tenant_id=tenant_id, actor=actor, action="document.unlock",
                         resource_type="documents", resource_id=str(new.id),
                         changes={"locked_copy": str(doc.id), "how": how}))
    await session.flush()
    await session.refresh(new)
    return new
