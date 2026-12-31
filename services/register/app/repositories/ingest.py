"""One door for documents the readers find — and the rules that keep ONE copy.

The mailbox reader (attachments) and the Drive reader (each analyst's customer folders)
hand every file they find to :func:`ingest_document`. It decides, under a per-company
lock so two readers can never race each other into a second copy:

1. **seen** — this exact source item (``kind`` + ``source_ref``: one attachment of one
   message, one revision of one Drive file) was filed before. Nothing changes.
2. **duplicate** — the company already holds these exact bytes (SHA-256), from any
   source or a person's upload — or, from release 401, a file that SAYS exactly the same
   (same cell values / text, same format; see :mod:`app.repositories.fingerprint`). The
   source is LINKED to that document; no copy is made. A removed or rejected document
   counts too: a person took it out on purpose, and the same file arriving from another
   mailbox must not bring it back.
3. **version** — the item is a new revision of one filed before (same ``item_key``, e.g.
   an edited Drive file): it is filed in the same place and SUPERSEDES the old one.
4. **new** — filed as a new document in the folder the reader suggested.

Every outcome writes (or finds) a ``document_sources`` row, and the document's
``meta.sources`` keeps a short list of where it was seen, for the Data Register.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, NotFoundError, ValidationAppError
from app.db.base import AuditLog
from app.models import Document, DocumentSource, Entity
from app.repositories.documents import analyse_file, store_and_register

KINDS = ("email", "drive", "upload")
SOURCES_KEPT = 20                      # meta.sources entries kept per document
DEAD = ("Superseded", "Removed", "Rejected")


# The checklist rows a reader may put a found document on, per folder — the screen's own
# row keys (ATLAS REQ_DOCS; Pulse's classify.ROWS). A reader's document on a row is
# filed as "<row>~x_<hash>": the row counts it, and it never replaces a person's file.
READER_ROWS: dict[str, set[str]] = {
    "kyc": {"coi", "moa", "pan", "gst", "shp"},
    "prom": {"dirkyc", "pnw", "pitr", "pcibil"},
    "ops": {"profile", "cust", "orders"},
    "fin": {"af3", "prov", "itr", "cma", "gstr", "stat"},
    "bank": {"bs12", "sanc", "soa", "cibc", "rtr"},
    "proj": {"dpr", "ppa", "land", "env", "security"},
    "deal": {"mand", "im", "ts"},
    "work": {"spreads", "bsa", "gsta"},
    "cam": {"camdoc", "cquery", "capprove"},
    "sanc_disb": {"fsanc", "agmt", "cpcs", "disb"},
    "monitor": {"stock", "cov", "collect"},
}

# Release 414: the new structure's own folders are codes too (app.repositories.folders),
# each with the rows that now live in it. A reader may file under either.
from app.repositories import folders as _folders  # noqa: E402

READER_ROWS.update({leaf: {k for k, _, _ in _folders.ROWS.get(leaf, [])} for leaf in _folders.LEAVES})


def reader_slot(base: str, section: str | None, row: str | None) -> str:
    """The slot for a reader's document: on ``row`` when that row is in ``section``."""
    base = base.split("~")[-1]
    if row and section and row in READER_ROWS.get(section, set()):
        return f"{row}~{base}"
    return base


FOUND_KINDS = ("email", "drive")
PAGE_PLACE_VERSION = 1                 # of the first-page placing below
HEAD_KEPT = 3500                       # characters of a first page handed back to a reader


def waits_unsorted(doc: Any) -> bool:
    """A found file in "To be sorted" that nobody has placed: loose in From e-mail / From
    Drive, in a reader's own slot, not accepted, rejected or moved by a person."""
    return ((doc.section or "") in _folders.UNSORTED and str(doc.slot_key or "").startswith("x_")
            and doc.status in ("On File", "Pending") and not (doc.meta or {}).get("moved"))


