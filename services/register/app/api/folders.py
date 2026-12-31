"""The Data Register's folder structure over HTTP (release 414).

* ``GET  /v1/documents/folders`` — the structure itself (every folder, what goes in it,
  its checklist rows), for the screens.
* ``GET  /v1/entities/{id}/documents/places`` — where each of the company's documents is
  in the structure, and the company's deals (the folders under Evam Workings).
* ``POST /v1/documents/{id}/move`` — an ADMIN or MANAGEMENT moves a document to another folder (and
  can set its year, person or deal). Nothing else about the document changes.

The structure and the rules are in :mod:`app.repositories.folders`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.custom import _ensure_company_read
from app.core.errors import ForbiddenError, NotFoundError, ValidationAppError
from app.core.router import api_router
from app.core.security import RequestContext, get_context
from app.db.base import AuditLog
from app.models import Document
from app.models.trackers import AssetMonetisation, LendingTracker, SyndicationTracker
from app.repositories import briefs, dedupe, folders
from app.repositories.ingest import DEAD, needs_review

router = api_router()
RECORDS_KEPT = 100                       # entries listed per folder, newest first
LOG_KEPT = 500                           # ... and of a company's log of interactions
_TRACKERS: dict[str, Any] = {"Lending": LendingTracker, "Syndication": SyndicationTracker,
                             "AssetMonetisation": AssetMonetisation}


async def company_products(ctx: RequestContext, entity_id: uuid.UUID) -> dict[str, list[dict[str, Any]]]:
    """The company's deals by kind, newest first: the folders under Evam Workings."""
    out: dict[str, list[dict[str, Any]]] = {}
    for kind, model in _TRACKERS.items():
        rows = (await ctx.session.execute(select(model.id, model.created_at).where(
            model.tenant_id == ctx.tenant_id, model.entity_id == entity_id, model.deleted_at.is_(None))
            .order_by(model.created_at.desc()))).all()
        out[kind] = [{"id": rid, "started": at} for rid, at in rows]
    return out


async def company_people(ctx: RequestContext, entity_id: uuid.UUID, docs: Any = None) -> dict[str, Any]:
    """The people the company's papers are about, and its own names (release 426): what
    :func:`folders.place` needs to put a paper under the person its file name says."""
    from app.models import Entity

    ent = await ctx.session.get(Entity, entity_id)
    names = [x for x in ((ent.display_name, ent.legal_name) if ent is not None else ()) if x]
    if docs is None:
        docs = (await ctx.session.execute(select(Document).options(dedupe._light()).where(
            Document.tenant_id == ctx.tenant_id, Document.entity_id == entity_id,
            Document.deleted_at.is_(None), Document.status.notin_(DEAD)))).scalars().all()
    return folders.people_of(docs, names)


@router.get("/v1/documents/folders", tags=["Documents"],
            summary="The Data Register's folder structure")
async def folder_structure(ctx: RequestContext = Depends(get_context)) -> Any:
    return folders.template()


@router.get("/v1/entities/{entity_id}/documents/places", tags=["Documents"],
            summary="Where each of a company's documents is in the folder structure")
async def document_places(entity_id: uuid.UUID, ctx: RequestContext = Depends(get_context)) -> Any:
    await _ensure_company_read(ctx, entity_id)
    products = await company_products(ctx, entity_id)
    docs = (await ctx.session.execute(select(Document).options(dedupe._light()).where(
        Document.tenant_id == ctx.tenant_id, Document.entity_id == entity_id,
        Document.deleted_at.is_(None), Document.status.notin_(DEAD)))).scalars().all()
    people = await company_people(ctx, entity_id, docs)
    return {
        "entity_id": str(entity_id),
        "products": [{"kind": kind, "id": str(p["id"]), "title": folders.product_label(kind, p["started"]),
                      "fy": folders.fy_label(folders.fy_of(p["started"])) if p["started"] else None}
                     for kind, items in products.items() for p in items],
        "places": {str(d.id): folders.place(d, products, people) for d in docs},
    }


@router.get("/v1/entities/{entity_id}/documents/records", tags=["Documents"],
            summary="What PRISM itself holds for a company, by Evam Intelligence folder")
