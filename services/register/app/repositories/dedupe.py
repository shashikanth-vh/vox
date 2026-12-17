"""One copy per company, for the files ALREADY on record (release 401, Dec 2026).

New files are matched by content as they arrive (``ingest`` and ``store_and_register``).
This module is the clean-up of everything filed before, and the screen behind
Tools → Duplicates:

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

import uuid
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import defer
from sqlalchemy.ext.asyncio import AsyncSession

from app import storage as storage_mod
from app.db.base import AuditLog
from app.models import Document, Entity
from app.repositories import fingerprint
from app.repositories.documents import _object_key, analyse_file
from app.repositories.ingest import DEAD, READER_ROWS, found_by_reader, needs_review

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
    v = fingerprint.FINGERPRINT_VERSION
    return or_(Document.meta.is_(None), ~Document.meta.has_key("fp_v"),
               Document.meta["fp_v"].as_integer() < v)


async def pending_count(session: AsyncSession, tenant_id: uuid.UUID,
                        entity_id: uuid.UUID | None = None) -> int:
    from sqlalchemy import func

    conds = [Document.tenant_id == tenant_id, *_live(), _pending()]
    if entity_id is not None:
        conds.append(Document.entity_id == entity_id)
    return int((await session.execute(select(func.count()).select_from(Document).where(*conds))).scalar() or 0)


def _read(d: Document) -> bool:
    return int((d.meta or {}).get("fp_v") or 0) >= fingerprint.FINGERPRINT_VERSION


async def read_one(session: AsyncSession, tenant_id: uuid.UUID, d: Document, *, actor: str = "PRISM") -> None:
    """Read one document: repair it when damaged, and keep its fingerprint, sketch and
    saved date."""
    meta = dict(d.meta or {})
    meta.pop("fp_claim", None)
    blob = await _bytes_of(d)
    if blob is None:
        meta.update(fp_v=fingerprint.FINGERPRINT_VERSION, fp_note="no bytes on record")
        meta.pop("fp_try", None)
        d.meta = meta
        return
    a = await analyse_file(blob, d.original_filename or d.title)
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
        or_(~Document.meta.has_key("fp_claim"), Document.meta["fp_claim"].astext < cutoff))
        .order_by(Document.created_at).limit(n))).scalars().all()
    ids: list[uuid.UUID] = []
    for d in rows:
        m = dict(d.meta or {})
        tries = int(m.get("fp_try") or 0) + 1
        if tries > MAX_TRIES:
            m.update(fp_v=fingerprint.FINGERPRINT_VERSION, fp_note="could not be read")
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
        if isinstance(s, dict) and (s.get("kind"), s.get("account"), s.get("name"), s.get("label")) not in seen:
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


VERSION_ALIKE = 0.75                  # an older version shares at least this much with the newest


def _prints(d: Document) -> dict[str, Any]:
    return fingerprint.unpack_scan(d.scan_print) or {}


def _period(d: Document) -> tuple | None:
    p = (d.meta or {}).get("period")
    return (p.get("from"), p.get("to")) if isinstance(p, dict) and p.get("from") else None


def version_groups(docs: list[Document]) -> list[list[Document]]:
    """Live, READ documents of one company with the same name (without "(2)", "copy"…)
    and format — and different content (same content is folded already)."""
    groups: dict[tuple, list[Document]] = defaultdict(list)
    for d in docs:
        if not _read(d) or d.entity_id is None:
            continue
        nk = fingerprint.name_key(d.original_filename or d.title)
        fam = fingerprint.family(d.original_filename or d.title, b"")
        if nk and fam:
            groups[(d.entity_id, nk, fam)].append(d)
    return [g for g in groups.values() if len(g) > 1]


def _older_version(keep: Document, d: Document) -> bool:
    """May ``d`` be put away as an older version of ``keep`` without asking anyone?"""
    if d.status == "Verified" or str(keep.id) in _not_same(d) or str(d.id) in _not_same(keep):
        return False
    if d.content_key and d.content_key == keep.content_key:
        return False                          # the same: that is a copy, not a version
    if not (d.section == keep.section or (d.section or "") in LOOSE or (keep.section or "") in LOOSE):
        return False                          # filed in two different folders: ask
    row = _row_of(d)
    if row is not None and (row != _row_of(keep) or d.section != keep.section):
        return False
    pk, pd = _period(keep), _period(d)
    if pk and pd and pk != pd:
        return False                          # different months / years: different documents
    sim = fingerprint.similarity(_prints(keep).get("sig"), _prints(d).get("sig"))
    return sim is not None and sim >= VERSION_ALIKE


async def fold_versions(session: AsyncSession, tenant_id: uuid.UUID, *,
                        entity_id: uuid.UUID | None = None, actor: str = "PRISM") -> int:
    """Same name, mostly the same content, and each file says when it was last saved:
    the newest is kept and the older ones are put away (Superseded, each can be put back).
    Anything less clear — no saved date, a tie, too different, different folders or
    periods — is left for a person under "To check"."""
    conds = [Document.tenant_id == tenant_id, *_live(), Document.entity_id.is_not(None)]
    if entity_id is not None:
        conds.append(Document.entity_id == entity_id)
    docs = list((await session.execute(select(Document).options(_light()).where(*conds))).scalars().all())
    folded = 0
    for group in version_groups(docs):
        dated = [d for d in group if (d.meta or {}).get("file_modified")]
        if len(dated) != len(group):
            continue
        dated.sort(key=lambda d: d.meta["file_modified"], reverse=True)
        gone: set[uuid.UUID] = set()
        for i, keep in enumerate(dated):      # newest first: each keeps its own older versions
            if keep.id in gone:
                continue
            for d in dated[i + 1:]:
                if d.id in gone or d.meta["file_modified"] >= keep.meta["file_modified"]:
                    continue                  # already put away, or saved at the same moment
                if _older_version(keep, d):
                    fold_one(session, tenant_id, keep, d, actor=actor, how="older version")
                    gone.add(d.id)
                    folded += 1
    await session.flush()
    return folded


def _same_scan(a: Document, pa: dict[str, Any], b: Document, pb: dict[str, Any]) -> bool:
    """One scan saved twice (re-compressed for e-mail, downloaded again): the same number
    of pages and EVERY sampled page (up to 16) a near-perfect match. One- and two-page
    scans must also share a name — forms of one template (a PAN card, a certificate) look
    alike page for page."""
    s = fingerprint.scan_alike(pa, pb)
    if s is None or s < fingerprint.SAME_SCAN_AUTO:
        return False
    if int(pa.get("pages") or 0) >= 3:
        return True
    na = fingerprint.name_key(a.original_filename or a.title)
    return bool(na) and na == fingerprint.name_key(b.original_filename or b.title)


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
    by_company: dict[uuid.UUID, list[tuple[Document, dict[str, Any]]]] = defaultdict(list)
    for d in docs:
        p = _prints(d)
        if p.get("p"):
            by_company[d.entity_id].append((d, p))
    folded = 0
    for scans in by_company.values():
        parent: dict[uuid.UUID, uuid.UUID] = {}

        def find(x: uuid.UUID) -> uuid.UUID:
            while parent.get(x, x) != x:
                x = parent[x]
            return x

        for i, (a, pa) in enumerate(scans):
            for b, pb in scans[i + 1:]:
                if str(b.id) in _not_same(a) or str(a.id) in _not_same(b):
                    continue
                if _same_scan(a, pa, b, pb):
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
    """All folds: exact copies, the same scan saved twice, then older versions."""
    return (await fold_copies(session, tenant_id, entity_id=entity_id, actor=actor)
            + await fold_scans(session, tenant_id, entity_id=entity_id, actor=actor)
            + await fold_versions(session, tenant_id, entity_id=entity_id, actor=actor))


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
    kinds = sorted({s.get("kind") for s in meta.get("sources") or [] if isinstance(s, dict) and s.get("kind")})
    return {"id": str(d.id), "title": d.title, "filename": d.original_filename, "section": d.section,
            "row": _row_of(d), "status": d.status, "size": d.size_bytes,
            "at": (d.uploaded_at or d.created_at).isoformat() if (d.uploaded_at or d.created_at) else None,
            "by": d.uploaded_by, "sources": kinds or ["upload"], "repaired": meta.get("repaired"),
            "content_type": d.content_type, "modified": meta.get("file_modified"), **(extra or {})}


async def suggestions(session: AsyncSession, tenant_id: uuid.UUID, entity_id: uuid.UUID) -> list[dict[str, Any]]:
    docs = (await session.execute(select(Document).options(_light()).where(
        Document.tenant_id == tenant_id, Document.entity_id == entity_id, *_live()))).scalars().all()
    by_id = {d.id: d for d in docs}
    pairs: list[tuple[str, uuid.UUID, uuid.UUID, float | None]] = []
    # 1. scans whose sampled pages all look alike
    scans = [(d, _prints(d)) for d in docs if d.scan_print]
    scans = [(d, p) for d, p in scans if p.get("p")]
    for i, (a, pa) in enumerate(scans):
        for b, pb in scans[i + 1:]:
            s = fingerprint.scan_alike(pa, pb)
            if s is not None and s >= fingerprint.SAME_SCAN:
                pairs.append(("scan", a.id, b.id, s))
    # 2. the same name and format, different content — only once both are READ (before
    # that, two exact copies would look "different") and not settled by their saved dates
    for group in version_groups(docs):
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if a.content_key and a.content_key == b.content_key:
                    continue                  # the same: folded, not a question
                pairs.append(("name", a.id, b.id, None))
    # drop what a person already answered; group what is left
    parent: dict[uuid.UUID, uuid.UUID] = {}

    def find(x: uuid.UUID) -> uuid.UUID:
        while parent.get(x, x) != x:
            x = parent[x]
        return x

    kinds: dict[uuid.UUID, set[str]] = defaultdict(set)
    alike: dict[uuid.UUID, float] = {}
    for kind, a, b, s in pairs:
        if str(b) in _not_same(by_id[a]) or str(a) in _not_same(by_id[b]):
            continue
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
            kinds[rb] |= kinds.pop(ra, set())
        kinds[rb].add(kind)
        if s is not None:
            alike[a] = max(alike.get(a, 0.0), s)
            alike[b] = max(alike.get(b, 0.0), s)
    groups: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for x in {p for _, a, b, _ in pairs for p in (a, b)}:
        groups[find(x)].append(x)
    out = []
    for root, ids in groups.items():
        if len(ids) < 2:
            continue
        members = [by_id[i] for i in ids]
        kind = "scan" if "scan" in kinds.get(root, set()) else "version"
        if kind == "scan":
            # the best scan: accepted / on a row / in a folder first, then the biggest file
            keep = max(members, key=lambda d: (_rank(d)[:4], d.size_bytes or 0))
        else:
            keep = max(members, key=lambda d: (d.status == "Verified", (d.meta or {}).get("file_modified") or "",
                                               (d.uploaded_at or d.created_at or datetime.min.replace(tzinfo=UTC))))
        members.sort(key=lambda d: (d.id != keep.id, d.title or ""))
        kp = _prints(keep).get("sig")
        out.append({"kind": kind, "suggested_keep": str(keep.id),
                    "documents": [_brief(d, {"alike": alike.get(d.id),
                                             "similar": None if d.id == keep.id or kind == "scan"
                                             else fingerprint.similarity(kp, _prints(d).get("sig"))})
                                  for d in members]})
    out.sort(key=lambda g: (g["kind"] != "scan", g["documents"][0]["title"] or ""))
    return out


async def folded_list(session: AsyncSession, tenant_id: uuid.UUID, entity_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = (await session.execute(select(Document).options(_light()).where(
        Document.tenant_id == tenant_id, Document.entity_id == entity_id,
        Document.deleted_at.is_(None), Document.status == "Superseded",
        Document.meta.has_key("duplicate")).order_by(Document.updated_at.desc()))).scalars().all()
    keep_ids = {uuid.UUID(d.meta["duplicate"]["of"]) for d in rows if (d.meta or {}).get("duplicate", {}).get("of")}
    keeps = {k.id: k for k in (await session.execute(select(Document).options(_light()).where(
        Document.tenant_id == tenant_id, Document.id.in_(keep_ids)))).scalars()} if keep_ids else {}
    out = []
    for d in rows:
        dup = d.meta["duplicate"]
        k = keeps.get(uuid.UUID(dup["of"])) if dup.get("of") else None
        out.append(_brief(d, {"folded": dup, "kept": _brief(k) if k else None}))
    return out


async def overview(session: AsyncSession, tenant_id: uuid.UUID, scope_clause: Any = None) -> list[dict[str, Any]]:
    """Per company: copies folded, and groups to check."""
    from sqlalchemy import func

    base = [Document.tenant_id == tenant_id, Document.entity_id.is_not(None), Document.deleted_at.is_(None)]
    if scope_clause is not None:
        base.append(scope_clause)
    folded = dict((await session.execute(select(Document.entity_id, func.count()).where(
        *base, Document.status == "Superseded", Document.meta.has_key("duplicate"))
        .group_by(Document.entity_id))).all())
    # companies where a check can find something: more than one live document
    cand = (await session.execute(select(Document.entity_id).where(
        *base, Document.status.notin_(DEAD))
        .group_by(Document.entity_id).having(func.count() > 1))).scalars().all()
    ids = set(folded) | set(cand)
    ents = {e.id: e for e in (await session.execute(select(Entity).where(
        Entity.tenant_id == tenant_id, Entity.id.in_(ids)))).scalars()} if ids else {}
    items = []
    for eid in ids:
        e = ents.get(eid)
        if e is None or e.deleted_at is not None:
            continue
        check = await suggestions(session, tenant_id, eid) if eid in set(cand) else []
        if not folded.get(eid) and not check:
            continue
        items.append({"entity_id": str(eid), "code": e.code, "name": e.display_name or e.legal_name,
                      "folded": int(folded.get(eid) or 0), "to_check": len(check)})
    items.sort(key=lambda i: (-i["to_check"], -i["folded"], i["name"] or ""))
    return items