async def place_from_page(session: AsyncSession, tenant_id: uuid.UUID, doc: Any, head: str | None,
                          meta: dict[str, Any], *, actor: str = "PRISM") -> str | None:
    """Release 416: a found file that waits in "To be sorted" goes to the folder its FIRST
    PAGE says it belongs in (a scan's page read by OCR): "STATEMENT OF ACCOUNT" → Bank
    Statements, a balance sheet → Financial Statements. ``meta`` is the document's meta
    being built (the caller stores it). Returns the folder, or None when the page does not
    say — the file then waits for the model, and after it for a person."""
    if not waits_unsorted(doc):
        return None
    meta["place_v"] = PAGE_PLACE_VERSION            # looked at: not tried again
    companies: list[str] = []
    if doc.entity_id is not None:
        e = await session.get(Entity, doc.entity_id)
        if e is not None:
            companies = [x for x in (e.display_name, e.legal_name) if x]
    name = doc.original_filename or doc.title or ""
    hit = _folders.page_place(head, companies,
                              sheet=name.lower().endswith((".xlsx", ".xlsm", ".xls", ".csv")))
    if hit is None:
        return None
    leaf, row, kind = hit
    was = {"section": doc.section, "slot_key": doc.slot_key}
    doc.section, doc.slot_key = leaf, reader_slot(doc.slot_key or "", leaf, row)
    if meta.get("review") != "team-drive":          # the team's own filing stays the team's
        meta.update(review="placed", placed_by=f"its first page ({kind})")
    session.add(AuditLog(tenant_id=tenant_id, actor=actor, action="document.resection",
                         resource_type="documents", resource_id=str(doc.id),
                         changes={"section": {"from": was["section"], "to": leaf},
                                  "slot_key": {"from": was["slot_key"], "to": doc.slot_key},
                                  "by": f"its first page ({kind})"}))
    return leaf


# Release 424 — whose paper it is. A tax paper or a PAN is filed with the COMPANY's by its
# name ("M Srinivas FY2324 ITR Ack", "MSC PAN"): the name cannot tell a promoter's return
# from the company's. Its first page can: an acknowledgement or a PAN made out to a person
# moves to Promoter KYC, under that person. Only a file a reader filed, that no person
# accepted or moved — and only once.
WHOSE_VERSION = 1
WHOSE_SECTIONS = ("fin", "kyc", "fin_stmt", "kyc_borrower")
WHOSE_NAME = r"\mitr\M|\mit ?(ack|return)|acknowledg|computation|\m26 ?as\M|income.?tax|\mpan\M|pan ?card"
_WHOSE_NAME_RX = re.compile(WHOSE_NAME.replace("\\m", "\\b").replace("\\M", "\\b"), re.I)


def waits_whose(doc: Any) -> bool:
    name = re.sub(r"[_\-.]+", " ", doc.original_filename or doc.title or "")
    return ((doc.section or "") in WHOSE_SECTIONS and is_reader_slot(doc.slot_key)
            and doc.status in ("On File", "Pending") and not (doc.meta or {}).get("moved")
            and bool(_WHOSE_NAME_RX.search(name)))


async def whose_from_page(session: AsyncSession, tenant_id: uuid.UUID, doc: Any, head: str | None,
                          meta: dict[str, Any], *, actor: str = "PRISM") -> str | None:
    """Move a person's tax paper or PAN out of the company's folders (see above). Returns
    the folder it went to, or None when the page is the company's or does not say."""
    if not waits_whose(doc):
        return None
    meta["whose_v"] = WHOSE_VERSION                 # looked at: not tried again
    companies: list[str] = []
    if doc.entity_id is not None:
        e = await session.get(Entity, doc.entity_id)
        if e is not None:
            companies = [x for x in (e.display_name, e.legal_name) if x]
    hit = _folders.page_place(head, companies)
    if hit is None or hit[0] != "kyc_promoter":
        return None
    leaf, row, kind = hit
    was = {"section": doc.section, "slot_key": doc.slot_key}
    doc.section, doc.slot_key = leaf, reader_slot(doc.slot_key or "", leaf, row)
    by = f"its first page ({kind}, a person's)"
    if meta.get("review") != "team-drive":
        meta.update(review="placed", placed_by=by)
    session.add(AuditLog(tenant_id=tenant_id, actor=actor, action="document.resection",
                         resource_type="documents", resource_id=str(doc.id),
                         changes={"section": {"from": was["section"], "to": leaf},
                                  "slot_key": {"from": was["slot_key"], "to": doc.slot_key}, "by": by}))
    return leaf


