"""IRG versions: record a finished grade, list a company's history, read one.

Who may do what follows who may RUN a grade: the IRG reads the company as the caller, so
anyone who can see the company (clients view READ or better, in scope when SCOPED) may
record the grade they ran and read its history — a Credit Head is read-only on clients
yet is the IRG's main user. Nothing here edits or deletes a version: the history is the
point.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.core.errors import ForbiddenError, NotFoundError
from app.core.router import api_router
from app.core.security import RequestContext, get_context

router = api_router(tags=["IRG"])

_SUMMARY = ("id", "entity_id", "company", "version_no", "rating", "score", "confidence_pct",
            "action", "pillars", "fingerprint", "created_at", "created_by")


class IrgVersionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_id: uuid.UUID
    company: str = Field(min_length=1, max_length=300)
    rating: str | None = Field(default=None, max_length=40)
    score: float | None = None
    confidence_pct: float | None = None
    action: str | None = Field(default=None, max_length=300)
    pillars: list[dict[str, Any]] | None = None
    report_md: str | None = Field(default=None, max_length=2_000_000)
    qa: dict[str, Any] | None = None
    manifest: dict[str, Any]
    fingerprint: str | None = Field(default=None, max_length=64)


def _num(v: Any) -> float | None:
    return float(v) if v is not None else None


def _view(row: Any, full: bool) -> dict[str, Any]:
    out = {k: getattr(row, k) for k in _SUMMARY}
    out["id"], out["entity_id"] = str(row.id), str(row.entity_id)
    out["score"], out["confidence_pct"] = _num(row.score), _num(row.confidence_pct)
    out["created_at"] = row.created_at.isoformat() if isinstance(row.created_at, datetime) else None
    if full:
        out.update(report_md=row.report_md, qa=row.qa, manifest=row.manifest)
    return out


async def _gate(ctx: RequestContext, entity_id: uuid.UUID) -> None:
    """The caller must see this company: clients view not NONE, and in scope if SCOPED.
    A machine caller (no user) is refused — a grade is always someone's."""
    from app.authz import Access
    from app.authz import scope as scope_mod
    from app.authz.engine import view_access
    from app.models import Entity

    if ctx.user is None:
        raise ForbiddenError("IRG versions are recorded and read by a signed-in person.")
    access = view_access(ctx.user, "clients")
    if access is Access.NONE:
        raise ForbiddenError("Your role cannot see companies, so it cannot see their risk grades.")
    ent = (await ctx.session.execute(select(Entity).where(
        Entity.id == entity_id, Entity.tenant_id == ctx.tenant_id,
        Entity.deleted_at.is_(None)))).scalar_one_or_none()
    if ent is None:
        raise NotFoundError("No such company.")
    if access is Access.SCOPED and not await scope_mod.entity_in_scope(
            ctx, await scope_mod.build_scope(ctx, ctx.user), entity_id):
        raise ForbiddenError("This company is not in your scope.")


@router.post("/v1/irg-versions", status_code=201, summary="Record a finished IRG run")
async def record_irg(body: IrgVersionIn, ctx: RequestContext = Depends(get_context)) -> dict[str, Any]:
    from app.models import Entity, IrgVersion

    await _gate(ctx, body.entity_id)
    # The company row is locked while the next number is taken, so two grades finishing
    # together get 3 and 4, never 3 twice.
    await ctx.session.execute(select(Entity.id).where(Entity.id == body.entity_id).with_for_update())
    last = (await ctx.session.execute(select(func.max(IrgVersion.version_no)).where(
        IrgVersion.tenant_id == ctx.tenant_id, IrgVersion.entity_id == body.entity_id))).scalar()
    row = IrgVersion(tenant_id=ctx.tenant_id, version_no=int(last or 0) + 1,
                     created_by=ctx.actor, updated_by=ctx.actor, **body.model_dump())
    ctx.session.add(row)
    await ctx.session.flush()
    await ctx.session.refresh(row)
    return _view(row, full=False)


@router.get("/v1/irg-versions", summary="A company's IRG history, newest first (summaries)")
async def list_irg(entity_id: uuid.UUID, limit: int = Query(default=20, ge=1, le=100),
                   ctx: RequestContext = Depends(get_context)) -> dict[str, Any]:
    from app.models import IrgVersion

    await _gate(ctx, entity_id)
    rows = (await ctx.session.execute(select(IrgVersion).where(
        IrgVersion.tenant_id == ctx.tenant_id, IrgVersion.entity_id == entity_id,
        IrgVersion.deleted_at.is_(None)).order_by(IrgVersion.version_no.desc()).limit(limit))).scalars().all()
    return {"items": [_view(r, full=False) for r in rows]}


@router.get("/v1/irg-versions/latest", summary="The company's last IRG, with its report and manifest")
async def latest_irg(entity_id: uuid.UUID, ctx: RequestContext = Depends(get_context)) -> dict[str, Any]:
    from app.models import IrgVersion

    await _gate(ctx, entity_id)
    row = (await ctx.session.execute(select(IrgVersion).where(
        IrgVersion.tenant_id == ctx.tenant_id, IrgVersion.entity_id == entity_id,
        IrgVersion.deleted_at.is_(None)).order_by(IrgVersion.version_no.desc()).limit(1))).scalar_one_or_none()
    if row is None:
        raise NotFoundError("No IRG has been recorded for this company yet.")
    return _view(row, full=True)


@router.get("/v1/irg-versions/{version_id}", summary="One IRG version, with its report and manifest")
async def get_irg(version_id: uuid.UUID, ctx: RequestContext = Depends(get_context)) -> dict[str, Any]:
    from app.models import IrgVersion

    row = (await ctx.session.execute(select(IrgVersion).where(
        IrgVersion.id == version_id, IrgVersion.tenant_id == ctx.tenant_id,
        IrgVersion.deleted_at.is_(None)))).scalar_one_or_none()
    if row is None:
        raise NotFoundError("No such IRG version.")
    await _gate(ctx, row.entity_id)
    return _view(row, full=True)