async def folder_records(entity_id: uuid.UUID, ctx: RequestContext = Depends(get_context)) -> Any:
    """The entries PRISM made that belong in a folder beside its files: the company's log
    of interactions (VOCX), the news PULSE filed (PULSE) and IRG versions (a CAM draft is a
    file already; the Chitti folder is empty until Chitti saves answers). Titles and dates
    only — each is opened on its own screen, with that screen's own access rules."""
    from app.models.irg import IrgVersion
    from app.models.prism import ExternalIntelligence

    await _ensure_company_read(ctx, entity_id)
    out: dict[str, list[dict[str, Any]]] = {"in_vox": [], "in_pulse": [], "cipher_irg": []}
    # VOCX: the company's whole log (release 427) — every VOCX conversation, e-mail, call
    # and meeting on its timeline, each with what was said and agreed. (425 listed only what
    # was logged from VOCX itself: one entry for a company with a hundred on its timeline.)
    # The screen opens on the VOCX conversations and shows the rest when asked (435).
    for t in await briefs.entries(ctx.session, ctx.tenant_id, entity_id, limit=LOG_KEPT):
        kind = briefs.kind_of(t)
        said = _whole(" ".join((t.summary or "").split())) or f"{briefs.KIND_LABEL[kind]} logged"
        step = briefs.next_step(t.next_action)
        if len(step) > 240:                      # to its last whole word (it was cut at 160, mid-word)
            step = step[:240].rsplit(" ", 1)[0] + " …"
        note = " · ".join(x for x in (
            (t.interaction_type or "").replace("VOX conversation", "VOCX conversation"),
            (t.direction or "").lower(),
            f"with {t.contact_name}" if t.contact_name else "",
            f"logged by {t.performed_by}" if t.performed_by else "",
            f"next: {step}" if step else "") if x)
        out["in_vox"].append({"id": str(t.id), "title": said, "at": t.occurred_at.isoformat(),
                              "note": note, "kind": kind, "kind_label": briefs.KIND_LABEL[kind]})
    # PULSE: the news about the company — good, bad and ugly — and what the official records
    # say (release 425). The gradings PULSE makes of the company's e-mail are not news: they
    # are on the timeline with the mail itself, and filled this folder with one conversation
    # four times over.
    alerts = (await ctx.session.execute(select(ExternalIntelligence).where(
        ExternalIntelligence.tenant_id == ctx.tenant_id, ExternalIntelligence.entity_id == entity_id,
        ExternalIntelligence.deleted_at.is_(None), ExternalIntelligence.is_dismissed.is_(False),
        ExternalIntelligence.intel_type.in_(("News", "Regulatory")))
        .order_by(func.coalesce(ExternalIntelligence.observed_at, ExternalIntelligence.created_at).desc())
        .limit(RECORDS_KEPT))).scalars().all()
    for a in alerts:
        pay = a.payload or {}
        tone = str(pay.get("severity") or _TONE_OF.get(a.signal or "", "")).lower()
        who = str(pay.get("publisher") or "") or str(a.source or "").removeprefix("PULSE:")
        why = " ".join(str(pay.get("reason") or a.summary or "").split())[:200]
        kind = "official record" if a.intel_type == "Regulatory" else ""
        out["in_pulse"].append({"id": str(a.id), "title": a.title or a.intel_type,
                                "at": (a.observed_at or a.created_at).isoformat(),
                                "tone": tone if tone in ("good", "bad", "ugly", "policy") else None,
                                "note": " · ".join(x for x in (kind, who, why) if x), "url": a.url,
                                "kind": "news", "kind_label": "News"})
    grades = (await ctx.session.execute(select(IrgVersion).where(
        IrgVersion.tenant_id == ctx.tenant_id, IrgVersion.entity_id == entity_id,
        IrgVersion.deleted_at.is_(None)).order_by(IrgVersion.version_no.desc())
        .limit(RECORDS_KEPT))).scalars().all()
    # A version whose report is in the folder as a file (release 429) is that file: it is
    # not listed a second time as an entry.
    filed = {(m or {}).get("irg_version") for m in (await ctx.session.execute(select(Document.meta).where(
        Document.tenant_id == ctx.tenant_id, Document.entity_id == entity_id, Document.deleted_at.is_(None),
        Document.section == "cipher_irg", Document.status.notin_(DEAD)))).scalars()}
    for g in grades:
        if g.version_no in filed:
            continue
        score = f" ({float(g.score):g})" if g.score is not None else ""
        out["cipher_irg"].append({"id": str(g.id), "at": g.created_at.isoformat(), "note": g.action or "",
                                  "title": f"IRG version {g.version_no}: {g.rating or 'no grade'}{score}"})
    return {"entity_id": str(entity_id), "records": out}