def found_by_reader(meta: dict[str, Any] | None) -> bool:
    """A document a reader FOUND (mail, Drive) — not one a person uploaded."""
    return any(isinstance(s, dict) and s.get("kind") in FOUND_KINDS
               for s in ((meta or {}).get("sources") or []))


def needs_review(doc: Any) -> bool:
    """Waits for a person only where PRISM was unsure (Dec 2026): a FOUND document that no
    one accepted or rejected, that PRISM could not place, and that is not the team's own
    Drive filing. A person's upload, a placed document, a team-Drive file: on file."""
    meta = doc.meta or {}
    return (doc.status not in ("Verified", "Rejected") and found_by_reader(meta)
            and meta.get("review") not in ("team-drive", "placed"))


def is_reader_slot(slot: str | None) -> bool:
    return bool(slot and (slot.startswith("x_") or "~x_" in slot))


def _stem(name: str | None) -> str:
    return re.sub(r"\.[A-Za-z0-9]{1,6}$", "", (name or "").strip()) or "document"


def _label(kind: str, meta: dict[str, Any], account: str | None) -> str:
    if kind == "email":
        bits = [f"E-mail: {meta.get('subject') or '(no subject)'}"]
        if meta.get("from"):
            bits.append(f"from {meta['from']}")
        return " · ".join(bits)[:200]
    if kind == "drive":
        return f"Drive: {meta.get('path') or meta.get('folder') or ''}".strip()[:200]
    return f"Uploaded by {account or 'someone'}"[:200]


def later_folder(doc: Any, kind: str, section: str | None, row: str | None,
                 meta: dict[str, Any]) -> tuple[str, str | None, str, bool] | None:
    """Release 425 — the folder a LATER source gives a file already on record.

    A file is filed once, by whichever source reaches it first: with every analyst's mailbox
    and Drive connected, that is often a colleague's mail (To or CC) before the team's own
    Drive folder. The copy is linked, never filed again — but the first to arrive must not
    decide the folder for good:

    * a file nobody could place ("To be sorted") takes the folder any later source gives;
    * a file a reader placed by its name or its words gives way to the folder the TEAM keeps
      it in on Drive (``team_folder`` and ``folder_placed``: a Drive folder said so, not
      just the file's name).

    Never a person's upload, a file on a person's row, one a person moved, accepted or
    rejected, or one the team's Drive folder already placed. Returns ``(folder, row, how,
    team)`` or None."""
    if not section or section in _folders.UNSORTED:
        return None
    m = doc.meta or {}
    if not is_reader_slot(doc.slot_key) or doc.status not in ("On File", "Pending") or m.get("moved"):
        return None
    team = kind == "drive" and bool(meta.get("team_folder")) and bool(meta.get("folder_placed"))
    now_row = (doc.slot_key or "").split("~")[0] if "~" in (doc.slot_key or "") else None
    if (doc.section or "") in _folders.UNSORTED:
        how = "the team's Drive folder" if team else str(meta.get("placed_by") or "its name and folders")
        return section, row, how, team
    if team and m.get("review") != "team-drive" and (section != doc.section or (row and row != now_row)):
        return section, row, "the team's Drive folder", True
    return None


async def _note_source(doc: Document, kind: str, account: str | None, name: str | None,
                       meta: dict[str, Any], actor: str) -> None:
    entry = {"kind": kind, "account": account, "name": name,
             "at": meta.get("date") or datetime.now(UTC).isoformat(),
             "label": _label(kind, meta, account)}
    for k in ("link", "path", "subject", "from"):
        if meta.get(k):
            entry[k] = str(meta[k])[:300]
    current = dict(doc.meta or {})
    sources = [s for s in (current.get("sources") or []) if isinstance(s, dict)]
    if not any(s.get("kind") == kind and s.get("account") == account and s.get("name") == name
               and s.get("label") == entry["label"] for s in sources):
        sources.append(entry)
    current["sources"] = sources[-SOURCES_KEPT:]
    doc.meta = current
    doc.updated_by = actor


