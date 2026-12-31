"""Tools → Review queue → Duplicates: one copy per company, by content (release 401, Dec 2026).

* ``GET  /v1/documents/duplicates/overview`` — per company: copies PRISM folded, and
  groups for a person to check (same-name scans whose numbers could not be read).
* ``GET  /v1/documents/duplicates/company/{entity_id}`` — that company's folded copies
  (each can be put back) and its groups to check.
* ``POST /v1/documents/duplicates/check?entity_id=`` — read that company's files now
  (instead of waiting for the background pass) and fold its copies.
* ``POST /v1/documents/duplicates/keep`` — a person's answer to a group: keep one, fold
  the others into it.
* ``POST /v1/documents/duplicates/not-same`` — a person's answer: these are different;
  never suggest (or fold) them together again.
* ``POST /v1/documents/{id}/unfold`` — put a folded copy back.

Reads follow the company's documents (the clients view: NONE refused, SCOPED its own
companies); every answer is a document write under ``upload_remove_documents``.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.custom import _ensure_company_read, _ensure_subject_scope, _explorer_scope
from app.core.errors import NotFoundError, ValidationAppError
from app.core.router import api_router
from app.core.security import RequestContext, get_context
from app.models import Document
from app.repositories import dedupe
from app.repositories.ingest import DEAD

router = api_router()


@router.get("/v1/documents/duplicates/overview", tags=["Documents"],
            summary="Duplicates: per company, copies folded and groups to check")
async def duplicates_overview(ctx: RequestContext = Depends(get_context)) -> Any:
    clause = await _explorer_scope(ctx)
    items = await dedupe.overview(ctx.session, ctx.tenant_id, clause)
    return {"items": items, "total": len(items),
            "still_reading": await dedupe.pending_count(ctx.session, ctx.tenant_id)}


@router.get("/v1/documents/duplicates/company/{entity_id}", tags=["Documents"],
            summary="Duplicates of one company: folded copies and groups to check")
async def duplicates_company(entity_id: uuid.UUID, ctx: RequestContext = Depends(get_context)) -> Any:
    await _ensure_company_read(ctx, entity_id)
    return {"entity_id": str(entity_id),
            "folded": await dedupe.folded_list(ctx.session, ctx.tenant_id, entity_id),
            "check": await dedupe.suggestions(ctx.session, ctx.tenant_id, entity_id),
            "still_reading": await dedupe.pending_count(ctx.session, ctx.tenant_id, entity_id)}


@router.post("/v1/documents/duplicates/check", tags=["Documents"],
             summary="Duplicates: read one company's files now and fold its copies")
async def duplicates_check(entity_id: uuid.UUID = Query(...),
                           ctx: RequestContext = Depends(get_context)) -> Any:
    await _ensure_subject_scope(ctx, "upload_remove_documents", "Entity", entity_id)
    # About 20 seconds of reading per call (well inside any proxy's timeout); the screen
    # calls again while files remain, showing how many are left.
    read = await dedupe.fingerprint_some(ctx.session, ctx.tenant_id, limit=400, entity_id=entity_id,
                                         budget_s=20)
    left = await dedupe.pending_count(ctx.session, ctx.tenant_id, entity_id)
    folded = await dedupe.tidy(ctx.session, ctx.tenant_id, entity_id=entity_id)
    return {"read": read, "folded": folded, "still_reading": left}


async def _docs(ctx: RequestContext, ids: list[uuid.UUID], *, live: bool = True) -> list[Document]:
    conds = [Document.tenant_id == ctx.tenant_id, Document.id.in_(ids), Document.deleted_at.is_(None)]
    if live:
        conds.append(Document.status.notin_(DEAD))
    rows = (await ctx.session.execute(
        select(Document).options(dedupe._light()).where(*conds))).scalars().all()
    if len(rows) != len(set(ids)):
        raise NotFoundError("Some of these documents are no longer on file — reload and try again.")
    companies = {d.entity_id for d in rows}
    if len(companies) != 1 or None in companies:
        raise ValidationAppError("These documents must all belong to one company.")
    await _ensure_subject_scope(ctx, "upload_remove_documents", "Entity", next(iter(companies)))
    return list(rows)


class _Keep(BaseModel):
    keep: uuid.UUID
    remove: list[uuid.UUID] = Field(min_length=1, max_length=50)


@router.post("/v1/documents/duplicates/keep", tags=["Documents"],
             summary="Duplicates: keep one document and fold the others into it")
async def duplicates_keep(payload: _Keep, ctx: RequestContext = Depends(get_context)) -> Any:
    if payload.keep in payload.remove:
        raise ValidationAppError("The document kept cannot also be removed.")
    docs = await _docs(ctx, [payload.keep, *payload.remove])
    by_id = {d.id: d for d in docs}
    keep = by_id[payload.keep]
    for rid in payload.remove:
        dedupe.fold_one(ctx.session, ctx.tenant_id, keep, by_id[rid], actor=ctx.actor, how="person")
    await ctx.session.flush()
    return {"kept": str(keep.id), "folded": len(payload.remove)}


class _NotSame(BaseModel):
    ids: list[uuid.UUID] = Field(min_length=2, max_length=50)


@router.post("/v1/documents/duplicates/not-same", tags=["Documents"],
             summary="Duplicates: these documents are different — never suggest them together again")
async def duplicates_not_same(payload: _NotSame, ctx: RequestContext = Depends(get_context)) -> Any:
    docs = await _docs(ctx, payload.ids)
    dedupe.mark_not_same(docs)
    await ctx.session.flush()
    return {"marked": len(docs)}


@router.post("/v1/documents/{doc_id}/unfold", tags=["Documents"],
             summary="Duplicates: put back a copy that was folded into another document")
async def duplicates_unfold(doc_id: uuid.UUID, ctx: RequestContext = Depends(get_context)) -> Any:
    doc = (await ctx.session.execute(select(Document).options(dedupe._light()).where(
        Document.tenant_id == ctx.tenant_id, Document.id == doc_id,
        Document.deleted_at.is_(None)))).scalar_one_or_none()
    if doc is None or doc.status != "Superseded" or not (doc.meta or {}).get("duplicate"):
        raise NotFoundError(f"document '{doc_id}' is not a folded copy.")
    await _ensure_subject_scope(ctx, "upload_remove_documents", "Entity", doc.entity_id)
    doc = await dedupe.unfold(ctx.session, ctx.tenant_id, doc, actor=ctx.actor)
    return {"id": str(doc.id), "status": doc.status}


@router.post("/v1/documents/{doc_id}/restore-name", tags=["Documents"],
             summary="Put back the name a file came with (PRISM named it from its content)")
async def restore_name(doc_id: uuid.UUID, ctx: RequestContext = Depends(get_context)) -> Any:
    """Release 410: a file whose name said nothing was named from its first page. This
    puts its own name back, and PRISM does not name it again."""
    from app.repositories import naming

    doc = (await ctx.session.execute(select(Document).options(dedupe._light()).where(
        Document.tenant_id == ctx.tenant_id, Document.id == doc_id,
        Document.deleted_at.is_(None)))).scalar_one_or_none()
    if doc is None or not (doc.meta or {}).get("original_name"):
        raise NotFoundError(f"document '{doc_id}' was not renamed by PRISM.")
    await _ensure_subject_scope(ctx, "upload_remove_documents", "Entity", doc.entity_id)
    name = await naming.restore(ctx.session, ctx.tenant_id, doc, actor=ctx.actor)
    return {"id": str(doc.id), "name": name}


class UnlockBody(BaseModel):
    password: str = Field(min_length=1, max_length=128)


@router.post("/v1/documents/{doc_id}/unlock", tags=["Documents"],
             summary="Open a password-locked file: PRISM keeps an unlocked copy, not the password")
async def unlock_document(doc_id: uuid.UUID, body: UnlockBody,
                          ctx: RequestContext = Depends(get_context)) -> Any:
    """Release 440. The password is used once, here, and is never stored or logged. The
    unlocked copy takes the locked file's place; the file as it came stays behind it."""
    from app.repositories import locked, unlock

    doc = (await ctx.session.execute(select(Document).where(
        Document.tenant_id == ctx.tenant_id, Document.id == doc_id,
        Document.deleted_at.is_(None)))).scalar_one_or_none()
    if doc is None:
        raise NotFoundError(f"document '{doc_id}' not found.")
    await _ensure_subject_scope(ctx, "upload_remove_documents", "Entity", doc.entity_id)
    if not unlock.is_locked(doc) and not await unlock.notice_lock(doc):   # stored before 440: look
        raise ValidationAppError("This file is not locked.")
    try:
        new = await unlock.unlock_document(ctx.session, ctx.tenant_id, ctx.actor, doc, [body.password],
                                           how=f"a password typed by {ctx.actor}")
    except locked.CannotUnlockError as exc:
        raise ValidationAppError(str(exc)) from None
    if new is None:
        raise ValidationAppError("That password does not open this file.")
    return {"id": str(new.id), "name": new.original_filename or new.title, "section": new.section,
            "locked_copy": str(doc.id)}