_TONE_OF = {"RED": "ugly", "AMBER": "bad", "GREEN": "good", "BLUE": "policy"}


def _whole(said: str) -> str:
    """A summary that was cut where its column ends (300 characters, mid-word: "seeking
    corrected prope") is shown to its last whole word, with the sign that it goes on."""
    if len(said) < 295 or said[-1] in ".!?)”\"'":
        return said
    return said.rsplit(" ", 1)[0].rstrip(",;:–-") + " …"


class MoveIn(BaseModel):
    folder: str = Field(description="The folder's code (GET /v1/documents/folders), or "
                                    "'From email' / 'From Drive' for To be sorted")
    row: str | None = Field(default=None, description="A checklist row of that folder, or null")
    fy: str | None = Field(default=None, description="'FY26' to set the year; '' to let PRISM read it again")
    person: str | None = Field(default=None, description="Promoter KYC: whose paper it is")
    product_id: uuid.UUID | None = Field(default=None, description="Evam Workings: which deal")


@router.post("/v1/documents/{doc_id}/move", tags=["Documents"],
             summary="Admin / Management: move a document to another folder of the structure")
async def move_document(doc_id: uuid.UUID, payload: MoveIn,
                        ctx: RequestContext = Depends(get_context)) -> Any:
    """Only an Admin or Management moves a document (Management from release 418). The file,
    its name, its status and its history stay as they are; the folder (and, when given, the
    row, year, person or deal) changes, and where it was is kept in ``meta.moved`` and in
    the audit trail."""
    if ctx.user is None or not ({"Admin", "Management"} & set(ctx.user.roles)):
        raise ForbiddenError("Only an Admin or Management can move a document to another folder.")
    doc = (await ctx.session.execute(select(Document).options(dedupe._light()).where(
        Document.tenant_id == ctx.tenant_id, Document.id == doc_id,
        Document.deleted_at.is_(None)))).scalar_one_or_none()
    if doc is None:
        raise NotFoundError(f"document '{doc_id}' not found.")
    folder = payload.folder.strip()
    if folder not in folders.LEAVES and folder not in folders.UNSORTED:
        raise ValidationAppError(f"'{folder}' is not a folder of the Data Register.")
    row = (payload.row or "").strip() or None
    if row and folders.ROW_LEAF.get(row) != folder:
        raise ValidationAppError(f"'{row}' is not a checklist row of that folder.")
    meta = dict(doc.meta or {})
    was = {"section": doc.section, "slot_key": doc.slot_key,
           **{k: meta[k] for k in ("fy", "person", "product") if k in meta}}
    base = (doc.slot_key or "").split("~")[-1] or f"x_{uuid.uuid4().hex[:12]}"
    if not base.startswith("x_"):
        base = f"x_{uuid.uuid4().hex[:12]}"       # it sat on a person's row: now a file of its own
    doc.section = folder
    doc.slot_key = f"{row}~{base}" if row else base
    if payload.fy is not None:
        fy = payload.fy.strip().upper().replace(" ", "")
        if fy and folders._fy_year(fy) is None:
            raise ValidationAppError("The year is written like FY26.")
        meta.pop("fy", None)
        if fy:
            meta["fy"] = folders.fy_label(folders._fy_year(fy) or 0)
    if payload.person is not None:
        meta.pop("person", None)
        if payload.person.strip():
            meta["person"] = " ".join(payload.person.split())[:120]
    if payload.product_id is not None:
        meta["product"] = str(payload.product_id)
    meta["moved"] = {"by": ctx.actor, "at": datetime.now(UTC).isoformat(), "from": was}
    if needs_review(doc):
        # a found paper waiting for someone to say where it goes: an Admin just did
        meta.update({"review": "placed", "placed_by": f"moved by {ctx.actor}"})
    doc.meta = meta
    doc.updated_by = ctx.actor
    ctx.session.add(AuditLog(tenant_id=ctx.tenant_id, actor=ctx.actor, action="document.moved",
                             resource_type="documents", resource_id=str(doc.id),
                             changes={"from": was, "to": {"section": doc.section, "slot_key": doc.slot_key}}))
    await ctx.session.flush()
    products = await company_products(ctx, doc.entity_id) if doc.entity_id else {}
    people = await company_people(ctx, doc.entity_id) if doc.entity_id else None
    return {"id": str(doc.id), "place": folders.place(doc, products, people)}
