"""Bespoke endpoints that go beyond generic CRUD.

* Financials version-aware create + version history
* Syndication → nested lenders convenience routes
* Reference vocabularies (dropdown source of truth)
* Audit-log reader
* Entity dossier — the entity-centric 360° view stitching a company's whole footprint
"""

from __future__ import annotations

import re
import uuid
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, File, Form, Header, Query, Response, UploadFile
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from app import authz
from app import storage as storage_mod
from app.core.clock import tenant_date
from app.core.config import get_settings
from app.core.errors import ForbiddenError, NotFoundError, ValidationAppError
from app.core.router import api_router
from app.core.security import RequestContext, get_context
from app.db.base import AuditLog
from app.models import (
    Counterparty,
    Deal,
    Document,
    DocumentChecklistItem,
    Entity,
    ExternalIntelligence,
    Financial,
    Interaction,
    Person,
)
from app.models.system import RefValue, TenantSettings
from app.models.trackers import (
    AssetMonetisation,
    LendingTracker,
    SyndicationLender,
    SyndicationTracker,
)
from app.repositories.crud import CRUDRepository
from app.repositories.documents import (
    data_register,
    documents_for_subject,
    register_document,
    store_and_register,
)
from app.repositories.financials import create_version
from app.repositories.interactions import create_interaction, timeline
from app.repositories.subjects import load_subject
from app.schemas import resources as s

router = api_router()


# --------------------------------------------------------------------------- #
# RBAC helpers — every custom endpoint funnels through these two, which in turn
# funnel through the CENTRAL scope evaluator (app.authz.scope). One definition
# of "in my scope" across list, GET, documents, timelines, dossier and audit.
# --------------------------------------------------------------------------- #
async def _ensure_subject_scope(ctx: RequestContext, operation: str,
                                subject_type: str | None,
                                subject_id: uuid.UUID | None) -> None:
    """Gate a WRITE that references a polymorphic subject (document upload,
    interaction log): the operation must be granted, and a SCOPED grant must cover
    the referenced line/company through the central evaluator."""
    if ctx.user is None:
        # Machine caller: authorize against its SERVICE PRINCIPAL's allowlist (a named
        # service key), or legacy compat for a generic key. enforce_operation raises 403
        # when the service is not permitted this operation — no more blanket ingestion pass.
        authz.enforce_operation(None, operation)
        return
    granted = authz.enforce_operation(ctx.user, operation)
    if granted is not authz.Access.SCOPED:
        return
    if subject_type is None or subject_id is None:
        return  # subject validated (and 404ed) by the caller
    from app.authz import scope as scope_mod

    user_scope = await scope_mod.build_scope(ctx, ctx.user)
    subj = await load_subject(ctx.session, ctx.tenant_id, subject_type, subject_id)
    if subj is None:
        return  # the caller raises the proper 404
    if subject_type == "Entity":
        if await scope_mod.entity_in_scope(ctx, user_scope, subj.id):
            return
    elif subject_type == "Counterparty":
        return  # FI records carry no company linkage; the operation grant governs
    else:
        if await scope_mod.row_in_scope(ctx, user_scope, subject_type, subj):
            return
        entity_id = getattr(subj, "entity_id", None)
        if entity_id is not None and await scope_mod.entity_in_scope(
            ctx, user_scope, entity_id
        ):
            return
    raise ForbiddenError(
        f"Scoped access: this {subject_type}'s company is not in your scope.")


async def _ensure_company_read(ctx: RequestContext, entity_id: uuid.UUID | None) -> None:
    """Gate a company-wide READ (dossier, documents, timeline, data register) on the
    clients view: NONE → 403; SCOPED → the company must be connected to the user."""
    from app.authz.engine import enforce_service_read
    # Composite company reads (dossier, financial history, timelines, documents + content,
    # lender matrix) expose FAR more than entity-matching: they are gated on a DISTINCT
    # capability that NO service holds on its own key. A service that only needs to match
    # entities (svc_pulse) therefore cannot pull a company's full footprint — it must
    # forward a user context (delegated). Only a delegated (human) read, or a generic dev
    # key, passes here.
    enforce_service_read("company:composite", ctx.user)
    if ctx.user is None or entity_id is None:
        return
    from app.authz import scope as scope_mod
    from app.authz.engine import view_access
    from app.authz.matrix import Access

    granted = view_access(ctx.user, "clients")
    if granted is Access.NONE:
        raise ForbiddenError(
            f"Role(s) {sorted(ctx.user.roles)} have no access to company records.")
    if granted is not Access.SCOPED:
        return
    user_scope = await scope_mod.build_scope(ctx, ctx.user)
    if not await scope_mod.entity_in_scope(ctx, user_scope, entity_id):
        raise ForbiddenError("Scoped access: this company is not in your scope.")

_financial_repo = CRUDRepository(Financial)
_synlender_repo = CRUDRepository(
    SyndicationLender, filterable=["status", "syndication_id", "counterparty_id"]
)
_intel_repo = CRUDRepository(ExternalIntelligence)
_document_repo = CRUDRepository(Document)
_interaction_repo = CRUDRepository(Interaction)

# Built-in defaults for per-tenant settings (ATLAS alert thresholds, in days). A tenant's
# stored settings are merged over these on read, so a fresh tenant already has sane values.
DEFAULT_SETTINGS: dict[str, Any] = {
    "thresholds": {
        "staleLead": 21, "lendAmber": 7, "lendRed": 14, "showcase": 10,
        "lenderSilent": 14, "ballUs": 7, "undisb": 30, "pendAge": 10,
    },
}


