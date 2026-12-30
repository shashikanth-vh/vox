"""The brief of a company's interactions (release 427).

A company's log runs to a hundred e-mails, calls and VOX conversations. Above them the
Documents screen shows one short account of all of it: where things stand, with whom,
what is open, what to watch. PULSE writes it with Sarvam; the Register keeps it and
serves it under the company's own read rules.

    GET  /v1/entities/{id}/interactions/brief     the brief, what it covers, the plain facts
    POST /v1/entities/{id}/interactions/brief     ask for it to be written (again)
    GET  /v1/interactions/briefs/owed             PULSE: the companies waiting, with their log
    POST /v1/interactions/briefs/written          PULSE: the brief, or why it could not be written

PULSE reads a company's log only through ``owed``: only for a company somebody who may
read it has asked about, and only on the ``write_briefs`` grant.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update

from app.api.custom import _ensure_company_read
from app.authz import engine as authz
from app.core.errors import ForbiddenError, NotFoundError
from app.core.router import api_router
from app.core.security import RequestContext, get_context
from app.models.briefs import InteractionBrief
from app.models.registry import Entity
from app.repositories import briefs

router = api_router(tags=["Interactions"])


async def _view(ctx: RequestContext, entity_id: uuid.UUID) -> dict[str, Any]:
    rows = await briefs.entries(ctx.session, ctx.tenant_id, entity_id)
    total, fingerprint = await briefs.log_state(ctx.session, ctx.tenant_id, entity_id)
    row = await briefs.stored(ctx.session, ctx.tenant_id, entity_id)
    return {"entity_id": str(entity_id), **briefs.state(row, total, fingerprint), "facts": briefs.facts(rows)}


@router.get("/v1/entities/{entity_id}/interactions/brief",
            summary="The brief of everything logged against a company, and what it covers")
async def read_brief(entity_id: uuid.UUID, ctx: RequestContext = Depends(get_context)) -> Any:
    """``brief`` is null until one is written. ``stale`` says the log changed since
    (``new_since`` entries added); ``writing`` that PULSE has been asked."""
    await _ensure_company_read(ctx, entity_id)
    return await _view(ctx, entity_id)


@router.post("/v1/entities/{entity_id}/interactions/brief",
             summary="Ask for the company's brief to be written from its log as it stands")
async def ask_brief(entity_id: uuid.UUID, ctx: RequestContext = Depends(get_context)) -> Any:
    """Anyone who may read the company may ask. PULSE writes within a minute or so; a
    company with nothing logged has nothing to brief."""
    await _ensure_company_read(ctx, entity_id)
    known = (await ctx.session.execute(select(Entity.id).where(
        Entity.tenant_id == ctx.tenant_id, Entity.id == entity_id,
        Entity.deleted_at.is_(None)))).scalar_one_or_none()
    if known is None:
        raise NotFoundError(f"company '{entity_id}' not found.")
    total, _ = await briefs.log_state(ctx.session, ctx.tenant_id, entity_id)
    if total:
        await briefs.want(ctx.session, ctx.tenant_id, entity_id, ctx.actor or "")
        await ctx.session.flush()
    return await _view(ctx, entity_id)


def _writer(ctx: RequestContext) -> None:
    """PULSE on its own key (the ``write_briefs`` grant); an Admin, who reads every
    company anyway, to see what is waiting."""
    if ctx.user is None:
        authz.enforce_operation(None, "write_briefs")
        return
    if "Admin" not in set(ctx.user.roles):
        raise ForbiddenError("PULSE writes the briefs; an Admin may look at what is waiting.")


@router.get("/v1/interactions/briefs/owed", summary="Writer: the companies whose brief is asked for")
async def owed_briefs(ctx: RequestContext = Depends(get_context),
                      limit: int = Query(default=2, ge=1, le=10)) -> Any:
    """Oldest request first, each with the company's log, oldest entry first, as the
    writer reads it. A company whose log has since emptied is taken off the list."""
    _writer(ctx)
    waiting = (await ctx.session.execute(
        select(InteractionBrief, Entity.display_name, Entity.legal_name)
        .join(Entity, Entity.id == InteractionBrief.entity_id)
        .where(InteractionBrief.tenant_id == ctx.tenant_id, InteractionBrief.deleted_at.is_(None),
               InteractionBrief.wanted_at.is_not(None))
        .order_by(InteractionBrief.wanted_at.asc()).limit(limit))).all()
    items = []
    for row, display, legal in waiting:
        rows = await briefs.entries(ctx.session, ctx.tenant_id, row.entity_id)
        total, fingerprint = await briefs.log_state(ctx.session, ctx.tenant_id, row.entity_id)
        if not rows:
            await ctx.session.execute(update(InteractionBrief).where(
                InteractionBrief.id == row.id).values(wanted_at=None))
            continue
        items.append({"entity_id": str(row.entity_id), "company": display or legal or "the company",
                      "fingerprint": fingerprint, "total": total, "left_out": max(0, total - len(rows)),
                      "entries": [briefs.line(t) for t in reversed(rows)]})
    return {"items": items}


class _WrittenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_id: uuid.UUID
    fingerprint: str = Field(max_length=80)
    covers: int = Field(default=0, ge=0)
    brief: dict[str, Any] | None = None
    error: str | None = Field(default=None, max_length=2000)
    engine: str | None = Field(default=None, max_length=80)


@router.post("/v1/interactions/briefs/written", summary="Writer: the brief, or why it could not be written")
async def brief_written(payload: _WrittenIn, ctx: RequestContext = Depends(get_context)) -> Any:
    """Takes the company off the waiting list either way. A failure keeps the brief there
    was and shows the reason beside it."""
    _writer(ctx)
    text = briefs.clean(payload.brief)
    error = payload.error or (None if text else "The writer sent back nothing to show.")
    kept = await briefs.done(ctx.session, ctx.tenant_id, payload.entity_id, brief=text, error=error,
                             covers=payload.covers, fingerprint=payload.fingerprint, engine=payload.engine)
    if not kept:
        raise NotFoundError("Nobody asked for that company's brief.")
    return {"ok": True, "kept": text is not None}