async def ingest_document(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    actor: str,
    *,
    entity_id: uuid.UUID,
    data: bytes,
    filename: str | None,
    content_type: str | None,
    kind: str,
    source_ref: str,
    item_key: str | None = None,
    account: str | None = None,
    section: str | None = None,
    title: str | None = None,
    meta: dict[str, Any] | None = None,
    row: str | None = None,
    passwords: list[str] | None = None,
) -> dict[str, Any]:
    """``passwords``: what the mail this file came with says its password is. Tried on a
    file that is locked — this one, or the locked copy already on file — and never kept
    (release 440)."""
    from app.repositories import unlock as _unlock

    async def _kept(d: Document | None) -> Document | None:
        # a locked file PRISM has since opened leads to its unlocked copy
        for _ in range(4):
            if d is None or d.status != "Superseded" or not d.superseded_by:
                break
            nxt = await session.get(Document, d.superseded_by)
            if nxt is None or not (nxt.meta or {}).get("unlocked"):
                break
            d = nxt
        return d

    async def _opened(out: dict[str, Any]) -> dict[str, Any]:
        d = out.get("document")
        if passwords and d is not None and _unlock.is_locked(d):
            got = await _unlock.unlock_document(session, tenant_id, actor, d, passwords,
                                                how="the password written in the mail")
            if got is not None:
                out = {**out, "document": got, "unlocked": True}
        return out

    if kind not in KINDS:
        raise ValidationAppError(f"kind must be one of {', '.join(KINDS)}.")
    source_ref = (source_ref or "").strip()
    if not source_ref or len(source_ref) > 300:
        raise ValidationAppError("source_ref is required (at most 300 characters).")
    if not data:
        raise ValidationAppError("The file is empty.")
    meta = dict(meta or {})
    entity = (await session.execute(select(Entity).where(
        Entity.tenant_id == tenant_id, Entity.id == entity_id,
        Entity.deleted_at.is_(None)))).scalar_one_or_none()
    if entity is None:
        raise NotFoundError(f"entity '{entity_id}' not found.")

    # One company at a time: two readers handing in the same file at the same moment
    # must not both find "nothing on file" and both create it.
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
                          {"k": f"ingest:{tenant_id}:{entity_id}"})

    # 1. this exact source item, filed before
    seen = (await session.execute(select(DocumentSource).where(
        DocumentSource.tenant_id == tenant_id, DocumentSource.kind == kind,
        DocumentSource.source_ref == source_ref))).scalar_one_or_none()
    if seen is not None:
        # The ref is unique across the tenant; a hit under another company says so and
        # nothing more — that company's file is not the caller's to see.
        if seen.entity_id != entity_id:
            raise ConflictError("This source item is already filed for another company.")
        doc = await _kept(await session.get(Document, seen.document_id))
        return await _opened({"outcome": "seen", "document": doc, "source_id": seen.id})

    # A damaged PDF is put right first (so its copies match), and what it says is read.
    analysis = await analyse_file(data, filename, read_pictures=not section)
    data = analysis["data"]
    checksum = hashlib.sha256(data).hexdigest()

    async def _link(doc: Document, outcome: str) -> dict[str, Any]:
        assert meta is not None             # made a dict above; mypy does not carry that in here
        src = DocumentSource(tenant_id=tenant_id, document_id=doc.id, entity_id=entity_id,
                             kind=kind, source_ref=source_ref, item_key=item_key,
                             account=account, name=(filename or "")[:300] or None,
                             outcome=outcome, meta=meta or None)
        session.add(src)
        await _note_source(doc, kind, account, filename, meta, actor)
        if meta.get("period") or meta.get("what"):
            # what the reader read off it: the months it covers, what it is
            m = dict(doc.meta or {})
            for k in ("period", "what"):
                if meta.get(k):
                    m.setdefault(k, meta[k])
            doc.meta = m
        # Release 414: the team's own Drive folders say the year ("FY26") and whose paper
        # it is (a person's folder under Promoter KYC). The first source to say so stands;
        # an Admin's Move still changes it.
        year = _folders._fy_year(str(meta.get("fy") or "").upper().replace(" ", ""))
        person = " ".join(str(meta.get("person") or "").split())[:120]
        if year or person:
            m = dict(doc.meta or {})
            if year:
                m.setdefault("fy", _folders.fy_label(year))
            if person:
                m.setdefault("person", person)
            doc.meta = m
        if doc.status in ("On File", "Pending") and (
                (kind == "drive" and meta.get("team_folder")) or meta.get("placed")):
            # A file in the team's own customer folder is the team's filing, and a file
            # the reader could place (by its name and folders, or by reading it) is on
            # file too: not waiting for review — it can still be accepted, moved or
            # rejected. Only what could not be placed waits for a person (release 390).
            m = dict(doc.meta or {})
            m.setdefault("review", "team-drive" if kind == "drive" and meta.get("team_folder") else "placed")
            if meta.get("placed"):
                m.setdefault("placed_by", meta.get("placed_by") or meta.get("placed"))
            doc.meta = m
        if outcome == "duplicate":
            # the copy is linked, not filed again; the later source may still say the folder
            adopt = later_folder(doc, kind, section, row, meta)
            if adopt:
                to, to_row, how, team = adopt
                was = {"section": doc.section, "slot_key": doc.slot_key}
                doc.section = to[:80]
                doc.slot_key = reader_slot(doc.slot_key or "", to, to_row)
                m = dict(doc.meta or {})
                m.update(review="team-drive" if team else "placed", placed_by=how)
                doc.meta = m
                session.add(AuditLog(tenant_id=tenant_id, actor=actor, action="document.resection",
                                     resource_type="documents", resource_id=str(doc.id),
                                     changes={"section": {"from": was["section"], "to": doc.section},
                                              "slot_key": {"from": was["slot_key"], "to": doc.slot_key},
                                              "by": how}))
        await session.flush()
        await session.refresh(doc)          # server-side updated_at / version, for the answer
        return {"outcome": outcome, "document": doc, "source_id": src.id}

    # 2. the same bytes, already held by this company (live first, then any)
    same = (await session.execute(select(Document).where(
        Document.tenant_id == tenant_id, Document.entity_id == entity_id,
        Document.checksum == checksum).order_by(
            Document.deleted_at.is_(None).desc(),
            Document.status.in_(DEAD).asc(),
            Document.created_at.asc()).limit(1))).scalar_one_or_none()
    if same is not None:
        return await _opened(await _link(await _kept(same) or same, "duplicate"))

    # 2b. the same CONTENT (release 401) — a copy saved again, downloaded again, sent by
    # mail and put in Drive. A copy PRISM itself folded into another (Superseded) leads
    # to the one kept.
    if analysis.get("content_key"):
        same = (await session.execute(select(Document).where(
            Document.tenant_id == tenant_id, Document.entity_id == entity_id,
            Document.content_key == analysis["content_key"],
            Document.status != "Superseded").order_by(
                Document.deleted_at.is_(None).desc(),
                Document.status.in_(DEAD).asc(),
                Document.created_at.asc()).limit(1))).scalar_one_or_none()
        if same is not None:
            meta = {**meta, "matched_by": "content"}
            return await _link(same, "duplicate")

    # 3. a new revision of an item filed before: same place, supersedes the old one.
    #    Only this company's: a Drive file that moved to another customer's folder (or a
    #    folder mapped again to the right company) is a new paper for THIS company, not
    #    a version that would be stored on — and supersede — the other company's copy.
    prev: Document | None = None
    if item_key:
        prev = (await session.execute(
            select(Document).join(DocumentSource, DocumentSource.document_id == Document.id)
            .where(DocumentSource.tenant_id == tenant_id, DocumentSource.item_key == item_key,
                   DocumentSource.entity_id == entity_id,
                   Document.deleted_at.is_(None), Document.status.notin_(DEAD))
            .order_by(DocumentSource.seen_at.desc()).limit(1))).scalar_one_or_none()
    if prev is not None and prev.slot_key and prev.section:
        doc = await store_and_register(
            session, tenant_id, actor, subject_type=prev.subject_type,
            subject_id=prev.subject_id, data=data, filename=filename,
            content_type=content_type, slot_key=prev.slot_key, section=prev.section,
            title=prev.title, is_required=prev.is_required, allow_duplicate=True,
            analysis=analysis)
        return await _opened(await _link(doc, "version"))

    # 4. new: a loose paper in the folder the reader suggested
    slot = reader_slot("x_" + hashlib.sha256(f"{kind}:{source_ref}".encode()).hexdigest()[:12],
                       section, row)
    doc = await store_and_register(
        session, tenant_id, actor, subject_type="Entity", subject_id=entity_id, data=data,
        filename=filename, content_type=content_type, slot_key=slot,
        section=(section or ("From Drive" if kind == "drive" else "From email"))[:80],
        title=(title or _stem(filename))[:300], allow_duplicate=True, analysis=analysis)
    if not section:
        # Neither its name, its folders nor the reader's own reading placed it: what its
        # first page IS may (release 416). Still unplaced, the page's words go back to the
        # reader, which has the model read them — that is how a scan gets read.
        m = dict(doc.meta or {})
        await place_from_page(session, tenant_id, doc, analysis.get("head"), m, actor=actor)
        doc.meta = m
        await session.flush()
    elif section in WHOSE_SECTIONS:
        # a tax paper or PAN its name filed with the company's: the page says whose it is
        m = dict(doc.meta or {})
        m.update(_folders.read_page(analysis.get("head")))
        await whose_from_page(session, tenant_id, doc, analysis.get("head"), m, actor=actor)
        doc.meta = m
        await session.flush()
    out = await _opened(await _link(doc, "new"))
    if not out.get("unlocked") and waits_unsorted(doc) and analysis.get("head"):
        out["head"] = str(analysis["head"])[:HEAD_KEPT]
    return out