def _merge_settings(stored: dict | None) -> dict:
    """Two-level merge of stored settings over DEFAULT_SETTINGS."""
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULT_SETTINGS.items()}
    for k, v in (stored or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = {**out[k], **v}
        else:
            out[k] = v
    return out


# --------------------------------------------------------------------------- #
# Financials: versioned create + history
# --------------------------------------------------------------------------- #
@router.post("/v1/financials", response_model=s.FinancialRead, status_code=201,
             tags=["Financials"], summary="Create a new financial version")
async def create_financial_version(
    payload: s.FinancialCreate,
    response: Response,
    ctx: RequestContext = Depends(get_context),
) -> Any:
    # Financials are FI data: writing one requires the FI write operation (edit_fi_record),
    # not the far-looser add_company_note — otherwise a Deal Analyst / AM RM who may only
    # *note* a company could publish financial statements. A SCOPED writer must also be
    # connected to the company.
    await _ensure_subject_scope(ctx, "edit_fi_record", "Entity", payload.entity_id)
    obj = await create_version(ctx.session, ctx.tenant_id, ctx.actor,
                               payload.model_dump(exclude_unset=False))
    response.headers["ETag"] = f'"{obj.version}"'
    return s.FinancialRead.model_validate(obj)


@router.get("/v1/financials/history", response_model=list[s.FinancialRead],
            tags=["Financials"], summary="Full version history for a statement")
async def financial_history(
    entity_id: uuid.UUID,
    statement_type: str,
    ctx: RequestContext = Depends(get_context),
    period_end: str | None = Query(default=None),
) -> Any:
    await _ensure_company_read(ctx, entity_id)
    conds = [
        Financial.tenant_id == ctx.tenant_id,
        Financial.entity_id == entity_id,
        Financial.statement_type == statement_type,
        Financial.deleted_at.is_(None),
    ]
    if period_end:
        conds.append(Financial.period_end == period_end)
    rows = (
        await ctx.session.execute(
            select(Financial).where(*conds).order_by(
                Financial.period_end.desc(), Financial.version_no.desc()
            )
        )
    ).scalars().all()
    return [s.FinancialRead.model_validate(r) for r in rows]


# --------------------------------------------------------------------------- #
# Syndication → nested lenders
# --------------------------------------------------------------------------- #
@router.get("/v1/syndication/{syndication_id}/lenders",
            response_model=list[s.SyndicationLenderRead], tags=["Syndication Lenders"],
            summary="List lenders on a syndication")
async def list_syndication_lenders(
    syndication_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
) -> Any:
    syn = await load_subject(ctx.session, ctx.tenant_id, "Syndication", syndication_id)
    if syn is not None:
        await _ensure_company_read(ctx, syn.entity_id)
    rows = (
        await ctx.session.execute(
            select(SyndicationLender)
            .where(
                SyndicationLender.tenant_id == ctx.tenant_id,
                SyndicationLender.syndication_id == syndication_id,
                SyndicationLender.deleted_at.is_(None),
            )
            .order_by(SyndicationLender.created_at.asc())
        )
    ).scalars().all()
    return [s.SyndicationLenderRead.model_validate(r) for r in rows]


@router.post("/v1/syndication/{syndication_id}/lenders",
             response_model=s.SyndicationLenderRead, status_code=201,
             tags=["Syndication Lenders"], summary="Add a lender to a syndication")
async def add_syndication_lender(
    syndication_id: uuid.UUID,
    payload: s.SyndicationLenderCreate,
    ctx: RequestContext = Depends(get_context),
) -> Any:
    # A SCOPED Syn RM may only touch mandates on THEIR lines/companies.
    await _ensure_subject_scope(ctx, "add_lender_to_mandate", "Syndication",
                                syndication_id)
    data = payload.model_dump(exclude_unset=False)
    data["syndication_id"] = syndication_id
    # The typed name is matched to the FI master (name or short name, any case)
    # so the row carries the counterparty link the UI never set (B14). A name
    # the master does not know stays free text, exactly as before.
    if not data.get("counterparty_id") and data.get("lender_name"):
        wanted = str(data["lender_name"]).strip().lower()
        hit = (await ctx.session.execute(
            select(Counterparty.id).where(
                Counterparty.tenant_id == ctx.tenant_id, Counterparty.deleted_at.is_(None),
                or_(func.lower(Counterparty.name) == wanted,
                    func.lower(func.coalesce(Counterparty.short_name, "")) == wanted))
            .limit(1))).scalar()
        if hit is not None:
            data["counterparty_id"] = hit
    obj = await _synlender_repo.create(ctx.session, ctx.tenant_id, ctx.actor, data)
    return s.SyndicationLenderRead.model_validate(obj)


# The lender pipeline's ordered, FORWARD-ONLY transitions (Platform Deals matrix):
# Identified → IM Under Preparation → IM Circulated → Queries Received →
# IP Received → Sanctioned → Disbursed. Review decision: a dot never moves
# backwards — the manual tracker never regresses a bank (a fresh round of queries
# stays at Queries Received). On Hold / Declined / Dropped are settable from ANY
# live state (a chase pauses or dies mid-flight); the one exception is Sanctioned,
# where "Declined" makes no sense (they already approved) — from there the moves
# are Disbursed (money landed) or Dropped (sanction lapsed / client chose another
# bank). On Hold resumes anywhere forward. Enforced where every write lands so
# neither the matrix popover nor the chase list nor Postman can bend it.
# "Docs Pending" is legacy (imports); it too can only move forward.
_LENDER_ANYTIME = {"On Hold", "Declined", "Dropped"}
_LENDER_TRANSITIONS: dict[str, set[str]] = {
    "": {"Identified"},
    "Identified": {"IM Under Preparation", "IM Circulated"} | _LENDER_ANYTIME,
    "IM Under Preparation": {"IM Circulated"} | _LENDER_ANYTIME,
    "IM Circulated": {"Queries Received", "IP Received"} | _LENDER_ANYTIME,
    "Docs Pending": {"Queries Received", "IP Received"} | _LENDER_ANYTIME,
    "Queries Received": {"IP Received"} | _LENDER_ANYTIME,
    "IP Received": {"Sanctioned"} | _LENDER_ANYTIME,
    "Sanctioned": {"Disbursed", "Dropped"},
    "Disbursed": set(),
    "Declined": set(),
    "Dropped": set(),
    "On Hold": {"Identified", "IM Under Preparation", "IM Circulated",
                "Queries Received", "IP Received", "Declined", "Dropped"},
}
# Every canonical lender state — the outer bound of the ADMIN CORRECTION LANE
# (an Admin may move a lender anywhere in this set, but never to an unknown word).
_LENDER_STATES: set[str] = set(_LENDER_TRANSITIONS) - {""} | {
    t for targets in _LENDER_TRANSITIONS.values() for t in targets}

# The Excel books wrote the same fact many ways ("IM in Prep", "IM under
# preparation", "On hold"). Rows carrying those spellings must MOVE, not sit
# locked — both the current status and an incoming one canonicalise here, so a
# stuck import comes alive without waiting for the stored value to be
# normalised (scripts/maintenance/normalize_lender_status does that part).
_LENDER_ALIASES: dict[str, str] = {
    "im in prep": "IM Under Preparation", "im under prep": "IM Under Preparation",
    "im under preparation": "IM Under Preparation",
    "im in preparation": "IM Under Preparation", "im prep": "IM Under Preparation",
    "im preparation": "IM Under Preparation",
    "im sent": "IM Circulated", "im submitted": "IM Circulated",
    "im circulated": "IM Circulated",
    "on hold": "On Hold", "onhold": "On Hold", "hold": "On Hold",
    "dropped": "Dropped", "drop": "Dropped", "disbursed": "Disbursed",
    "approved": "Sanctioned", "sanctioned": "Sanctioned",
    # The MIS's wording for a bank's sanction — the mandate-level import already
    # translates this exact phrase to Sanctioned (from_xlsx._WORDING_ALIASES).
    "final sanction received": "Sanctioned",
}


def _canon_lender_status(value: str | None) -> str:
    text = (value or "").strip()
    return _LENDER_ALIASES.get(text.lower(), text)


async def _notify_syn_outcome(ctx: RequestContext, syn: Any, lender: Any,
                              outcome: str) -> None:
    """A bank's outcome (Sanctioned/Disbursed/Declined/Dropped) is news the desk should
    not discover by staring at the matrix: notify the mandate's RM and analyst (resolved to their register
    e-mails; names without one are skipped silently)."""
    from app.api.notify import notify_maker

    names = {n for n in ((syn.rm or "").strip(), (syn.analyst or "").strip()) if n}
    if not names:
        return
    # Trackers store people by name — sometimes the short handle, sometimes the
    # full name — so match either column.
    rows = (await ctx.session.execute(select(Person).where(
        Person.tenant_id == ctx.tenant_id, Person.deleted_at.is_(None),
        or_(Person.name.in_(names), Person.full_name.in_(names))))).scalars().all()
    amt = f" · ₹{float(lender.amount_cr):g} Cr" if lender.amount_cr is not None else ""
    # One vocabulary with the Lending book: the notification says Sanctioned /
    # Disbursed / Declined / Dropped, exactly as the matrix does.
    for p in rows:
        await notify_maker(
            ctx, recipient=(p.email or "").strip() or None,
            event=f"lender.{outcome.lower().replace(' ', '-')}",
            title=f"{lender.lender_name} {outcome}{amt} — {syn.tracker_no or 'mandate'}",
            body=(lender.note or None),
            severity="info" if outcome in ("Sanctioned", "Disbursed") else "warning",
            subject_type="Syndication", subject_id=str(syn.id),
            dedupe_key=f"ntf:synlender:{lender.id}:{outcome}")


@router.patch("/v1/syndication/{syndication_id}/lenders/{lender_id}",
              response_model=s.SyndicationLenderRead, tags=["Syndication Lenders"],
              summary="Update a lender row (chase status, dates, note)")
async def update_syndication_lender(
    syndication_id: uuid.UUID,
    lender_id: uuid.UUID,
    payload: s.SyndicationLenderUpdate,
    ctx: RequestContext = Depends(get_context),
) -> Any:
    """The human lane for the chase board: advance a lender's engagement status
    (Identified → IM Circulated → … → Sanctioned/Declined), correct dates, note.
    Parent-scoped exactly like adding a lender — the FLAT /v1/syndication-lenders
    update stays disabled (it could not enforce the parent tracker's line scope).
    The repository appends status changes to status_history server-side."""
    await _ensure_subject_scope(ctx, "add_lender_to_mandate", "Syndication",
                                syndication_id)
    row = await _synlender_repo.get(ctx.session, ctx.tenant_id, lender_id)
    if str(row.syndication_id) != str(syndication_id):
        raise NotFoundError(
            f"lender '{lender_id}' is not on syndication '{syndication_id}'.")
    data = payload.model_dump(exclude_unset=True)
    new_status = _canon_lender_status(data.get("status")) if "status" in data else None
    current = _canon_lender_status(row.status)
    if new_status is not None and new_status != current:
        data["status"] = new_status  # store the canonical spelling, always
        allowed = _LENDER_TRANSITIONS.get(current, set())
        # ADMIN CORRECTION LANE: a mis-click is not a business event. An Admin may
        # move a lender to ANY canonical state — backward, out of a terminal state,
        # anywhere — because a wrong status the desk cannot unwind poisons every
        # count downstream. The move still lands in status_history with the actor
        # (the server appends {from,to,at,by}), and the outcome-substance rules
        # below still hold, so even a correction into Declined says why.
        is_admin = ctx.user is not None and "Admin" in (ctx.user.roles or [])
        if new_status not in allowed:
            if not is_admin:
                raise ValidationAppError(
                    f"A lender at {row.status or 'no status'!r} cannot move to "
                    f"{new_status!r} — next steps are: "
                    f"{', '.join(sorted(allowed)) or 'none (terminal)'}. "
                    f"An Admin can correct a mistaken status to any state.")
            if new_status not in _LENDER_STATES:
                raise ValidationAppError(
                    f"{new_status!r} is not a lender status PRISM knows — even a "
                    f"correction stays inside the vocabulary: "
                    f"{', '.join(sorted(_LENDER_STATES))}.")
        # The outcomes carry their substance: a decline or a drop says WHY, a
        # sanction says HOW MUCH.
        if new_status in ("Declined", "Dropped") \
                and not (data.get("note") or row.note or "").strip():
            raise ValidationAppError(
                "A decline must say why — the note reaches the RM and the record."
                 if new_status == "Declined" else
                 "Dropping a bank must say why — the note reaches the RM and the record.")
        if new_status == "Sanctioned" and data.get("amount_cr") is None \
                and row.amount_cr is None:
            raise ValidationAppError(
                "A sanction records the bank's allocation — supply amount_cr (₹ Cr).")
    elif new_status is not None:
        data["status"] = new_status  # same state, canonical spelling
    obj = await _synlender_repo.update(
        ctx.session, ctx.tenant_id, lender_id, ctx.actor, data)
    if new_status in ("Sanctioned", "Declined", "Dropped", "Disbursed"):
        syn = await load_subject(ctx.session, ctx.tenant_id, "Syndication",
                                 syndication_id)
        if syn is not None:
            await _notify_syn_outcome(ctx, syn, obj, new_status)
    return s.SyndicationLenderRead.model_validate(obj)


@router.delete("/v1/syndication/{syndication_id}/lenders/{lender_id}",
               status_code=204, tags=["Syndication Lenders"],
               summary="Remove a lender row (Admin — mistaken add)")
async def remove_syndication_lender(
    syndication_id: uuid.UUID,
    lender_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
) -> Response:
    """A bank that was actually worked stays in the history — Dropped (with the
    reason) is how a real engagement ends. This endpoint is for the OTHER case:
    a fat-fingered add that never was an engagement. Admin-only (the delete_row
    gate, online-revalidated), parent-scoped, soft-delete — the audit log keeps
    the fact that the row existed and who removed it."""
    from app.authz import enforce_operation
    from app.authz.revalidate import revalidate_sensitive

    enforce_operation(ctx.user, "delete_row")
    await revalidate_sensitive(ctx, "delete_row")
    await _ensure_subject_scope(ctx, "add_lender_to_mandate", "Syndication",
                                syndication_id)
    row = await _synlender_repo.get(ctx.session, ctx.tenant_id, lender_id)
    if str(row.syndication_id) != str(syndication_id):
        raise NotFoundError(
            f"lender '{lender_id}' is not on syndication '{syndication_id}'.")
    await _synlender_repo.soft_delete(ctx.session, ctx.tenant_id, lender_id, ctx.actor)
    return Response(status_code=204)


# --------------------------------------------------------------------------- #
# Interactions — the user-interaction timeline
# --------------------------------------------------------------------------- #
@router.post("/v1/interactions", response_model=s.InteractionRead, status_code=201,
             tags=["Interactions"], summary="Log an interaction (timeline entry)")
async def log_interaction(
    payload: s.InteractionCreate,
    response: Response,
    ctx: RequestContext = Depends(get_context),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> Any:
    await _ensure_subject_scope(ctx, "log_interaction",
                                payload.subject_type, payload.subject_id)
    # Idempotent like the generic creates: a retried capture (VocX flaky uplink, SDK
    # retry) with the same key replays the original interaction instead of duplicating.
    if idempotency_key:
        from app.models.system import IdempotencyKey

        existing = (
            await ctx.session.execute(
                select(IdempotencyKey).where(
                    IdempotencyKey.tenant_id == ctx.tenant_id,
                    IdempotencyKey.key == idempotency_key,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            response.status_code = existing.status_code
            response.headers["Idempotency-Replay"] = "true"
            return existing.response_body

    obj = await create_interaction(
        ctx.session, ctx.tenant_id, ctx.actor, payload.model_dump(exclude_unset=False)
    )
    result = s.InteractionRead.model_validate(obj)
    if idempotency_key:
        from datetime import timedelta

        from app.core.config import get_settings
        from app.models.system import IdempotencyKey

        await ctx.session.flush()
        ctx.session.add(IdempotencyKey(
            tenant_id=ctx.tenant_id, key=idempotency_key, request_hash="interaction",
            method="POST", path="/v1/interactions", status_code=201,
            response_body=result.model_dump(mode="json"),
            expires_at=datetime.now(UTC) + timedelta(
                hours=get_settings().idempotency_ttl_hours),
        ))
    response.headers["ETag"] = f'"{obj.version}"'
    return result


@router.delete("/v1/interactions/{interaction_id}", status_code=204,
               tags=["Interactions"],
               summary="Remove a mislogged interaction (Admin)")
async def remove_interaction(
    interaction_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
) -> Response:
    """The timeline is append-only in daily use — a conversation that happened
    stays on the record. This endpoint is for the OTHER case: an entry logged
    against the WRONG company (or a plain duplicate) that never belonged on this
    timeline. Admin-only (the delete_row gate, online-revalidated), soft-delete
    — the audit log keeps what was removed and by whom. If the entry had rolled
    onto its lead's summary fields, those are recomputed from the interactions
    that remain, so the lead stops quoting a deleted row."""
    from app.authz import enforce_operation
    from app.authz.revalidate import revalidate_sensitive

    enforce_operation(ctx.user, "delete_row")
    await revalidate_sensitive(ctx, "delete_row")
    obj = await _interaction_repo.get(ctx.session, ctx.tenant_id, interaction_id)
    await _ensure_company_read(ctx, obj.entity_id)
    subject_type, subject_id = obj.subject_type, obj.subject_id
    gone_next = (obj.next_action or "").strip()
    await _interaction_repo.soft_delete(ctx.session, ctx.tenant_id,
                                        interaction_id, ctx.actor)

    if subject_type == "Lead":
        from sqlalchemy import update as sa_update

        from app.models.deals import Lead

        remaining = (await ctx.session.execute(
            select(Interaction)
            .where(Interaction.tenant_id == ctx.tenant_id,
                   Interaction.subject_type == "Lead",
                   Interaction.subject_id == subject_id,
                   Interaction.deleted_at.is_(None))
            .order_by(Interaction.occurred_at.desc())
        )).scalars().all()
        vals: dict[str, Any] = {"last_interaction_date":
                                tenant_date(remaining[0].occurred_at) if remaining else None}
        # Next action is only rolled back when the DELETED row is what stamped it —
        # a hand-typed next action on the lead is not this endpoint's to touch.
        lead = await load_subject(ctx.session, ctx.tenant_id, "Lead", subject_id)
        if lead is not None and gone_next and (lead.next_action or "").strip() == gone_next:
            prev = next((r for r in remaining if (r.next_action or "").strip()), None)
            vals["next_action"] = prev.next_action if prev else None
            vals["next_action_date"] = prev.next_action_date if prev else None
        await ctx.session.execute(
            sa_update(Lead).where(Lead.id == subject_id, Lead.tenant_id == ctx.tenant_id)
            .values(**vals))
    return Response(status_code=204)


def _timeline_routes(path_prefix: str, subject_type: str) -> None:
    """Register GET/POST /v1/<path_prefix>/{id}/interactions for a subject type."""
    label = subject_type.lower()

    @router.get(f"/v1/{path_prefix}/{{subject_id}}/interactions",
                response_model=list[s.InteractionRead], tags=["Interactions"],
                summary=f"Interaction timeline for a {label}", name=f"timeline_{subject_type}")
    async def _get(subject_id: uuid.UUID, ctx: RequestContext = Depends(get_context),
                   limit: int = Query(default=100, ge=1, le=1000)) -> Any:
        subj = await load_subject(ctx.session, ctx.tenant_id, subject_type, subject_id)
        entity_id = subj.id if subject_type == "Entity" else getattr(subj, "entity_id", None)
        await _ensure_company_read(ctx, entity_id)
        rows = await timeline(ctx.session, ctx.tenant_id, subject_type, subject_id, limit=limit)
        return [s.InteractionRead.model_validate(r) for r in rows]

    @router.post(f"/v1/{path_prefix}/{{subject_id}}/interactions",
                 response_model=s.InteractionRead, status_code=201, tags=["Interactions"],
                 summary=f"Log an interaction against a {label}", name=f"log_{subject_type}")
    async def _post(subject_id: uuid.UUID, payload: s.InteractionCreate,
                    ctx: RequestContext = Depends(get_context)) -> Any:
        await _ensure_subject_scope(ctx, "log_interaction", subject_type, subject_id)
        data = payload.model_dump(exclude_unset=False)
        data["subject_type"] = subject_type  # path wins over body
        data["subject_id"] = subject_id
        obj = await create_interaction(ctx.session, ctx.tenant_id, ctx.actor, data)
        return s.InteractionRead.model_validate(obj)


# Nested timeline routes for every subject type (matches ATLAS refType).
_timeline_routes("leads", "Lead")
_timeline_routes("deals", "Deal")
_timeline_routes("entities", "Entity")
_timeline_routes("counterparties", "Counterparty")
_timeline_routes("lending", "Lending")
_timeline_routes("syndication", "Syndication")
_timeline_routes("asset-monetisation", "AssetMonetisation")


# --------------------------------------------------------------------------- #
# Reference vocabularies
# --------------------------------------------------------------------------- #
# The role-driven NAME lists (ATLAS Forms & Validations v2.1, "Reference lists"):
#
#   "BDRMs (dynamic) — Populated from Employees where Role = BDRM & Active = True.
#    NO hardcoded names. Fetched from Employees table at runtime."
#
# category served -> the substring that must appear in ``people.role``. Roles stack
# ("Admin, Management", "BD Head, BDRM"), so it is a match, not an equality. The legacy
# "RM"/"Analyst" keys are kept because the ATLAS forms still ask for them by those names.
_ROLE_LISTS: dict[str, tuple[str, ...]] = {
    "BDRM": ("BDRM", "BD Head"),
    "Deal Analyst": ("Deal Analyst",),
    "Syn RM": ("Syn RM", "Syn Head"),
    "AM RM": ("AM RM", "AM Head"),
    "RM": ("BDRM", "BD Head", "Syn RM", "AM RM"),
    "Analyst": ("Deal Analyst", "Credit Head"),
}


async def _role_name_lists(ctx: RequestContext) -> dict[str, list[dict]]:
    """The person-name dropdowns, read LIVE from the people directory.

    Seeding names as reference data is what made a UI offer people who were not on the
    register; the directory is the only roster that can answer this correctly, so it is
    the one asked. Value = the SHORT HANDLE the rest of the platform stores in
    ``rm``/``analyst``; label = the full name, so the picker reads unambiguously.
    """
    people = (
        await ctx.session.execute(
            select(Person)
            .where(Person.tenant_id == ctx.tenant_id,
                   Person.inactive.is_(False),
                   Person.deleted_at.is_(None))
            .order_by(Person.name)
        )
    ).scalars().all()
    # A SHARED handle is not an identifier. Two colleagues can both be "Priya" on the
    # roster (only the full name is unique per tenant), and a picker that offered the
    # handle for both would put a string in `rm` that names neither of them in
    # particular — the register refuses it at conversion, correctly but late. Those
    # people are offered under their full name instead; everyone else keeps the short
    # handle the rest of the platform stores.
    shared = {h for h, n in Counter((p.name or "").strip().lower()
                                    for p in people).items() if h and n > 1}

    def _value(p: Person) -> str:
        return (p.full_name or p.name) if (p.name or "").strip().lower() in shared else p.name

    out: dict[str, list[dict]] = {}
    for category, wanted in _ROLE_LISTS.items():
        named = [{"value": _value(p), "label": p.full_name or p.name}
                 for p in people
                 if any(w.lower() in (p.role or "").lower() for w in wanted)]
        if named:
            out[category] = named
    return out


@router.get("/v1/ref", tags=["Reference"], summary="All reference vocabularies")
async def list_ref(ctx: RequestContext = Depends(get_context)) -> dict[str, list[dict]]:
    rows = (
        await ctx.session.execute(
            select(RefValue).where(RefValue.is_active.is_(True)).order_by(
                RefValue.category, RefValue.sort_order, RefValue.value
            )
        )
    ).scalars().all()
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(r.category, []).append({"value": r.value, "label": r.label or r.value})
    # Live, role-driven name lists last: they OVERRIDE any stale seeded list of names.
    out.update(await _role_name_lists(ctx))
    return out


@router.get("/v1/people/resolve", tags=["People"],
            summary="Who does this name denote? (handle / full name / e-mail / local part)")
async def resolve_person_name(
    name: str = Query(min_length=1, max_length=200),
    ctx: RequestContext = Depends(get_context),
) -> dict:
    """The roster's own answer to "who is this?", so other services stop guessing.

    The rule (app.core.people) accepts every string that honestly denotes a person and
    refuses one that denotes two. It was reachable only by converting a lead — which
    meant a lead naming an RM who is not on record sailed through a request, parked for
    approval, and failed AFTER an approver had approved it. Anything that is about to
    write a person's name can now ask first.

    Always 200: "nobody" and "more than one" are answers, not errors, and the caller
    decides what to do about them.
    """
    from app.core.people import find_people

    found = await find_people(ctx.session, ctx.tenant_id, name)
    rows = [{"id": str(p.id), "name": p.name, "full_name": p.full_name,
             "email": p.email, "role": p.role, "inactive": bool(p.inactive)}
            for p in found]
    return {"query": name,
            "resolved": rows[0] if len(rows) == 1 else None,
            "candidates": rows}


@router.get("/v1/ref/{category}", tags=["Reference"], summary="One reference vocabulary")
async def list_ref_category(
    category: str, ctx: RequestContext = Depends(get_context)
) -> list[dict]:
    if category in _ROLE_LISTS:
        return (await _role_name_lists(ctx)).get(category, [])
    rows = (
        await ctx.session.execute(
            select(RefValue)
            .where(RefValue.category == category, RefValue.is_active.is_(True))
            .order_by(RefValue.sort_order, RefValue.value)
        )
    ).scalars().all()
    return [{"value": r.value, "label": r.label or r.value} for r in rows]


# --------------------------------------------------------------------------- #
# Audit log (read-only)
# --------------------------------------------------------------------------- #
@router.get("/v1/audit", tags=["Audit"], summary="Read the audit trail")
async def read_audit(
    ctx: RequestContext = Depends(get_context),
    resource_type: str | None = Query(default=None),
    resource_id: str | None = Query(default=None),
    actor: str | None = Query(default=None),
    action: str | None = Query(default=None),
    since: datetime | None = Query(default=None),
    until: datetime | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    with_total: bool = Query(default=False, description="Answer {items, total} instead of a bare list"),
    resource_ids: str | None = Query(default=None,
                                     description="Comma list: the trail of several records at once"),
) -> Any:
    # RBAC guardrail: the audit view is Admin-only (immutable even in the live matrix).
    if ctx.user is not None:
        from app.authz.engine import view_access
        from app.authz.matrix import Access

        if view_access(ctx.user, "audit") is Access.NONE:
            raise ForbiddenError("The audit trail is Admin-only.")
    elif get_settings().enforce_rbac:
        raise ForbiddenError("The audit trail requires a user context (X-User-Email).")
    conds = [AuditLog.tenant_id == ctx.tenant_id]
    if resource_type:
        conds.append(AuditLog.resource_type == resource_type)
    if resource_id:
        conds.append(AuditLog.resource_id == resource_id)
    if resource_ids:
        ids = [x.strip() for x in resource_ids.split(",") if x.strip()][:50]
        conds.append(AuditLog.resource_id.in_(ids))
    if actor:
        conds.append(AuditLog.actor == actor)
    if action:
        conds.append(AuditLog.action == action)
    if since:
        conds.append(AuditLog.at >= since)
    if until:
        conds.append(AuditLog.at < until)
    total = None
    if with_total:
        total = (await ctx.session.execute(
            select(func.count()).select_from(AuditLog).where(*conds))).scalar_one()
    rows = (
        await ctx.session.execute(
            select(AuditLog).where(*conds).order_by(AuditLog.at.desc())
            .offset(offset).limit(limit)
        )
    ).scalars().all()
    # The forensic view keeps its raw fields, but each row also carries the SAME
    # resolved company and plain-English sentence the Activity log renders — so an
    # auditor reading "delete · interactions · <uuid>" is also told whose interaction
    # it was and what it held. One shared renderer; the two screens can never disagree.
    from app.api.activity import (
        _companies_for,
        _interaction_bits,
        _lender_bits,
        _row_detail,
        _sentence,
        _vox_bits,
    )
    companies = await _companies_for(ctx.session, ctx.tenant_id, list(rows))
    interaction_bits = await _interaction_bits(ctx.session, ctx.tenant_id, list(rows))
    lender_bits = await _lender_bits(ctx.session, ctx.tenant_id, list(rows))
    vox_bits = await _vox_bits(ctx.session, ctx.tenant_id, list(rows))
    items = [
        {
            "id": r.id, "at": r.at.isoformat(), "actor": r.actor, "action": r.action,
            "resource_type": r.resource_type, "resource_id": r.resource_id,
            "request_id": r.request_id, "changes": r.changes,
            "company": companies.get(r.resource_id or "", ("", ""))[0],
            "summary": _sentence(
                r.action, r.resource_type, r.changes,
                companies.get(r.resource_id or "", ("", ""))[0],
                _row_detail(r, interaction_bits, lender_bits, vox_bits)),
        }
        for r in rows
    ]
    # Paged callers (B37) get the envelope; everyone else keeps the bare list.
    if with_total:
        return {"items": items, "total": int(total or 0), "offset": offset, "limit": limit}
    return items


# --------------------------------------------------------------------------- #
# Session events — the Activity screen's "Signed in to ATLAS" rows
# --------------------------------------------------------------------------- #
@router.post("/v1/session-events", tags=["Audit"], status_code=201,
             summary="Record a session event (the UI calls this once after login)")
async def record_session_event(
    payload: dict,
    ctx: RequestContext = Depends(get_context),
) -> dict:
    """Token issuance happens at the IdP (Dex/Google), outside PRISM — so sign-ins
    would otherwise be invisible to the Activity screen. The UI calls this once after
    a successful login (and optionally on logout). The event is recorded as the
    CALLER's own audited row — you cannot write a session event for someone else."""
    event = str(payload.get("event") or "").strip().lower()
    if event not in {"signin", "signout"}:
        from app.core.errors import ValidationAppError

        raise ValidationAppError("event must be 'signin' or 'signout'.")
    from evam_backend_core.logging import request_id_ctx

    ctx.session.add(AuditLog(
        tenant_id=ctx.tenant_id, actor=ctx.actor, action=event,
        resource_type="session", resource_id=ctx.actor,
        request_id=request_id_ctx.get(), changes={"label": ctx.actor}))
    return {"recorded": True, "event": event, "actor": ctx.actor}


# --------------------------------------------------------------------------- #
# Entity dossier — the entity-centric 360° view
# --------------------------------------------------------------------------- #
@router.get("/v1/entities/{entity_id}/dossier", tags=["Entities"],
            summary="Everything the Register knows about one entity")
async def entity_dossier(
    entity_id: uuid.UUID,
    ctx: RequestContext = Depends(get_context),
) -> dict[str, Any]:
    """Stitches a company's whole footprint onto one response — the payoff of the
    entity-centric (not deal-centric) model: how many deals, across which businesses,
    with what current financials, latest interactions and open intelligence."""
    await _ensure_company_read(ctx, entity_id)
    tid = ctx.tenant_id

    async def _count(model) -> int:  # noqa: ANN001
        return (
            await ctx.session.execute(
                select(func.count()).select_from(model).where(
                    model.tenant_id == tid, model.entity_id == entity_id,
                    model.deleted_at.is_(None),
                )
            )
        ).scalar_one()

    entity = (
        await ctx.session.execute(
            select(Entity).where(Entity.id == entity_id, Entity.tenant_id == tid,
                                 Entity.deleted_at.is_(None))
        )
    ).scalar_one_or_none()
    if entity is None:
        raise NotFoundError(f"entity '{entity_id}' not found.")

    deals = (
        await ctx.session.execute(
            select(Deal).where(Deal.tenant_id == tid, Deal.entity_id == entity_id,
                               Deal.deleted_at.is_(None))
        )
    ).scalars().all()

    latest_interactions = (
        await ctx.session.execute(
            select(Interaction)
            .where(Interaction.tenant_id == tid, Interaction.entity_id == entity_id,
                   Interaction.deleted_at.is_(None))
            .order_by(Interaction.occurred_at.desc().nullslast())
            .limit(5)
        )
    ).scalars().all()

    open_intel = (
        await ctx.session.execute(
            select(ExternalIntelligence)
            .where(ExternalIntelligence.tenant_id == tid,
                   ExternalIntelligence.entity_id == entity_id,
                   ExternalIntelligence.signal.in_(["RED", "AMBER"]),
                   ExternalIntelligence.is_dismissed.is_(False),
                   ExternalIntelligence.deleted_at.is_(None))
            .order_by(ExternalIntelligence.observed_at.desc().nullslast())
            .limit(10)
        )
    ).scalars().all()

    return {
        "entity": s.EntityRead.model_validate(entity).model_dump(mode="json"),
        "counts": {
            "deals": len(deals),
            "lending": await _count(LendingTracker),
            "syndication": await _count(SyndicationTracker),
            "asset_monetisation": await _count(AssetMonetisation),
            "financials": await _count(Financial),
            "interactions": await _count(Interaction),
        },
        "deals": [s.DealRead.model_validate(d).model_dump(mode="json") for d in deals],
        "latest_interactions": [
            s.InteractionRead.model_validate(t).model_dump(mode="json") for t in latest_interactions
        ],
        "open_intelligence": [
            s.ExternalIntelRead.model_validate(i).model_dump(mode="json") for i in open_intel
        ],
    }


# --------------------------------------------------------------------------- #
# External intelligence — shared triage (acknowledge / dismiss)
# --------------------------------------------------------------------------- #
@router.post("/v1/external-intelligence/{intel_id}/acknowledge",
             response_model=s.ExternalIntelRead, tags=["External Intelligence"],
             summary="Acknowledge an intelligence signal")
async def acknowledge_intel(
    intel_id: uuid.UUID, ctx: RequestContext = Depends(get_context),
) -> Any:
    row = await _intel_repo.get(ctx.session, ctx.tenant_id, intel_id)
    # Acknowledging is a WRITE, not a read: require the intel write op (edit_intel) so a
    # read-only clients viewer (Credit Head / Deal Analyst) cannot mutate the signal.
    await _ensure_subject_scope(ctx, "edit_intel", "Entity", row.entity_id)
    obj = await _intel_repo.update(
        ctx.session, ctx.tenant_id, intel_id, ctx.actor,
        {"acknowledged_by": ctx.actor, "acknowledged_at": datetime.now(UTC), "is_dismissed": False},
    )
    return s.ExternalIntelRead.model_validate(obj)


@router.post("/v1/external-intelligence/{intel_id}/dismiss",
             response_model=s.ExternalIntelRead, tags=["External Intelligence"],
             summary="Dismiss an intelligence signal")
async def dismiss_intel(
    intel_id: uuid.UUID, ctx: RequestContext = Depends(get_context),
) -> Any:
    row = await _intel_repo.get(ctx.session, ctx.tenant_id, intel_id)
    # Dismissing hides a signal — a WRITE gated on edit_intel + company scope.
    await _ensure_subject_scope(ctx, "edit_intel", "Entity", row.entity_id)
    obj = await _intel_repo.update(
        ctx.session, ctx.tenant_id, intel_id, ctx.actor,
        {"is_dismissed": True, "acknowledged_by": ctx.actor, "acknowledged_at": datetime.now(UTC)},
    )
    return s.ExternalIntelRead.model_validate(obj)


# --------------------------------------------------------------------------- #
# Per-tenant settings (alert thresholds etc.)
# --------------------------------------------------------------------------- #
@router.get("/v1/settings", response_model=s.SettingsRead, tags=["Settings"],
            summary="Read this tenant's settings (defaults merged in)")
async def get_tenant_settings(ctx: RequestContext = Depends(get_context)) -> Any:
    row = (
        await ctx.session.execute(
            select(TenantSettings).where(TenantSettings.tenant_id == ctx.tenant_id)
        )
    ).scalar_one_or_none()
    return s.SettingsRead(settings=_merge_settings(row.settings if row else None))


@router.put("/v1/settings", response_model=s.SettingsRead, tags=["Settings"],
            summary="Replace this tenant's settings")
async def put_tenant_settings(
    payload: s.SettingsUpdate, ctx: RequestContext = Depends(get_context),
) -> Any:
    # Tenant-wide business config is a leadership control, not a data operation.
    if ctx.user is not None and not (ctx.user.roles & {"Admin", "Management"}):
        raise ForbiddenError("Tenant settings may only be changed by Admin/Management.")
    if ctx.user is None and get_settings().enforce_rbac:
        raise ForbiddenError("Tenant settings require a user context (X-User-Email).")
    row = (
        await ctx.session.execute(
            select(TenantSettings).where(TenantSettings.tenant_id == ctx.tenant_id)
        )
    ).scalar_one_or_none()
    if row is None:
        row = TenantSettings(tenant_id=ctx.tenant_id, settings=payload.settings,
                             created_by=ctx.actor, updated_by=ctx.actor)
        ctx.session.add(row)
    else:
        row.settings = payload.settings
        row.updated_by = ctx.actor
    await ctx.session.flush()
    return s.SettingsRead(settings=_merge_settings(row.settings))


# --------------------------------------------------------------------------- #
# Lender engagement matrix — derived from syndication_lenders (never stored)
# --------------------------------------------------------------------------- #
@router.get("/v1/entities/{entity_id}/lender-matrix", tags=["Entities"],
            summary="Lender engagement grid for one entity (derived)")
async def entity_lender_matrix(
    entity_id: uuid.UUID, ctx: RequestContext = Depends(get_context),
) -> dict[str, Any]:
    """Rolls up every lender's posture across this entity's syndications, grouped by
    lender. Derived live from ``syndication_lenders`` so it never drifts from the source
    (the ATLAS mock even carried matrix-vs-text conflicts — the reason not to store it)."""
    await _ensure_company_read(ctx, entity_id)
    rows = (
        await ctx.session.execute(
            select(SyndicationLender, SyndicationTracker.tracker_no)
            .join(SyndicationTracker, SyndicationLender.syndication_id == SyndicationTracker.id)
            .where(
                SyndicationLender.tenant_id == ctx.tenant_id,
                SyndicationTracker.entity_id == entity_id,
                SyndicationLender.deleted_at.is_(None),
                SyndicationTracker.deleted_at.is_(None),
            )
        )
    ).all()

    def _recency(ln: SyndicationLender):
        return (ln.chased_date or ln.response_date or ln.since or ln.updated_at.date(),)

    matrix: dict[str, dict[str, Any]] = {}
    for ln, tracker_no in rows:
        entry = {
            "syndication_id": str(ln.syndication_id), "tracker_no": tracker_no,
            "status": ln.status, "since": ln.since.isoformat() if ln.since else None,
            "response_date": ln.response_date.isoformat() if ln.response_date else None,
            "chased_date": ln.chased_date.isoformat() if ln.chased_date else None,
            "is_existing": ln.is_existing,
        }
        slot = matrix.setdefault(ln.lender_name, {"lender_name": ln.lender_name, "entries": []})
        slot["entries"].append(entry)
        # Latest posture = the most recent entry across this lender's syndications.
        if "_recency" not in slot or _recency(ln) >= slot["_recency"]:
            slot["_recency"] = _recency(ln)
            slot["latest"] = entry
    for slot in matrix.values():
        slot.pop("_recency", None)

    if not matrix:
        # Distinguish "entity has no lenders" from "no such entity".
        exists = (
            await ctx.session.execute(
                select(Entity.id).where(Entity.id == entity_id, Entity.tenant_id == ctx.tenant_id,
                                        Entity.deleted_at.is_(None))
            )
        ).scalar_one_or_none()
        if exists is None:
            raise NotFoundError(f"entity '{entity_id}' not found.")
    return {"entity_id": str(entity_id), "lenders": list(matrix.values())}


# --------------------------------------------------------------------------- #
# Documents — ATLAS "Data Register" (catalog + checklist)
# --------------------------------------------------------------------------- #
@router.post("/v1/documents", response_model=s.DocumentRead, status_code=201,
             tags=["Documents"], summary="Register a document (subject-aware)")
async def create_document(
    payload: s.DocumentCreate,
    response: Response,
    ctx: RequestContext = Depends(get_context),
) -> Any:
    await _ensure_subject_scope(ctx, "upload_remove_documents",
                                payload.subject_type, payload.subject_id)
    obj = await register_document(
        ctx.session, ctx.tenant_id, ctx.actor, payload.model_dump(exclude_unset=False)
    )
    response.headers["ETag"] = f'"{obj.version}"'
    return s.DocumentRead.model_validate(obj)


@router.post("/v1/documents/upload", response_model=s.DocumentRead, status_code=201,
             tags=["Documents"],
             summary="Upload a document file (bytes → object storage / inline)")
async def upload_document(
    response: Response,
    file: UploadFile = File(...),
    subject_type: str = Form(...),
    subject_id: uuid.UUID = Form(...),
    slot_key: str | None = Form(default=None),
    section: str | None = Form(default=None),
    title: str | None = Form(default=None),
    doc_type: str | None = Form(default=None),
    is_required: bool = Form(default=False),
    status: str = Form(default="On File"),
    notes: str | None = Form(default=None),
    ctx: RequestContext = Depends(get_context),
) -> Any:
    await _ensure_subject_scope(ctx, "upload_remove_documents", subject_type, subject_id)
    obj = await store_and_register(
        ctx.session, ctx.tenant_id, ctx.actor,
        subject_type=subject_type, subject_id=subject_id, data=await file.read(),
        filename=file.filename, content_type=file.content_type, slot_key=slot_key,
        section=section, title=title, doc_type=doc_type, is_required=is_required,
        status=status, notes=notes,
    )
    response.headers["ETag"] = f'"{obj.version}"'
    return s.DocumentRead.model_validate(obj)


def _document_routes(path_prefix: str, subject_type: str) -> None:
    """Register GET/POST /v1/<path_prefix>/{id}/documents and the data-register rollup."""
    label = subject_type.lower()

    @router.get(f"/v1/{path_prefix}/{{subject_id}}/documents",
                response_model=list[s.DocumentRead], tags=["Documents"],
                summary=f"Documents on file for a {label} (company-wide by default)",
                name=f"documents_{subject_type}")
    async def _get(subject_id: uuid.UUID, ctx: RequestContext = Depends(get_context),
                   limit: int = Query(default=200, ge=1, le=1000),
                   offset: int = Query(default=0, ge=0, le=100_000,
                                       description="Skip this many: the list is not cut at one "
                                                   "page (a company can hold several hundred)"),
                   scope: str = Query(default="auto",
                                      description="'auto'/'entity' = all of the company's "
                                                  "documents; 'subject' = only this record's")
                   ) -> Any:
        subj = await load_subject(ctx.session, ctx.tenant_id, subject_type, subject_id)
        if subj is not None:
            eid = subj.id if subject_type == "Entity" else getattr(subj, "entity_id", None)
            await _ensure_company_read(ctx, eid)
        rows = await documents_for_subject(
            ctx.session, ctx.tenant_id, subject_type, subject_id, scope=scope, limit=limit, offset=offset
        )
        return [s.DocumentRead.model_validate(r) for r in rows]

    @router.post(f"/v1/{path_prefix}/{{subject_id}}/documents",
                 response_model=s.DocumentRead, status_code=201, tags=["Documents"],
                 summary=f"Register a document against a {label}", name=f"add_document_{subject_type}")
    async def _post(subject_id: uuid.UUID, payload: s.DocumentCreate,
                    response: Response, ctx: RequestContext = Depends(get_context)) -> Any:
        await _ensure_subject_scope(ctx, "upload_remove_documents", subject_type, subject_id)
        data = payload.model_dump(exclude_unset=False)
        data["subject_type"] = subject_type  # path wins over body
        data["subject_id"] = subject_id
        obj = await register_document(ctx.session, ctx.tenant_id, ctx.actor, data)
        response.headers["ETag"] = f'"{obj.version}"'
        return s.DocumentRead.model_validate(obj)

    @router.post(f"/v1/{path_prefix}/{{subject_id}}/documents/upload",
                 response_model=s.DocumentRead, status_code=201, tags=["Documents"],
                 summary=f"Upload a document file for a {label}",
                 name=f"upload_document_{subject_type}")
    async def _upload(subject_id: uuid.UUID, response: Response,
                      file: UploadFile = File(...),
                      slot_key: str | None = Form(default=None),
                      section: str | None = Form(default=None),
                      title: str | None = Form(default=None),
                      doc_type: str | None = Form(default=None),
                      is_required: bool = Form(default=False),
                      status: str = Form(default="On File"),
                      notes: str | None = Form(default=None),
                      fy: str | None = Form(default=None, description="The year folder it was put in (FY26)"),
                      person: str | None = Form(default=None, description="Promoter KYC: whose paper"),
                      product_id: uuid.UUID | None = Form(default=None,
                                                          description="Evam Workings: which deal"),
                      ctx: RequestContext = Depends(get_context)) -> Any:
        await _ensure_subject_scope(ctx, "upload_remove_documents", subject_type, subject_id)
        obj = await store_and_register(
            ctx.session, ctx.tenant_id, ctx.actor,
            subject_type=subject_type, subject_id=subject_id, data=await file.read(),
            filename=file.filename, content_type=file.content_type, slot_key=slot_key,
            section=section, title=title, doc_type=doc_type, is_required=is_required,
            status=status, notes=notes,
        )
        # Release 414: the year, person or deal folder the person put it in is their choice
        # (PRISM reads these for itself only when nobody said).
        from app.repositories import folders as _folders

        chosen: dict[str, Any] = {}
        if fy and _folders._fy_year(fy.strip().upper().replace(" ", "")):
            chosen["fy"] = _folders.fy_label(_folders._fy_year(fy.strip().upper().replace(" ", "")) or 0)
        if person and person.strip():
            chosen["person"] = " ".join(person.split())[:120]
        if product_id is not None:
            chosen["product"] = str(product_id)
        if chosen:
            obj.meta = {**(obj.meta or {}), **chosen}
            await ctx.session.flush()
            await ctx.session.refresh(obj)      # updated_at is the database's: read it back
        response.headers["ETag"] = f'"{obj.version}"'
        return s.DocumentRead.model_validate(obj)

    @router.get(f"/v1/{path_prefix}/{{subject_id}}/data-register", tags=["Documents"],
                summary=f"Data Register (checklist + progress) for a {label}",
                name=f"data_register_{subject_type}")
    async def _rollup(subject_id: uuid.UUID,
                      ctx: RequestContext = Depends(get_context),
                      scope: str = Query(default="auto",
                                         description="'auto'/'entity' = the company's whole "
                                                     "document set; 'subject' = only this record")
                      ) -> dict[str, Any]:
        subj = await load_subject(ctx.session, ctx.tenant_id, subject_type, subject_id)
        if subj is not None:
            eid = subj.id if subject_type == "Entity" else getattr(subj, "entity_id", None)
            await _ensure_company_read(ctx, eid)
        return await data_register(ctx.session, ctx.tenant_id, subject_type, subject_id,
                                   scope=scope)


@router.post("/v1/entities/{entity_id}/documents/ingest", status_code=201, tags=["Documents"],
             summary="File a document a reader found (e-mail attachment, Drive file) — one copy per company")
async def ingest_entity_document(
    entity_id: uuid.UUID,
    file: UploadFile = File(...),
    kind: str = Form(...),
    source_ref: str = Form(...),
    item_key: str | None = Form(default=None),
    account: str | None = Form(default=None),
    section: str | None = Form(default=None),
    title: str | None = Form(default=None),
    meta: str | None = Form(default=None),
    row: str | None = Form(default=None),
    passwords: str | None = Form(default=None),
    ctx: RequestContext = Depends(get_context),
) -> Any:
    """The mailbox and Drive readers' door. Answers ``{"outcome": "new" | "duplicate" |
    "version" | "seen", "document": …}`` — ``duplicate`` means the company already held
    these bytes and the source was linked to that document instead of copied."""
    import json as _json

    from app.repositories.ingest import ingest_document

    # A reader's own key holds the narrow ingest grant; a person needs the desk's upload grant.
    await _ensure_subject_scope(ctx, "ingest_documents" if ctx.user is None
                                else "upload_remove_documents", "Entity", entity_id)
    try:
        meta_d = _json.loads(meta) if meta else {}
    except ValueError as exc:
        raise ValidationAppError(f"meta is not valid JSON: {exc}") from None
    # what the mail says the file's password is (a JSON list): tried on a locked file,
    # never stored or logged (release 440)
    try:
        tries = _json.loads(passwords) if passwords else []
    except ValueError:
        tries = []
    tries = [str(p) for p in tries if isinstance(p, str) and 0 < len(p) <= 64][:12] \
        if isinstance(tries, list) else []
    out = await ingest_document(
        ctx.session, ctx.tenant_id, ctx.actor, entity_id=entity_id, data=await file.read(),
        filename=file.filename, content_type=file.content_type, kind=kind.strip().lower(),
        source_ref=source_ref, item_key=item_key, account=account, section=section,
        title=title, meta=meta_d if isinstance(meta_d, dict) else {}, row=(row or "").strip() or None,
        passwords=tries)
    return {"outcome": out["outcome"], "source_id": str(out["source_id"]),
            **({"unlocked": True} if out.get("unlocked") else {}),
            "document": s.DocumentRead.model_validate(out["document"]).model_dump(mode="json"),
            # the first page's words (a scan's by OCR), only for a new file nothing placed:
            # the reader has the model read them (release 416)
            **({"head": out["head"]} if out.get("head") else {})}


@router.get("/v1/documents/{doc_id}/head", tags=["Documents"],
            summary="Reader: the words of a found document's first page (a scan's by OCR)")
async def found_document_head(doc_id: uuid.UUID, ctx: RequestContext = Depends(get_context)) -> Any:
    """For a document in a reader's own slot only. The Register reads the first page the
    way it does to name a file — a scanned page and a photo by OCR — so the reader's
    model can place a file the reader itself found no words in. ``place``: where that
    page's kind goes by rule, when it says (the Register's own pass does the same)."""
    from app.models import Entity
    from app.repositories import dedupe
    from app.repositories import folders as _structure
    from app.repositories.documents import analyse_file
    from app.repositories.ingest import HEAD_KEPT

    _reader_or_overseer(ctx)
    d = (await ctx.session.execute(select(Document).where(
        Document.tenant_id == ctx.tenant_id, Document.id == doc_id,
        Document.deleted_at.is_(None), _READER_SLOT()))).scalar_one_or_none()
    if d is None:
        raise NotFoundError(f"document '{doc_id}' not found.")
    blob = await dedupe._bytes_of(d)
    if blob is None:
        return {"id": str(d.id), "head": "", "place": None}
    name = d.original_filename or d.title
    head = str((await analyse_file(blob, name, read_pictures=True)).get("head") or "")
    ent = await ctx.session.get(Entity, d.entity_id) if d.entity_id else None
    companies = [x for x in ((ent.display_name, ent.legal_name) if ent else ()) if x]
    hit = _structure.page_place(head, companies,
                                sheet=str(name or "").lower().endswith((".xlsx", ".xlsm", ".xls", ".csv")))
    return {"id": str(d.id), "head": head[:HEAD_KEPT],
            "place": {"section": hit[0], "row": hit[1], "kind": hit[2]} if hit else None}


def _doc_name(d: Any, src: Any) -> str:
    """The name shown for a found document: the one PRISM gave it from its content when
    its own said nothing (release 410), else the name it has at its source."""
    if (d.meta or {}).get("original_name"):
        return d.original_filename or d.title
    return (src.name if src else None) or d.original_filename or d.title


def _READER_SLOT() -> Any:  # noqa: N802 - reads as the condition it is
    """A reader's own slot: loose in a folder ("x_…") or on a checklist row ("<row>~x_…")."""
    return or_(Document.slot_key.like("x\\_%"), Document.slot_key.like("%~x\\_%"))


# The Data Register's folder codes (Kannan's thirteen folders, Dec 2026) a reader may file into,
# plus its two "not sorted yet" folders.
READER_SECTIONS = {"kyc", "prom", "ops", "fin", "bank", "proj", "deal", "work", "cam", "sanc_disb",
                   "monitor", "corr", "meet", "From email", "From Drive"}
# ... and, from release 414, the new structure's own folders (app.repositories.folders).
from app.repositories import folders as _reader_folders  # noqa: E402

READER_SECTIONS |= set(_reader_folders.LEAVES)


def _reader_or_overseer(ctx: RequestContext) -> None:
    if ctx.user is None:
        authz.enforce_operation(None, "ingest_documents")
        return
    if not ({"Admin", "Management"} & set(ctx.user.roles)):
        raise ForbiddenError("Admin or Management only.")


@router.get("/v1/documents/found", tags=["Documents"],
            summary="Reader: the documents the mail and Drive readers filed, with their source")
async def found_documents(ctx: RequestContext = Depends(get_context),
                          after: uuid.UUID | None = Query(default=None),
                          limit: int = Query(default=500, ge=1, le=2000)) -> Any:
    """Live documents in a reader's own slot (``x_…``) — never a file a person put on a
    checklist row — with the first source's file name and Drive path, and the company's
    names (so a folder named after the company is not read as a kind of document)."""
    _reader_or_overseer(ctx)
    from app.models import DocumentSource

    q = (select(Document, Entity.display_name, Entity.legal_name)
         .join(Entity, Entity.id == Document.entity_id, isouter=True)
         .where(Document.tenant_id == ctx.tenant_id, Document.deleted_at.is_(None),
                Document.status != "Superseded", _READER_SLOT())
         .order_by(Document.id).limit(limit))
    if after is not None:
        q = q.where(Document.id > after)
    rows = (await ctx.session.execute(q)).all()
    ids = [d.id for d, *_ in rows]
    srcs: dict[uuid.UUID, Any] = {}
    if ids:
        for seen in (await ctx.session.execute(
                select(DocumentSource).where(DocumentSource.tenant_id == ctx.tenant_id,
                                             DocumentSource.document_id.in_(ids))
                .order_by(DocumentSource.seen_at.asc()))).scalars():
            srcs.setdefault(seen.document_id, seen)
    items = []
    for d, dn, ln in rows:
        src = srcs.get(d.id)
        meta = (src.meta or {}) if src else {}
        items.append({"id": str(d.id), "entity_id": str(d.entity_id) if d.entity_id else None,
                      "company": [x for x in (dn, ln) if x], "section": d.section,
                      "name": _doc_name(d, src),
                      "kind": src.kind if src else None, "path": meta.get("path"),
                      "via": meta.get("via"), "status": d.status,
                      "row": d.slot_key.split("~", 1)[0] if "~x_" in (d.slot_key or "") else None,
                      "review": (d.meta or {}).get("review"), "period": (d.meta or {}).get("period")})
    return {"items": items, "next": str(ids[-1]) if len(ids) == limit else None}


def _request_id() -> str | None:
    from evam_backend_core.logging import request_id_ctx

    return request_id_ctx.get()


class _Move(BaseModel):
    id: uuid.UUID
    section: str
    row: str | None = None      # a checklist row in that folder; None = loose in the folder
    placed: str | None = Field(default=None, max_length=120)  # how it was placed: on file, not in review
    period: dict[str, str] | None = None     # {"from": "YYYY-MM", "to": "YYYY-MM"}: the months it covers


_PERIOD_RX = re.compile(r"^(19|20)\d{2}-(0[1-9]|1[0-2])$")


class _ResectionIn(BaseModel):
    moves: list[_Move] = Field(min_length=1, max_length=2000)


@router.post("/v1/documents/resection", tags=["Documents"],
             summary="Reader: move reader-filed documents to another Data Register folder")
async def resection_documents(payload: _ResectionIn, ctx: RequestContext = Depends(get_context)) -> Any:
    """Only documents in a reader's own slot (``x_…``) move — a person's checklist files
    never do. The file, its status and its history are unchanged; only the folder."""
    _reader_or_overseer(ctx)
    bad = sorted({m.section for m in payload.moves if m.section not in READER_SECTIONS})
    if bad:
        raise ValidationAppError(f"Unknown folder(s): {', '.join(bad)}.")
    from app.repositories.ingest import READER_ROWS, reader_slot

    bad_rows = sorted({f"{m.section}/{m.row}" for m in payload.moves
                       if m.row and m.row not in READER_ROWS.get(m.section, set())})
    if bad_rows:
        raise ValidationAppError(f"Unknown checklist row(s): {', '.join(bad_rows)}.")
    want = {m.id: m for m in payload.moves}
    rows = (await ctx.session.execute(select(Document).where(
        Document.tenant_id == ctx.tenant_id, Document.id.in_(list(want)),
        Document.deleted_at.is_(None), _READER_SLOT()))).scalars().all()
    moved = 0
    for d in rows:
        m = want[d.id]
        to = m.section
        slot = reader_slot(d.slot_key or "", to, m.row)
        meta = dict(d.meta or {})
        # An Admin put it where it is (release 414): a reader's own re-sorting never moves
        # it again. A person moving it from the review list still can.
        if meta.get("moved") and not str(m.placed or "").startswith("moved by"):
            continue
        # placed now, or placed again (a person moved what PRISM placed): on file
        mark = (bool(m.placed) and d.status in ("On File", "Pending")
                and meta.get("review") in (None, "placed"))
        if mark:
            meta.update({"review": "placed", "placed_by": m.placed})
        period = m.period if m.period and _PERIOD_RX.match(str(m.period.get("from") or "")) \
            and _PERIOD_RX.match(str(m.period.get("to") or "")) else None
        if period and meta.get("period") != period:
            meta["period"] = {"from": period["from"], "to": period["to"]}
            mark = True
        if mark:
            d.meta = meta
        if d.section == to and d.slot_key == slot:
            moved += int(mark)
            continue
        ctx.session.add(AuditLog(
            tenant_id=ctx.tenant_id, actor=ctx.actor, action="document.resection",
            resource_type="documents", resource_id=str(d.id), request_id=_request_id(),
            changes={"section": {"from": d.section, "to": to},
                     **({"slot_key": {"from": d.slot_key, "to": slot}} if slot != d.slot_key else {})}))
        d.section = to
        d.slot_key = slot
        d.updated_by = ctx.actor
        moved += 1
    await ctx.session.flush()
    return {"moved": moved, "unchanged": len(rows) - moved, "not_movable": len(want) - len(rows)}


# ------------------------------------------------------------------ the documents explorer
_EXPLORER_DEAD = ("Superseded", "Removed", "Rejected")


async def _explorer_scope(ctx: RequestContext) -> Any:
    """The same rule as a company's own documents: the clients view decides — NONE is
    refused, SCOPED sees its connected companies (and what the user filed), the rest all."""
    from app.authz import scope as scope_mod
    from app.authz.engine import enforce_service_read, view_access
    from app.authz.matrix import Access

    enforce_service_read("company:composite", ctx.user)
    if ctx.user is None:
        return None
    granted = view_access(ctx.user, "clients")
    if granted is Access.NONE:
        raise ForbiddenError(f"Role(s) {sorted(ctx.user.roles)} have no access to company records.")
    if granted is not Access.SCOPED:
        return None
    return scope_mod.company_scoped_condition(await scope_mod.build_scope(ctx, ctx.user), Document)


def _needs_review() -> Any:
    """The SQL of ingest.needs_review: a FOUND document (mail / Drive source) nobody
    accepted or rejected, not placed by PRISM and not the team's own Drive filing."""
    from sqlalchemy import and_
    rv = Document.meta["review"].astext
    found = or_(Document.meta.contains({"sources": [{"kind": "email"}]}),
                Document.meta.contains({"sources": [{"kind": "drive"}]}))
    return and_(Document.status.notin_(("Verified", "Rejected")), found,
                or_(rv.is_(None), rv.notin_(("team-drive", "placed"))))


@router.get("/v1/documents/explorer/companies", tags=["Documents"],
            summary="Documents explorer: every company with documents on file, with counts per folder")
async def explorer_companies(ctx: RequestContext = Depends(get_context),
                             all: bool = Query(  # noqa: A002
                                 default=True,
                                 description="Every company, also those with no documents")) -> Any:
    """One row per company the caller may see: how many live documents, how many wait for
    review, per folder, and when the latest arrived. Newest first; with ``all`` (the
    default) companies with nothing on file follow, with zero counts."""
    from sqlalchemy import case

    from app.authz import scope as scope_mod
    from app.authz.engine import view_access
    from app.authz.matrix import Access

    clause = await _explorer_scope(ctx)
    base = [Document.tenant_id == ctx.tenant_id, Document.deleted_at.is_(None),
            Document.entity_id.is_not(None), Document.status.notin_(_EXPLORER_DEAD)]
    if clause is not None:
        base.append(clause)
    latest = func.max(func.coalesce(Document.uploaded_at, Document.created_at))
    rows = (await ctx.session.execute(
        select(Document.entity_id, func.count(), func.sum(case((_needs_review(), 1), else_=0)), latest)
        .where(*base).group_by(Document.entity_id))).all()
    folders: dict[uuid.UUID, dict[str, int]] = {}
    for eid, sec, n in (await ctx.session.execute(
            select(Document.entity_id, Document.section, func.count()).where(*base)
            .group_by(Document.entity_id, Document.section))).all():
        folders.setdefault(eid, {})[sec or "other"] = int(n)
    ids = [r[0] for r in rows]
    ents = {e.id: e for e in (await ctx.session.execute(select(Entity).where(
        Entity.tenant_id == ctx.tenant_id, Entity.id.in_(ids)))).scalars()} if ids else {}
    items: list[dict[str, Any]] = []
    for eid, n, review, last in rows:
        e = ents.get(eid)
        if e is None or e.deleted_at is not None:
            continue
        items.append({"entity_id": str(eid), "code": e.code, "name": e.display_name or e.legal_name,
                      "legal_name": e.legal_name, "documents": int(n), "needs_review": int(review or 0),
                      "last_at": last.isoformat() if last else None, "folders": folders.get(eid, {})})
    if all:
        # The companies with nothing on file yet — under the clients view's own list rule.
        conds = [Entity.tenant_id == ctx.tenant_id, Entity.deleted_at.is_(None)]
        if ctx.user is not None and view_access(ctx.user, "clients") is Access.SCOPED:
            conds.append(scope_mod.entity_list_condition(await scope_mod.build_scope(ctx, ctx.user), Entity))
        have = {i["entity_id"] for i in items}
        for e in (await ctx.session.execute(select(Entity).where(*conds))).scalars():
            if str(e.id) in have:
                continue
            items.append({"entity_id": str(e.id), "code": e.code, "name": e.display_name or e.legal_name,
                          "legal_name": e.legal_name, "documents": 0, "needs_review": 0,
                          "last_at": None, "folders": {}})
    items.sort(key=lambda i: i["last_at"] or "", reverse=True)
    return {"items": items, "total": len(items),
            "with_documents": sum(1 for i in items if i["documents"])}


@router.get("/v1/documents/explorer/search", tags=["Documents"],
            summary="Documents explorer: search every company's files by name (and company)")
async def explorer_search(ctx: RequestContext = Depends(get_context),
                          q: str = Query(default="", max_length=200),
                          needs_review: bool = Query(default=False),
                          limit: int = Query(default=300, ge=1, le=1000)) -> Any:
    """Every word must appear in the file's name or title, or the company's name or code.
    ``needs_review`` keeps only what waits for a person. Newest first."""
    clause = await _explorer_scope(ctx)
    words = [w for w in re.split(r"\s+", q.strip()) if w][:8]
    if not words and not needs_review:
        return {"items": [], "total": 0}
    conds = [Document.tenant_id == ctx.tenant_id, Document.deleted_at.is_(None),
             Document.entity_id.is_not(None), Document.status.notin_(_EXPLORER_DEAD)]
    if clause is not None:
        conds.append(clause)
    if needs_review:
        conds.append(_needs_review())
    for w in words:
        pat = "%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        conds.append(or_(Document.original_filename.ilike(pat), Document.title.ilike(pat),
                         Document.meta["original_name"].astext.ilike(pat),   # the name it came with
                         Entity.display_name.ilike(pat), Entity.legal_name.ilike(pat),
                         Entity.code.ilike(pat)))
    when = func.coalesce(Document.uploaded_at, Document.created_at)
    rows = (await ctx.session.execute(
        select(Document, Entity.code, Entity.display_name, Entity.legal_name)
        .join(Entity, Entity.id == Document.entity_id).where(*conds)
        .order_by(when.desc()).limit(limit))).all()
    items = [{**s.DocumentRead.model_validate(d).model_dump(mode="json"),
              "company_code": code, "company": dn or ln} for d, code, dn, ln in rows]
    return {"items": items, "total": len(items), "complete": len(items) < limit}


@router.get("/v1/documents/placed", tags=["Documents"],
            summary="Reader: documents PRISM placed on file without a person's review, newest first")
async def placed_documents(ctx: RequestContext = Depends(get_context),
                           since: datetime | None = Query(default=None),
                           limit: int = Query(default=500, ge=1, le=2000)) -> Any:
    """For the spot-check list: what the readers placed (by name and folders, by reading
    it, or by a person's earlier choice) and nobody has accepted or rejected yet."""
    _reader_or_overseer(ctx)
    from app.models import DocumentSource

    q = (select(Document, Entity.display_name, Entity.legal_name)
         .join(Entity, Entity.id == Document.entity_id, isouter=True)
         .where(Document.tenant_id == ctx.tenant_id, Document.deleted_at.is_(None),
                Document.status.in_(("On File", "Pending")), _READER_SLOT(),
                Document.meta["review"].astext == "placed")
         .order_by(Document.created_at.desc()).limit(limit))
    if since is not None:
        q = q.where(Document.created_at >= since)
    rows = (await ctx.session.execute(q)).all()
    srcs: dict[uuid.UUID, Any] = {}
    ids = [d.id for d, *_ in rows]
    if ids:
        for seen in (await ctx.session.execute(
                select(DocumentSource).where(DocumentSource.tenant_id == ctx.tenant_id,
                                             DocumentSource.document_id.in_(ids))
                .order_by(DocumentSource.seen_at.asc()))).scalars():
            srcs.setdefault(seen.document_id, seen)
    items = []
    for d, dn, ln in rows:
        src = srcs.get(d.id)
        meta = d.meta or {}
        items.append({"id": str(d.id), "entity_id": str(d.entity_id) if d.entity_id else None,
                      "company": dn or ln, "section": d.section,
                      "row": d.slot_key.split("~", 1)[0] if "~x_" in (d.slot_key or "") else None,
                      "name": _doc_name(d, src),
                      "kind": src.kind if src else None, "account": src.account if src else None,
                      "placed_by": meta.get("placed_by"), "what": meta.get("what"),
                      "period": meta.get("period"), "at": d.created_at.isoformat() if d.created_at else None})
    return {"items": items, "total": len(items)}


@router.get("/v1/documents/{doc_id}/found-content", tags=["Documents"],
            summary="Reader: the bytes of a document a reader filed (to open an old zip)")
async def found_document_content(doc_id: uuid.UUID, ctx: RequestContext = Depends(get_context)) -> Any:
    """Always the bytes themselves (never a redirect to object storage), and only for a
    document in a reader's own slot (``x_…``)."""
    _reader_or_overseer(ctx)
    d = (await ctx.session.execute(select(Document).where(
        Document.tenant_id == ctx.tenant_id, Document.id == doc_id,
        Document.deleted_at.is_(None), _READER_SLOT()))).scalar_one_or_none()
    if d is None:
        raise NotFoundError(f"document '{doc_id}' is not a reader's document.")
    blob: bytes | None = d.inline_content
    if blob is None and d.storage_uri:
        parsed = storage_mod.parse_s3_uri(d.storage_uri)
        store = storage_mod.get_storage()
        if parsed and store is not None:
            blob = await store.get(parsed[1])
    if blob is None:
        raise NotFoundError(f"document '{doc_id}' has no bytes on record.")
    return Response(content=blob, media_type=d.content_type or "application/octet-stream",
                    headers={"Content-Disposition": _content_disposition(d.original_filename or d.title)})


class _Unpacked(BaseModel):
    id: uuid.UUID
    documents: list[uuid.UUID] = Field(default_factory=list, max_length=300)
    left_out: int = 0
    kept: str | None = Field(default=None, max_length=200)


class _UnpackedIn(BaseModel):
    items: list[_Unpacked] = Field(min_length=1, max_length=500)


@router.post("/v1/documents/unpacked", tags=["Documents"],
             summary="Reader: a zip filed earlier was opened and its documents filed one by one")
async def unpacked_documents(payload: _UnpackedIn, ctx: RequestContext = Depends(get_context)) -> Any:
    """For each zip in a reader's slot: opened — it is marked *Superseded* by the
    documents inside (kept, with its history, never deleted; it leaves the folder and
    the review list); ``kept`` — it could not be opened (password, damaged): it stays,
    waiting for review, with the reason. Safe to repeat."""
    _reader_or_overseer(ctx)
    want = {i.id: i for i in payload.items}
    rows = (await ctx.session.execute(select(Document).where(
        Document.tenant_id == ctx.tenant_id, Document.id.in_(list(want)),
        Document.deleted_at.is_(None), _READER_SLOT()))).scalars().all()
    done = kept = 0
    for d in rows:
        it = want[d.id]
        meta = dict(d.meta or {})
        if it.kept or not it.documents:
            meta["kept_as_zip"] = it.kept or "nothing inside could be filed"
            d.meta = meta
            kept += 1
            continue
        if d.status == "Superseded":
            continue
        meta["unpacked"] = {"documents": [str(x) for x in it.documents], "left_out": it.left_out,
                            "by": ctx.actor}
        ctx.session.add(AuditLog(
            tenant_id=ctx.tenant_id, actor=ctx.actor, action="document.unpacked",
            resource_type="documents", resource_id=str(d.id), request_id=_request_id(),
            changes={"status": {"from": d.status, "to": "Superseded"},
                     "documents": [str(x) for x in it.documents]}))
        d.status = "Superseded"
        d.meta = meta
        d.updated_by = ctx.actor
        done += 1
    await ctx.session.flush()
    return {"unpacked": done, "kept": kept, "not_found": len(want) - len(rows)}


@router.get("/v1/documents/duplicates", tags=["Documents"],
            summary="Admin: documents whose bytes another live document of the company already holds")
async def document_duplicates(ctx: RequestContext = Depends(get_context),
                              limit: int = Query(default=200, ge=1, le=1000)) -> Any:
    from app.repositories.ingest import duplicate_groups

    if ctx.user is None or not ({"Admin", "Management"} & set(ctx.user.roles)):
        raise ForbiddenError("Admin or Management only.")
    groups = await duplicate_groups(ctx.session, ctx.tenant_id, limit=limit)
    return {"groups": groups, "total": len(groups)}


# Nested document + data-register routes for every subject type (matches ATLAS refType).
_document_routes("leads", "Lead")
_document_routes("deals", "Deal")
_document_routes("entities", "Entity")
_document_routes("counterparties", "Counterparty")
_document_routes("lending", "Lending")
_document_routes("syndication", "Syndication")
_document_routes("asset-monetisation", "AssetMonetisation")


@router.get("/v1/document-checklist/template", tags=["Documents"],
            summary="The Data Register checklist template, grouped by section")
async def document_checklist_template(
    ctx: RequestContext = Depends(get_context),
    applies_to: str = Query(default="*", description="Subject type, or '*' for all"),
) -> dict[str, Any]:
    """The configurable checklist as the ATLAS modal renders it — sections, each with its
    slots — before any documents are attached. Includes items scoped to ``applies_to`` and
    the universal ('*') items."""
    conds = [
        DocumentChecklistItem.tenant_id == ctx.tenant_id,
        DocumentChecklistItem.is_active.is_(True),
        DocumentChecklistItem.deleted_at.is_(None),
    ]
    if applies_to != "*":
        conds.append(or_(DocumentChecklistItem.applies_to == "*",
                         DocumentChecklistItem.applies_to == applies_to))
    rows = (
        await ctx.session.execute(
            select(DocumentChecklistItem).where(*conds).order_by(
                DocumentChecklistItem.section_order, DocumentChecklistItem.section,
                DocumentChecklistItem.sort_order, DocumentChecklistItem.label,
            )
        )
    ).scalars().all()

    sections: list[dict[str, Any]] = []
    index: dict[str, dict[str, Any]] = {}
    required_total = 0
    for it in rows:
        sec = index.get(it.section)
        if sec is None:
            sec = {"section": it.section, "section_order": it.section_order,
                   "required_total": 0, "items": []}
            index[it.section] = sec
            sections.append(sec)
        if it.is_required:
            required_total += 1
            sec["required_total"] += 1
        sec["items"].append({
            "slot_key": it.slot_key, "label": it.label, "is_required": it.is_required,
            "hint": it.hint,
        })
    return {"applies_to": applies_to, "required_total": required_total, "sections": sections}


def _content_disposition(filename: str, disposition: str = "inline") -> str:
    """RFC 6266 Content-Disposition. HTTP headers are latin-1, and a filename like
    "CAM example — Pinnacle …" (em-dash, U+2014) crashes response encoding — the
    download 500s for exactly the documents people name by hand. ASCII fallback for
    old agents, percent-encoded UTF-8 (filename*) for every current browser."""
    from urllib.parse import quote

    fallback = re.sub(r"[^\x20-\x7e]", "_", filename).replace('"', "'") or "document"
    return (f'{disposition}; filename="{fallback}"; '
            f"filename*=UTF-8''{quote(filename, safe='')}")


# "Download all" (release 437). Until now the zip was built in memory and refused over
# 200 MB — a company with a few hundred papers could not be downloaded at all. It is written
# to a temporary file and sent from there, so the Register holds one file at a time.
_ARCHIVE_TMP_PREFIX = "prism-archive-"
# Kept free on the disk the zip is written to: a full disk stops the whole server.
_ARCHIVE_FREE_FLOOR = 512 * 1024 * 1024
# Already compressed: deflating these again costs seconds of CPU a file and saves nothing.
_ARCHIVE_STORED = frozenset({
    "pdf", "zip", "rar", "7z", "gz", "jpg", "jpeg", "png", "gif", "webp", "heic", "tif", "tiff",
    "docx", "xlsx", "xlsm", "pptx", "mp3", "mp4", "m4a", "ogg", "opus", "wav",
})


def _archive_limit() -> int:
    """The largest zip, in bytes (``REGISTER_ARCHIVE_MAX_MB``)."""
    return max(1, int(get_settings().archive_max_mb)) * 1024 * 1024


def _archive_size_text(n: int) -> str:
    gb = n / (1024 ** 3)
    return f"{gb:g} GB" if gb >= 1 else f"{n // (1024 * 1024)} MB"


def _archive_forget(path: str) -> None:
    import contextlib
    import os

    with contextlib.suppress(OSError):
        os.unlink(path)


def _archive_sweep(folder: str, older_than_s: float = 3600.0) -> None:
    """Zips left by a download that never finished (the browser went away, the service was
    restarted mid-pack): removed once they are an hour old."""
    import os
    import time

    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        if not name.startswith(_ARCHIVE_TMP_PREFIX):
            continue
        full = os.path.join(folder, name)
        try:
            if time.time() - os.path.getmtime(full) > older_than_s:
                os.unlink(full)
        except OSError:
            continue


@router.get("/v1/entities/{entity_id}/documents/archive", tags=["Documents"],
            summary="Every current document of a company, as one .zip")
async def download_document_archive(
    entity_id: uuid.UUID, ctx: RequestContext = Depends(get_context),
    max_file_kb: int | None = Query(default=None, ge=50, le=200_000,
                                    description="Make each file at most this size (a smaller COPY)"),
    under: str | None = Query(default=None, max_length=600,
                              description="Only this folder and what is inside it: its path, "
                                          "the folder names joined by ' > '"),
) -> Any:
    """One click for the whole file: current (non-superseded) documents, in the Data
    Register's folders (release 414: "Customer Provided Info/Business Data/FY26/…"),
    bytes pulled from inline storage or the object store. A document with no bytes on
    record is left out and counted in ``X-Skipped``.

    Release 418: ``under`` packs one folder only; ``max_file_kb`` packs a smaller COPY of
    each file that is larger (see :mod:`app.repositories.shrink`) — ``X-Not-Reached`` counts
    the files that could not be brought under the size. Nothing on record changes.

    Release 437: the zip is written to a temporary file and sent from it, up to
    ``REGISTER_ARCHIVE_MAX_MB`` (2 GB); files that are already compressed are stored as
    they are."""
    import asyncio
    import os
    import shutil
    import tempfile
    import zipfile
    from pathlib import PurePosixPath

    from fastapi.responses import FileResponse
    from sqlalchemy.orm import defer
    from starlette.background import BackgroundTask

    from app.api.folders import company_people, company_products
    from app.models import Entity
    from app.repositories import folders as _structure
    from app.repositories import shrink as _shrink

    await _ensure_company_read(ctx, entity_id)
    only = [seg.strip() for seg in (under or "").split(" > ") if seg.strip()]
    ent = (await ctx.session.execute(select(Entity).where(
        Entity.tenant_id == ctx.tenant_id, Entity.id == entity_id,
        Entity.deleted_at.is_(None)))).scalar_one_or_none()
    if ent is None:
        raise NotFoundError(f"entity '{entity_id}' not found.")
    current = (Document.tenant_id == ctx.tenant_id, Document.entity_id == entity_id,
               Document.deleted_at.is_(None), Document.status != "Superseded")
    # The rows without their bytes: a file kept in the table is read when its turn comes,
    # not all of them at once.
    rows = (await ctx.session.execute(
        select(Document).options(defer(Document.inline_content)).where(*current)
        .order_by(Document.section, Document.uploaded_at))).scalars().all()
    inline = set((await ctx.session.execute(
        select(Document.id).where(*current, Document.inline_content.is_not(None)))).scalars().all())

    products = await company_products(ctx, entity_id)
    people = await company_people(ctx, entity_id, rows)
    store = storage_mod.get_storage()
    limit = _archive_limit()
    folder_tmp = tempfile.gettempdir()
    _archive_sweep(folder_tmp)
    fd, tmp = tempfile.mkstemp(prefix=_ARCHIVE_TMP_PREFIX, suffix=".zip", dir=folder_tmp)
    os.close(fd)
    names: set[str] = set()
    total = 0
    skipped = 0
    too_big = 0
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            for d in rows:
                path = _structure.place(d, products, people)["path"]
                if only and path[:len(only)] != only:
                    continue
                blob: bytes | None = None
                if d.id in inline:
                    blob = (await ctx.session.execute(
                        select(Document.inline_content).where(Document.id == d.id))).scalar_one_or_none()
                if blob is None and d.storage_uri and store is not None:
                    parsed = storage_mod.parse_s3_uri(d.storage_uri)
                    if parsed:
                        try:
                            blob = await store.get(parsed[1])
                        except Exception:  # noqa: BLE001 - one missing object skips one file
                            blob = None
                if blob is None:
                    skipped += 1
                    continue
                leaf = PurePosixPath(d.original_filename or d.title or str(d.id)).name
                packed: bytes = blob
                if max_file_kb and len(packed) > max_file_kb * 1024:
                    small = await asyncio.to_thread(_shrink.shrink, packed, leaf, max_file_kb * 1024)
                    packed, leaf = small["data"], small["name"]
                    too_big += int(not small["reached"])
                total += len(packed)
                if total > limit:
                    raise ValidationAppError(
                        f"These files are over {_archive_size_text(limit)} together — download "
                        "a folder at a time, or ask for a smaller size.")
                if shutil.disk_usage(folder_tmp).free - len(packed) < _ARCHIVE_FREE_FLOOR:
                    raise ValidationAppError(
                        "The server is short of disk room to pack these files — download a "
                        "folder at a time, and tell whoever looks after PRISM.")
                folder = "/".join(re.sub(r"[\\/:*?\"<>|]+", "-", seg).strip() or "Other" for seg in path)
                stem, suffix = (leaf.rsplit(".", 1) + [""])[:2] if "." in leaf else (leaf, "")
                name, n = f"{folder}/{leaf}", 2
                while name in names:
                    name = f"{folder}/{stem} ({n}){'.' + suffix if suffix else ''}"
                    n += 1
                names.add(name)
                how = zipfile.ZIP_STORED if suffix.lower() in _ARCHIVE_STORED else zipfile.ZIP_DEFLATED
                # writing a large file takes seconds: off the event loop, so the rest of the
                # Register keeps answering while a whole company is packed (release 424)
                await asyncio.to_thread(zf.writestr, name, packed, how)
        if not names:
            raise NotFoundError("No document bytes on record for this folder." if only
                                else "No document bytes on record for this company.")
    except BaseException:
        _archive_forget(tmp)
        raise
    what = re.sub(r"[\\/:*?\"<>|]+", "-", only[-1]).strip() if only else "documents"
    filename = f"{ent.code or ent.legal_name or 'company'}-{what}.zip"
    return FileResponse(
        tmp, media_type="application/zip", background=BackgroundTask(_archive_forget, tmp),
        headers={"Content-Disposition": _content_disposition(filename, "attachment"),
                 "X-Skipped": str(skipped), "X-Packed": str(len(names)),
                 "X-Not-Reached": str(too_big)})


@router.get("/v1/documents/{doc_id}/smaller", tags=["Documents"],
            summary="A smaller COPY of a document, to send (the file on record is not changed)")
async def download_smaller(doc_id: uuid.UUID, ctx: RequestContext = Depends(get_context),
                           max_kb: int = Query(ge=50, le=200_000,
                                               description="The size the copy should be within")) -> Any:
    """A bank's upload page or mailbox takes files up to a size. This answers with a copy
    of the document made to fit: a PDF's scanned pages and pictures, a picture, and the
    pictures inside a Word / PowerPoint / Excel file are drawn smaller (see
    :mod:`app.repositories.shrink`). ``X-Reached`` says whether the size was reached —
    when it could not be, the smallest copy made comes back; ``X-How`` says what was done.
    Nothing is stored and the document itself is untouched."""
    import asyncio
    from urllib.parse import quote as _quote

    from app.repositories import dedupe
    from app.repositories import shrink as _shrink

    doc = await _document_repo.get(ctx.session, ctx.tenant_id, doc_id)
    await _ensure_company_read(ctx, doc.entity_id)
    blob = await dedupe._bytes_of(doc)
    if blob is None:
        raise NotFoundError(f"document '{doc_id}' has no bytes on record (metadata-only).")
    name = doc.original_filename or doc.title or "document"
    out = await asyncio.to_thread(_shrink.shrink, blob, name, max_kb * 1024)
    changed_kind = out["name"] != name
    return Response(
        content=out["data"],
        media_type="image/jpeg" if changed_kind else (doc.content_type or "application/octet-stream"),
        headers={"Content-Disposition": _content_disposition(out["name"], "attachment"),
                 "X-Original-Bytes": str(out["original"]), "X-Bytes": str(len(out["data"])),
                 "X-Reached": "true" if out["reached"] else "false", "X-How": out["how"],
                 "X-Name": _quote(out["name"], safe="")})


@router.get("/v1/documents/{doc_id}/rendition", tags=["Documents"],
            summary="A Word / Excel / PowerPoint file's content, for the screen to show in place")
async def document_rendition(doc_id: uuid.UUID, ctx: RequestContext = Depends(get_context)) -> Any:
    """Release 411: **View** opens a file in place. A browser shows a PDF, a picture or
    text by itself (``/content``); for an Office file this answers with what it SAYS —
    sheets as tables, a document's paragraphs and tables, a deck's slide text — as plain
    structure, never HTML. Read access is the company file's, as for the bytes."""
    import asyncio

    from app.repositories import rendition
    from app.repositories.dedupe import _bytes_of

    doc = await _document_repo.get(ctx.session, ctx.tenant_id, doc_id)
    await _ensure_company_read(ctx, doc.entity_id)
    name = doc.original_filename or doc.title
    blob = await _bytes_of(doc)
    if blob is None:
        return {"kind": "none", "why": "This document has no bytes on the register.", "name": name}
    out = await asyncio.to_thread(rendition.render, blob, name)
    return {**out, "name": name}


@router.get("/v1/documents/{doc_id}/content", tags=["Documents"],
            summary="Fetch a document's bytes (inline) or its storage reference")
async def download_document(
    doc_id: uuid.UUID, ctx: RequestContext = Depends(get_context),
) -> Any:
    """Streams inline-stored bytes; for object-storage-backed documents, redirects to a
    freshly-signed URL (or streams through the API if configured); redirects to an http(s)
    ``storage_uri``; otherwise returns the reference. Metadata-only records 404."""
    doc = await _document_repo.get(ctx.session, ctx.tenant_id, doc_id)
    # Scope: the bytes are as sensitive as the company file they belong to.
    await _ensure_company_read(ctx, doc.entity_id)
    filename = doc.original_filename or doc.title
    if doc.inline_content is not None:
        return Response(
            content=doc.inline_content,
            media_type=doc.content_type or "application/octet-stream",
            headers={"Content-Disposition": _content_disposition(filename)},
        )
    if doc.storage_uri:
        parsed = storage_mod.parse_s3_uri(doc.storage_uri)
        store = storage_mod.get_storage()
        if parsed and store is not None:
            _bucket, key = parsed
            if get_settings().s3_stream_through_api:
                blob = await store.get(key)
                return Response(
                    content=blob,
                    media_type=doc.content_type or "application/octet-stream",
                    headers={"Content-Disposition": _content_disposition(filename)},
                )
            return RedirectResponse(await store.presigned_get_url(key, filename=filename))
        if doc.storage_uri.startswith(("http://", "https://")):
            return RedirectResponse(doc.storage_uri)
        return {"storage_backend": doc.storage_backend, "storage_uri": doc.storage_uri,
                "note": "Fetch these bytes from object storage (e.g. via a presigned URL)."}
    raise NotFoundError(f"document '{doc_id}' has no bytes on record (metadata-only).")
