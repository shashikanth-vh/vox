"""One copy per company, for the files ALREADY on record (release 401, Dec 2026).

New files are matched by content as they arrive (``ingest`` and ``store_and_register``).
This module is the clean-up of everything filed before, and the screen behind
Tools → Review queue → Duplicates:

* :func:`fingerprint_some` — reads a batch of documents that have no fingerprint yet:
  a damaged PDF is REPAIRED in place (new bytes stored beside the old, which are kept),
  and its ``content_key`` / ``scan_print`` are filled.
* :func:`fold_copies` — documents of one company that say exactly the same (same
  content key, or the same bytes) are folded into ONE: the best copy stays — accepted
  first, then one on a checklist row, then one in a proper folder, then a person's own
  upload, then the earliest — and every other copy is *Superseded* by it, with
  ``meta.duplicate`` saying so. Nothing is deleted, and :func:`unfold` puts a copy back.
  A copy that sits on a DIFFERENT checklist row than the one kept is left alone (a person
  filed it there), and so is a pair a person said is not the same.
* :func:`suggestions` — what a person should look at: scanned PDFs whose pages all
  look alike (only suggested — different years' audited accounts share whole pages),
  and files with the same name and format but different content (versions).
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app import storage as storage_mod
from app.db.base import AuditLog
from app.models import Document, Entity
from app.repositories import fingerprint, folders, naming
from app.repositories.documents import _object_key, analyse_file
from app.repositories.ingest import (
    DEAD,
    PAGE_PLACE_VERSION,
    READER_ROWS,
    WHOSE_NAME,
    WHOSE_SECTIONS,
    WHOSE_VERSION,
    found_by_reader,
    needs_review,
    place_from_page,
    waits_unsorted,
    waits_whose,
    whose_from_page,
)

ALL_ROWS = set().union(*READER_ROWS.values())
LOOSE = ("From email", "From Drive")


# --------------------------------------------------------------------------- helpers
def _row_of(d: Document) -> str | None:
    head = (d.slot_key or "").split("~", 1)[0]
    return head if head in ALL_ROWS else None


def _rank(d: Document) -> tuple:
    when = d.created_at.timestamp() if d.created_at else 0.0
    return (d.status == "Verified", _row_of(d) is not None, (d.section or "") not in LOOSE,
            not found_by_reader(d.meta), -when)


def _not_same(d: Document) -> set[str]:
    return {str(x) for x in ((d.meta or {}).get("not_duplicate") or [])}


def _light() -> Any:
    """Documents without their inline bytes (never needed here, and they can be large)."""
    return defer(Document.inline_content, raiseload=True)


def _live() -> list[Any]:
    return [Document.deleted_at.is_(None), Document.status.notin_(DEAD)]


async def _bytes_of(d: Document) -> bytes | None:
    if d.inline_content is not None:
        return d.inline_content
    if d.storage_uri:
        parsed = storage_mod.parse_s3_uri(d.storage_uri)
        store = storage_mod.get_storage()
        if parsed and store is not None:
            try:
                return await store.get(parsed[1])
            except Exception:  # noqa: BLE001 - a missing object: nothing to read
                return None
    return None


def _audit(session: AsyncSession, tenant_id: uuid.UUID, actor: str, action: str,
           doc_id: uuid.UUID, changes: dict[str, Any]) -> None:
    session.add(AuditLog(tenant_id=tenant_id, actor=actor, action=action,
                         resource_type="documents", resource_id=str(doc_id), changes=changes))


# --------------------------------------------------------------------------- fingerprint
def _pending() -> Any:
    """Still to be read: never read at this version — or (release 410) a file whose name
    says nothing ("document (8).pdf") that PRISM has not tried to name from its content."""
    from sqlalchemy import and_, func

    v = fingerprint.FINGERPRINT_VERSION
    unnamed = and_(or_(~Document.meta.has_key("name_v"),
                       Document.meta["name_v"].as_integer() < naming.NAME_VERSION),
                   naming.nameless_sql(func.coalesce(Document.original_filename, Document.title, "")))
    # release 414: a file with no period on record whose first page was never read for its year
    unplaced = and_(~Document.meta.has_key("fy_v"), ~Document.meta.has_key("period"))
    # release 416: a found file still in "To be sorted" whose first page was never asked
    # where it belongs
    unsorted = and_(Document.section.in_(list(folders.UNSORTED)), Document.slot_key.like("x\\_%"),
                    Document.status.in_(("On File", "Pending")), ~Document.meta.has_key("place_v"),
                    ~Document.meta.has_key("moved"))
    # release 424: a tax paper or PAN a reader filed with the company's, never asked whose it is
    name = func.regexp_replace(func.coalesce(Document.original_filename, Document.title, ""),
                               "[_.-]+", " ", "g")
    whose = and_(Document.section.in_(WHOSE_SECTIONS),
                 or_(Document.slot_key.like("x\\_%"), Document.slot_key.like("%~x\\_%")),
                 Document.status.in_(("On File", "Pending")), ~Document.meta.has_key("whose_v"),
                 ~Document.meta.has_key("moved"), name.op("~*")(WHOSE_NAME))
    return or_(Document.meta.is_(None), ~Document.meta.has_key("fp_v"),
               Document.meta["fp_v"].as_integer() < v, unnamed, unplaced, unsorted, whose)


async def pending_count(session: AsyncSession, tenant_id: uuid.UUID,
                        entity_id: uuid.UUID | None = None) -> int:
    from sqlalchemy import func

    conds = [Document.tenant_id == tenant_id, *_live(), _pending()]
    if entity_id is not None:
        conds.append(Document.entity_id == entity_id)
    return int((await session.execute(
        select(func.count()).select_from(Document).where(*conds))).scalar() or 0)


def _read(d: Document) -> bool:
    return int((d.meta or {}).get("fp_v") or 0) >= fingerprint.FINGERPRINT_VERSION


def _owed(d: Document) -> bool:
    """Not read at this version, or nameless and not yet named."""
    meta = d.meta or {}
    return (not _read(d) or naming.owed(d.original_filename or d.title, meta)
            or ("fy_v" not in meta and "period" not in meta)
            or (waits_unsorted(d) and "place_v" not in meta)
            or (waits_whose(d) and "whose_v" not in meta))


async def read_one(session: AsyncSession, tenant_id: uuid.UUID, d: Document, *, actor: str = "PRISM") -> None:
    """Read one document: repair it when damaged, keep its fingerprint, sketch and saved
    date — and give it a name from its first page when its own says nothing."""
    meta = dict(d.meta or {})
    meta.pop("fp_claim", None)
    blob = await _bytes_of(d)
    if blob is None:
        meta.update(fp_v=fingerprint.FINGERPRINT_VERSION, fp_note="no bytes on record",
                    name_v=naming.NAME_VERSION, fy_v=folders.READ_VERSION, place_v=PAGE_PLACE_VERSION,
                    whose_v=WHOSE_VERSION)
        meta.pop("fp_try", None)
        d.meta = meta
        return
    # Release 440: a file that needs a password says so ("Locked · needs a password"),
    # whenever it was stored — this is where the files on record before 440 are marked.
    from app.repositories import locked as _locked
    lock = await asyncio.to_thread(_locked.kind_of, blob, d.original_filename or d.title)
    if lock:
        meta["locked"] = lock
    else:
        meta.pop("locked", None)
    a = await analyse_file(blob, d.original_filename or d.title,
                           read_pictures=waits_unsorted(d) or waits_whose(d))
    try:
        await _repair_in_place(session, tenant_id, d, a, meta, actor)
    except Exception as exc:  # noqa: BLE001 - could not store the repaired copy: keep as is
        meta["fp_note"] = f"repair not stored: {exc}"[:200]
        a["content_key"] = None
    d.content_key = a.get("content_key")
    d.scan_print = fingerprint.pack_scan(a.get("prints"))
    if a.get("modified"):
        meta["file_modified"] = a["modified"]
    meta["fp_v"] = fingerprint.FINGERPRINT_VERSION
    meta.pop("fp_try", None)
    if "fp_note" in meta and not str(meta["fp_note"]).startswith("repair not stored"):
        meta.pop("fp_note", None)
    # what the first page says that places the file: the year it is for, whose it is
    for k in ("fy_read", "person_read"):
        meta.pop(k, None)
    meta.update(folders.read_page(a.get("head")))
    try:
        await naming.apply(session, tenant_id, d, a.get("head"), meta, actor=actor)
    except Exception as exc:  # noqa: BLE001 - a name is a nicety: the file keeps its own
        meta["name_v"] = naming.NAME_VERSION
        meta["name_note"] = str(exc)[:200]
    # a found file nobody could place: what its first page is may say where it goes
    try:
        await place_from_page(session, tenant_id, d, a.get("head"), meta, actor=actor)
    except Exception as exc:  # noqa: BLE001 - it simply stays where it is
        meta["place_note"] = str(exc)[:200]
    # a tax paper or PAN filed with the company's by its name: the page says whose it is
    try:
        await whose_from_page(session, tenant_id, d, a.get("head"), meta, actor=actor)
    except Exception as exc:  # noqa: BLE001 - it simply stays where it is
        meta["place_note"] = str(exc)[:200]
    d.meta = meta


async def fingerprint_some(session: AsyncSession, tenant_id: uuid.UUID, *, limit: int = 20,
                           entity_id: uuid.UUID | None = None, actor: str = "PRISM",
                           budget_s: float | None = None) -> int:
    """Read up to ``limit`` unread live documents (stopping early after ``budget_s``)."""
    import time

    conds = [Document.tenant_id == tenant_id, *_live(), _pending()]
    if entity_id is not None:
        conds.append(Document.entity_id == entity_id)
    rows = (await session.execute(select(Document).where(*conds)
                                  .order_by(Document.created_at).limit(limit))).scalars().all()
    started, n = time.monotonic(), 0
    for d in rows:
        await read_one(session, tenant_id, d, actor=actor)
        n += 1
        if budget_s is not None and time.monotonic() - started > budget_s:
            break
    await session.flush()
    return n


@contextlib.asynccontextmanager
async def one_runner(key: str) -> AsyncIterator[bool]:
    """``True`` for the one caller that may run a background pass named ``key`` now; every
    other caller — another worker process of this service — gets ``False`` and leaves it.

    The Register runs several worker processes and each starts the same loops. Reading a
    file (and OCR of its scanned pages) is a processor's worth of work, so four workers
    reading at once is four processors' worth: on a small server, all of them, for as long
    as there are files to read. The lock is held on a connection of its own, outside any
    transaction, until the pass ends (or the process does)."""
    from app.db.session import get_engine

    async with get_engine().connect() as raw:
        conn = await raw.execution_options(isolation_level="AUTOCOMMIT")
        got = bool((await conn.execute(text("SELECT pg_try_advisory_lock(hashtextextended(:k, 0))"),
                                       {"k": key})).scalar())
        try:
            yield got
        finally:
            if got:
                await conn.execute(text("SELECT pg_advisory_unlock(hashtextextended(:k, 0))"), {"k": key})


CLAIM_MINUTES = 15
MAX_TRIES = 3


async def claim(session: AsyncSession, tenant_id: uuid.UUID, n: int = 10) -> list[uuid.UUID]:
    """The background pass takes the next ``n`` unread documents, marking each as being
    read (committed BEFORE it is read). A file that stops the reader — however it does —
    is tried three times, then marked unreadable, so it never holds the rest up."""
    from datetime import timedelta

    now = datetime.now(UTC)
    cutoff = (now - timedelta(minutes=CLAIM_MINUTES)).isoformat()
    rows = (await session.execute(select(Document).options(_light()).where(
        Document.tenant_id == tenant_id, *_live(), _pending(),
        # ``meta IS NULL`` first: a document stored before PRISM kept details on a file
        # (production's uploads up to release 369) has no meta at all, and `meta ? key` on
        # NULL is NULL — without this line such a document was never taken, so never read.
        or_(Document.meta.is_(None), ~Document.meta.has_key("fp_claim"),
            Document.meta["fp_claim"].astext < cutoff))
        .order_by(Document.created_at).limit(n))).scalars().all()
    ids: list[uuid.UUID] = []
    for d in rows:
        m = dict(d.meta or {})
        tries = int(m.get("fp_try") or 0) + 1
        if tries > MAX_TRIES:
            m.update(fp_v=fingerprint.FINGERPRINT_VERSION, fp_note="could not be read",
                     name_v=naming.NAME_VERSION, fy_v=folders.READ_VERSION, place_v=PAGE_PLACE_VERSION,
                    whose_v=WHOSE_VERSION)
            m.pop("fp_claim", None)
        else:
            m.update(fp_try=tries, fp_claim=now.isoformat())
            ids.append(d.id)
        d.meta = m
    await session.flush()
    return ids


async def _repair_in_place(session: AsyncSession, tenant_id: uuid.UUID, d: Document,
                           a: dict[str, Any], meta: dict[str, Any], actor: str) -> None:
    """A damaged file put right: the repaired bytes are stored BESIDE the old ones (the
    old object is kept, and named in ``meta.repaired_from``)."""
    import hashlib

    if not a.get("repaired"):
        return
    fixed: bytes = a["data"]
    was = {"checksum": d.checksum, "size": d.size_bytes, "uri": d.storage_uri}
    if d.inline_content is not None:
        d.inline_content = fixed
    else:
        store = storage_mod.get_storage()
        if store is None or not d.storage_uri:
            return                                   # bytes we do not hold: left as they are
        key = _object_key(tenant_id, d.subject_type, d.subject_id, d.original_filename)
        d.storage_uri = (await store.put(key, fixed, d.content_type)).uri
    d.checksum = hashlib.sha256(fixed).hexdigest()
    d.size_bytes = len(fixed)
    meta["repaired"] = a["repaired"]
    meta["repaired_from"] = was
    _audit(session, tenant_id, actor, "document.repaired", d.id,
           {"how": a["repaired"], "checksum": {"from": was["checksum"], "to": d.checksum}})


# --------------------------------------------------------------------------- fold
def _merge_sources(keep: Document, copy: Document) -> None:
    km = dict(keep.meta or {})
    have = [s for s in (km.get("sources") or []) if isinstance(s, dict)]
    seen = {(s.get("kind"), s.get("account"), s.get("name"), s.get("label")) for s in have}
    for s in (copy.meta or {}).get("sources") or []:
        if (isinstance(s, dict)
                and (s.get("kind"), s.get("account"), s.get("name"), s.get("label")) not in seen):
            have.append(s)
    if not found_by_reader(copy.meta):
        # the copy was a person's upload: say so on the one kept
        have.append({"kind": "upload", "account": copy.uploaded_by, "name": copy.original_filename,
                     "at": copy.uploaded_at.isoformat() if copy.uploaded_at else None,
                     "label": f"Uploaded by {copy.uploaded_by or 'someone'}"})
    if have:
        km["sources"] = have[-20:]
    if needs_review(keep) and not needs_review(copy):
        # a copy that was on file (placed, the team's Drive, a person's) — so is the one kept
        km["review"] = (copy.meta or {}).get("review") or "placed"
    km["copies_folded"] = int(km.get("copies_folded") or 0) + 1
    keep.meta = km


def fold_one(session: AsyncSession, tenant_id: uuid.UUID, keep: Document, copy: Document,
             *, actor: str, how: str) -> None:
    _merge_sources(keep, copy)
    cm = dict(copy.meta or {})
    cm["duplicate"] = {"of": str(keep.id), "was": copy.status, "by": actor, "how": how,
                       "at": datetime.now(UTC).isoformat()}
    copy.meta = cm
    _audit(session, tenant_id, actor, "document.folded", copy.id,
           {"status": {"from": copy.status, "to": "Superseded"}, "kept": str(keep.id), "how": how})
    copy.status = "Superseded"
    copy.superseded_by = keep.id
    copy.updated_by = actor


async def fold_copies(session: AsyncSession, tenant_id: uuid.UUID, *,
                      entity_id: uuid.UUID | None = None, actor: str = "PRISM") -> int:
    """Fold every set of same-content (or same-bytes) live documents of a company."""
    conds = [Document.tenant_id == tenant_id, *_live(), Document.entity_id.is_not(None),
             or_(Document.content_key.is_not(None), Document.checksum.is_not(None))]
    if entity_id is not None:
        conds.append(Document.entity_id == entity_id)
    rows = (await session.execute(select(Document.id, Document.entity_id, Document.content_key,
                                         Document.checksum).where(*conds))).all()
    parent: dict[uuid.UUID, uuid.UUID] = {}

    def find(x: uuid.UUID) -> uuid.UUID:
        while parent.get(x, x) != x:
            x = parent[x] = parent.get(parent[x], parent[x])
        return x

    first: dict[tuple, uuid.UUID] = {}
    for did, eid, ck, cs in rows:
        parent.setdefault(did, did)
        for k in ((eid, "c", ck) if ck else None, (eid, "b", cs) if cs else None):
            if k is None:
                continue
            if k in first:
                parent[find(did)] = find(first[k])
            else:
                first[k] = did
    groups: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for did in parent:
        groups[find(did)].append(did)
    folded = 0
    for ids in groups.values():
        if len(ids) < 2:
            continue
        docs = (await session.execute(select(Document).options(_light())
                                      .where(Document.id.in_(ids)))).scalars().all()
        keep = max(docs, key=_rank)
        for d in docs:
            if d.id == keep.id or str(keep.id) in _not_same(d) or str(d.id) in _not_same(keep):
                continue
            row = _row_of(d)
            if row is not None and (row != _row_of(keep) or d.section != keep.section):
                continue                      # a person's (or PRISM's) filing on another row
            how = "bytes" if d.checksum and d.checksum == keep.checksum else "content"
            fold_one(session, tenant_id, keep, d, actor=actor, how=how)
            folded += 1
    await session.flush()
    return folded


def _prints(d: Document) -> dict[str, Any]:
    return fingerprint.unpack_scan(d.scan_print) or {}


def scan_verdict(a: Document, pa: dict[str, Any], b: Document, pb: dict[str, Any]) -> str | None:
    """What two scanned PDFs are to each other. A picture cannot prove two scans SAY the
    same thing — one form with a few different numbers looks the same — so the numbers
    read off their pages decide:

    * ``"same"`` — same page count, pages that look the same, and the numbers read off
      every compared page agree (≥ 80 %, from enough numbers): one scan saved twice.
    * ``"ask"`` — pages that look the same and the same file name, but the numbers could
      not confirm it (a poor copy reads badly): a person decides.
    * ``None`` — anything else: different documents, never put to anyone.
    """
    if str(b.id) in _not_same(a) or str(a.id) in _not_same(b):
        return None
    s = fingerprint.scan_alike(pa, pb)
    if s is None or s < fingerprint.SAME_SCAN:
        return None
    nums = fingerprint.numbers_alike(pa, pb)
    if nums is not None and nums[0] >= fingerprint.SAME_NUMBERS and nums[1] >= fingerprint.MIN_NUMBERS:
        return "same"
    # the name each file CAME with: two scans PRISM named alike are not "the same name"
    na = fingerprint.name_key((a.meta or {}).get("original_name") or a.original_filename or a.title)
    nb = fingerprint.name_key((b.meta or {}).get("original_name") or b.original_filename or b.title)
    if na and na == nb and (nums is None or nums[0] >= 0.5):
        return "ask"
    return None


async def fold_scans(session: AsyncSession, tenant_id: uuid.UUID, *,
                     entity_id: uuid.UUID | None = None, actor: str = "PRISM") -> int:
    """The same scan kept once: the best placed copy stays (accepted, on a row, in a
    folder, a person's), then the best quality (the larger file); the others are put
    away as "The same scan as …" (each can be put back)."""
    conds = [Document.tenant_id == tenant_id, *_live(), Document.entity_id.is_not(None),
             Document.scan_print.is_not(None)]
    if entity_id is not None:
        conds.append(Document.entity_id == entity_id)
    docs = (await session.execute(select(Document).options(_light()).where(*conds))).scalars().all()
    # keyed as the column is typed; the query above keeps only filed documents
    by_company: dict[uuid.UUID | None, list[tuple[Document, dict[str, Any]]]] = defaultdict(list)
    for d in docs:
        p = _prints(d)
        if p.get("p"):
            by_company[d.entity_id].append((d, p))
    folded = 0
    for scans in by_company.values():
        parent: dict[uuid.UUID, uuid.UUID] = {}

        def find(x: uuid.UUID, parent: dict[uuid.UUID, uuid.UUID] = parent) -> uuid.UUID:
            while parent.get(x, x) != x:
                x = parent[x]
            return x

        for i, (a, pa) in enumerate(scans):
            for b, pb in scans[i + 1:]:
                if str(b.id) in _not_same(a) or str(a.id) in _not_same(b):
                    continue
                if scan_verdict(a, pa, b, pb) == "same":
                    parent[find(a.id)] = find(b.id)
        groups: dict[uuid.UUID, list[Document]] = defaultdict(list)
        for d, _ in scans:
            groups[find(d.id)].append(d)
        for members in groups.values():
            if len(members) < 2:
                continue
            keep = max(members, key=lambda d: (_rank(d)[:4], d.size_bytes or 0))
            for d in members:
                if d.id == keep.id:
                    continue
                row = _row_of(d)
                if row is not None and (row != _row_of(keep) or d.section != keep.section):
                    continue
                fold_one(session, tenant_id, keep, d, actor=actor, how="same scan")
                folded += 1
    await session.flush()
    return folded


async def tidy(session: AsyncSession, tenant_id: uuid.UUID, *, entity_id: uuid.UUID | None = None,
               actor: str = "PRISM") -> int:
    """Both folds: files with the same content, and the same scan saved twice. A file
    whose content differs is never a duplicate — not even an older version of one."""
    return (await fold_copies(session, tenant_id, entity_id=entity_id, actor=actor)
            + await fold_scans(session, tenant_id, entity_id=entity_id, actor=actor))


async def unfold(session: AsyncSession, tenant_id: uuid.UUID, doc: Document, *, actor: str) -> Document:
    """Put a folded copy back as it was; the pair is remembered as NOT the same."""
    meta = dict(doc.meta or {})
    dup = meta.pop("duplicate", None) or {}
    keep_id = dup.get("of") or (str(doc.superseded_by) if doc.superseded_by else None)
    doc.status = dup.get("was") or "On File"
    doc.superseded_by = None
    if keep_id:
        meta["not_duplicate"] = sorted(_not_same(doc) | {keep_id})
        keep = await session.get(Document, uuid.UUID(keep_id))
        if keep is not None and keep.tenant_id == tenant_id:
            km = dict(keep.meta or {})
            km["not_duplicate"] = sorted(_not_same(keep) | {str(doc.id)})
            keep.meta = km
    meta["unfolded"] = {"by": actor, "at": datetime.now(UTC).isoformat(), "was_of": keep_id}
    doc.meta = meta
    doc.updated_by = actor
    _audit(session, tenant_id, actor, "document.unfolded", doc.id,
           {"status": {"from": "Superseded", "to": doc.status}, "kept": keep_id})
    await session.flush()
    return doc


def mark_not_same(docs: list[Document]) -> None:
    ids = {str(d.id) for d in docs}
    for d in docs:
        m = dict(d.meta or {})
        m["not_duplicate"] = sorted(_not_same(d) | (ids - {str(d.id)}))
        d.meta = m


# --------------------------------------------------------------------------- suggest
def _brief(d: Document, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    meta = d.meta or {}
    kinds = sorted({s["kind"] for s in meta.get("sources") or []
                    if isinstance(s, dict) and s.get("kind")})
    return {"id": str(d.id), "title": d.title, "filename": d.original_filename, "section": d.section,
            "row": _row_of(d), "status": d.status, "size": d.size_bytes,
            "at": (d.uploaded_at or d.created_at).isoformat() if (d.uploaded_at or d.created_at) else None,
            "by": d.uploaded_by, "sources": kinds or ["upload"], "repaired": meta.get("repaired"),
            "content_type": d.content_type, "modified": meta.get("file_modified"), **(extra or {})}


async def suggestions(session: AsyncSession, tenant_id: uuid.UUID,
                      entity_id: uuid.UUID) -> list[dict[str, Any]]:
    docs = (await session.execute(select(Document).options(_light()).where(
        Document.tenant_id == tenant_id, Document.entity_id == entity_id, *_live()))).scalars().all()
    by_id = {d.id: d for d in docs}
    pairs: list[tuple[str, uuid.UUID, uuid.UUID, float | None]] = []
    # 1. scans that look the same and share a name, which their numbers could not confirm
    scans = [(d, _prints(d)) for d in docs if d.scan_print and _read(d)]
    scans = [(d, p) for d, p in scans if p.get("p")]
    for i, (a, pa) in enumerate(scans):
        for b, pb in scans[i + 1:]:
            if scan_verdict(a, pa, b, pb) == "ask":
                pairs.append(("scan", a.id, b.id, fingerprint.scan_alike(pa, pb)))
    # drop what a person already answered; group what is left
    parent: dict[uuid.UUID, uuid.UUID] = {}

    def find(x: uuid.UUID) -> uuid.UUID:
        while parent.get(x, x) != x:
            x = parent[x]
        return x

    kinds: dict[uuid.UUID, set[str]] = defaultdict(set)
    alike: dict[uuid.UUID, float] = {}
    for kind, ida, idb, s in pairs:
        if str(idb) in _not_same(by_id[ida]) or str(ida) in _not_same(by_id[idb]):
            continue
        ra, rb = find(ida), find(idb)
        if ra != rb:
            parent[ra] = rb
            kinds[rb] |= kinds.pop(ra, set())
        kinds[rb].add(kind)
        if s is not None:
            alike[ida] = max(alike.get(ida, 0.0), s)
            alike[idb] = max(alike.get(idb, 0.0), s)
    groups: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for x in {p for _, a, b, _ in pairs for p in (a, b)}:
        groups[find(x)].append(x)
    out: list[dict[str, Any]] = []
    for _root, ids in groups.items():
        if len(ids) < 2:
            continue
        members = [by_id[i] for i in ids]
        # the best scan: accepted / on a row / in a folder first, then the biggest file
        keep = max(members, key=lambda d: (_rank(d)[:4], d.size_bytes or 0))
        members.sort(key=lambda d: (d.id != keep.id, d.title or ""))
        out.append({"kind": "scan", "suggested_keep": str(keep.id),
                    "documents": [_brief(d, {"alike": alike.get(d.id)}) for d in members]})
    out.sort(key=lambda g: (g["kind"] != "scan", g["documents"][0]["title"] or ""))
    return out


async def folded_list(session: AsyncSession, tenant_id: uuid.UUID,
                      entity_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = (await session.execute(select(Document).options(_light()).where(
        Document.tenant_id == tenant_id, Document.entity_id == entity_id,
        Document.deleted_at.is_(None), Document.status == "Superseded",
        Document.meta.has_key("duplicate")).order_by(Document.updated_at.desc()))).scalars().all()
    # every row has meta: the query asks for its "duplicate" key
    keep_ids = {uuid.UUID(cast(dict, d.meta)["duplicate"]["of"]) for d in rows
                if (d.meta or {}).get("duplicate", {}).get("of")}
    keeps = {k.id: k for k in (await session.execute(select(Document).options(_light()).where(
        Document.tenant_id == tenant_id, Document.id.in_(keep_ids)))).scalars()} if keep_ids else {}
    out = []
    for d in rows:
        dup = cast(dict, d.meta)["duplicate"]
        k = keeps.get(uuid.UUID(dup["of"])) if dup.get("of") else None
        out.append(_brief(d, {"folded": dup, "kept": _brief(k) if k else None}))
    return out


async def overview(session: AsyncSession, tenant_id: uuid.UUID,
                   scope_clause: Any = None) -> list[dict[str, Any]]:
    """Per company: copies folded, and groups to check."""
    from sqlalchemy import func

    base = [Document.tenant_id == tenant_id, Document.entity_id.is_not(None), Document.deleted_at.is_(None)]
    if scope_clause is not None:
        base.append(scope_clause)
    folded = dict((await session.execute(select(Document.entity_id, func.count()).where(
        *base, Document.status == "Superseded", Document.meta.has_key("duplicate"))
        .group_by(Document.entity_id))).tuples().all())
    # companies where there can be something to ask: two or more live SCANS already read.
    # (Asking every company with two documents made this list take longer than the
    # screen waits once a few thousand files were on record.)
    cand = set((await session.execute(select(Document.entity_id).where(
        *base, Document.status.notin_(DEAD), Document.scan_print.is_not(None),
        Document.meta["fp_v"].as_integer() >= fingerprint.FINGERPRINT_VERSION)
        .group_by(Document.entity_id).having(func.count() > 1))).scalars().all())
    ids = cast("set[uuid.UUID]", set(folded) | cand)     # base keeps only filed documents
    ents = {e.id: e for e in (await session.execute(select(Entity).where(
        Entity.tenant_id == tenant_id, Entity.id.in_(ids)))).scalars()} if ids else {}
    items: list[dict[str, Any]] = []
    for eid in ids:
        e = ents.get(eid)
        if e is None or e.deleted_at is not None:
            continue
        check = await suggestions(session, tenant_id, eid) if eid in cand else []
        if not folded.get(eid) and not check:
            continue
        items.append({"entity_id": str(eid), "code": e.code, "name": e.display_name or e.legal_name,
                      "folded": int(folded.get(eid) or 0), "to_check": len(check)})
    items.sort(key=lambda i: (-i["to_check"], -i["folded"], i["name"] or ""))
    return items