async def duplicate_groups(session: AsyncSession, tenant_id: uuid.UUID, *,
                           limit: int = 200) -> list[dict[str, Any]]:
    """Live documents that share their bytes with another live document of the same
    company — the copies that arrived before deduplication existed. Read-only: a person
    decides which to keep and removes the rest from the Data Register."""
    live = (Document.tenant_id == tenant_id, Document.deleted_at.is_(None),
            Document.status.notin_(DEAD), Document.checksum.is_not(None))
    groups = (await session.execute(
        select(Document.entity_id, Document.checksum, func.count().label("n"))
        .where(*live).group_by(Document.entity_id, Document.checksum)
        .having(func.count() > 1).order_by(func.count().desc()).limit(limit))).all()
    out: list[dict[str, Any]] = []
    for entity_id, checksum, n in groups:
        rows = (await session.execute(select(Document).where(
            *live, Document.checksum == checksum,
            (Document.entity_id == entity_id) if entity_id else Document.entity_id.is_(None))
            .order_by(Document.created_at.asc()))).scalars().all()
        name = None
        if entity_id:
            ent = await session.get(Entity, entity_id)
            name = (ent.display_name or ent.legal_name) if ent else None
        out.append({
            "entity_id": str(entity_id) if entity_id else None, "entity_name": name,
            "checksum": checksum, "copies": n,
            "documents": [{"id": str(d.id), "title": d.title, "section": d.section,
                           "slot_key": d.slot_key, "status": d.status,
                           "original_filename": d.original_filename,
                           "uploaded_by": d.uploaded_by,
                           "uploaded_at": d.uploaded_at.isoformat() if d.uploaded_at else None}
                          for d in rows],
        })
    return out
