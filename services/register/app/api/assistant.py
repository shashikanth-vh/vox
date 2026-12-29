"""Assistant reads — the facts Chitti answers from, one GET per kind of question.

Chitti is the desk's assistant ("what is Bhavana handling?", "we gave money to Zeon,
what's happening there?", "what's stuck?"). It must answer in seconds and never from
anything the asker could not open themselves, so the work splits cleanly:

* **The Register gathers.** Each route here is a plain, deterministic read that does the
  joins once, in SQL, and returns facts shaped for reading — company names, not ids;
  days in stage, not two timestamps. No model runs here.
* **Chitti writes.** It calls these routes as the signed-in caller (the gateway's
  delegated context, re-bound per GET) and one model call turns the facts into prose.

Rules every route keeps:

* **The caller's RBAC, section by section.** A module the role cannot see is named in
  ``restricted`` and contributes nothing — never silently missing; a SCOPED role gets
  the same scope clauses the list routes apply (``app.authz.scope``).
* **Names are matched, and the match is shown.** People are written on rows as free
  text ("Bhavana", "Bhavana K", an e-mail). A person's workload matches every name the
  roster knows them by — the same rule ``build_scope`` uses for ownership — and the
  response lists the raw values it matched, so a wrong match is visible.
* **Ambiguity is returned, not guessed.** A company or person query that fits more than
  one record answers ``ambiguous`` with the candidates; Chitti asks the user.
* **Read-only.** Nothing here writes.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime, timedelta
from difflib import SequenceMatcher
from typing import Any

from fastapi import Depends, Query
from sqlalchemy import Text, cast, func, literal, or_, select

from app.api.panorama import (
    AM_DEAD,
    AM_DONE,
    LENDING_DEAD,
    LENDING_DONE,
    ON_HOLD,
    SYN_DEAD,
    SYN_DONE,
    _bucket,
    _clip,
    _iso,
    _num,
    company_panorama,
)
from app.core.clock import tenant_today
from app.core.errors import ForbiddenError, ValidationAppError
from app.core.router import api_router
from app.core.security import RequestContext, get_context

router = api_router(tags=["Assistant"])

# A company/person match this far ahead of the runner-up is taken; closer than this the
# route answers ``ambiguous`` and lets the asker choose.
_CLEAR_LEAD = 0.15
# Live lines idle in one stage for this long are "stuck" unless the caller says otherwise.
_STUCK_DAYS = 45
_DONE_WORDS = {"complete", "completed", "done", "met", "waived", "satisfied", "received",
               "approved", "closed"}
_ME = {"me", "myself", "i", "my", "mine"}


# --------------------------------------------------------------------------------------
# Shared plumbing
# --------------------------------------------------------------------------------------
def _need_user(ctx: RequestContext) -> None:
    if ctx.user is None:
        raise ValidationAppError("Assistant reads need a signed-in identity.")


def _norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def _days_since(d: date | datetime | None, today: date) -> int | None:
    if d is None:
        return None
    if isinstance(d, datetime):
        d = d.date()
    return max(0, (today - d).days)


def _history_date(history: list | None) -> date | None:
    """The date of the newest history event that carries one (``at``)."""
    for ev in reversed(history or []):
        if isinstance(ev, dict) and ev.get("at"):
            try:
                return datetime.fromisoformat(str(ev["at"]).replace("Z", "+00:00")).date()
            except ValueError:
                continue
    return None


class _Reader:
    """One request's view of the Register under the caller's matrix and scope."""

    def __init__(self, ctx: RequestContext) -> None:
        self.ctx = ctx
        self.restricted: list[str] = []
        self._scope: Any = None

    def access(self, view: str) -> Any:
        from app.authz.engine import view_access

        assert self.ctx.user is not None  # _need_user ran first
        return view_access(self.ctx.user, view)

    def can(self, view: str) -> bool:
        from app.authz import Access

        return self.access(view) is not Access.NONE

    async def scope(self) -> Any:
        if self._scope is None:
            from app.authz.scope import build_scope

            assert self.ctx.user is not None  # _need_user ran first
            self._scope = await build_scope(self.ctx, self.ctx.user)
        return self._scope

    def note_restricted(self, section: str) -> None:
        if section not in self.restricted:
            self.restricted.append(section)

    async def rows(self, model: Any, view: str, section: str, *conds: Any,
                   order: Any = None, limit: int = 200) -> list[Any]:
        """Rows of ``model`` the caller may read. NONE → the section is named in
        ``restricted``; SCOPED → the list routes' own scope clause."""
        from app.authz import Access
        from app.authz.scope import _SUBJECT_MODELS, company_scoped_condition, list_condition

        acc = self.access(view)
        if acc is Access.NONE:
            self.note_restricted(section)
            return []
        stmt = select(model).where(model.tenant_id == self.ctx.tenant_id,
                                   model.deleted_at.is_(None), *conds)
        if acc is Access.SCOPED:
            scope = await self.scope()
            subject = next((k for k, m in _SUBJECT_MODELS.items() if m is model), None)
            stmt = stmt.where(list_condition(scope, subject) if subject
                              else company_scoped_condition(scope, model))
        if order is not None:
            stmt = stmt.order_by(order)
        return list((await self.ctx.session.execute(stmt.limit(limit))).scalars().all())

    async def names_of_entities(self, ids: set[Any]) -> dict[str, str]:
        from app.models import Entity

        ids = {i for i in ids if i}
        if not ids:
            return {}
        rows = (await self.ctx.session.execute(select(
            Entity.id, Entity.display_name, Entity.legal_name).where(
            Entity.tenant_id == self.ctx.tenant_id, Entity.id.in_(ids)))).all()
        return {str(r[0]): (r[1] or r[2]) for r in rows}


def _rank(q: str, *values: str | None) -> float:
    """1.0 exact · 0.9 starts-with · 0.8 whole-word inside · 0.7 inside; else 0."""
    ql = _norm(q)
    best = 0.0
    for v in values:
        vl = _norm(v)
        if not vl or not ql:
            continue
        if vl == ql:
            return 1.0
        if vl.startswith(ql + " ") or vl.startswith(ql):
            best = max(best, 0.9)
        elif re.search(rf"\b{re.escape(ql)}\b", vl):
            best = max(best, 0.8)
        elif ql in vl:
            best = max(best, 0.7)
    return best


# A misspelt name ("Bhavna" for "Bhavana") still finds the colleague, but ranks below any
# real match so it never outruns one.
_NEAR_MIN = 0.8
_NEAR_WEIGHT = 0.75


def _near(q: str, *values: str | None) -> float:
    """Best spelling similarity (0..1) of ``q`` to a whole name or one word of it, or 0
    below ``_NEAR_MIN`` — Python's difflib, because the roster is a few hundred rows."""
    best = 0.0
    for v in values:
        vl = _norm(v)
        for part in {vl, *vl.split(" ")}:
            if part:
                best = max(best, SequenceMatcher(None, q, part).ratio())
    return best if best >= _NEAR_MIN else 0.0


def _pick(cands: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, bool]:
    """(the winner, ambiguous?) — a clear lead wins; otherwise the caller chooses."""
    if not cands:
        return None, False
    cands.sort(key=lambda c: -c["score"])
    if len(cands) == 1 or cands[0]["score"] - cands[1]["score"] >= _CLEAR_LEAD:
        return cands[0], False
    # Two records with the same name and the same score are still one company only
    # when they are the same anchor.
    if cands[0].get("entity_id") and cands[0].get("entity_id") == cands[1].get("entity_id"):
        return cands[0], False
    return None, True


# --------------------------------------------------------------------------------------
# Finding companies and people
# --------------------------------------------------------------------------------------
async def _company_candidates(rd: _Reader, q: str, limit: int = 8) -> list[dict[str, Any]]:
    from app.models import Entity, Lead, Prospect

    ctx = rd.ctx
    ql = _norm(q)
    like = f"%{ql}%"
    out: dict[str, dict[str, Any]] = {}

    if rd.can("clients"):
        sim = func.greatest(func.similarity(func.lower(Entity.legal_name), ql),
                            func.similarity(func.lower(func.coalesce(Entity.display_name, "")), ql))
        stmt = select(Entity, sim.label("sim")).where(
            Entity.tenant_id == ctx.tenant_id, Entity.deleted_at.is_(None),
            or_(func.lower(Entity.legal_name).like(like),
                func.lower(func.coalesce(Entity.display_name, "")).like(like),
                func.lower(func.coalesce(Entity.code, "")) == ql,
                sim > 0.35))
        from app.authz import Access

        if rd.access("clients") is Access.SCOPED:
            scope = await rd.scope()
            stmt = stmt.where(or_(Entity.id.in_(scope.entity_ids or {uuid.UUID(int=0)}),
                                  Entity.created_by.in_(scope.own_emails or {""})))
        for ent, s in (await ctx.session.execute(stmt.order_by(sim.desc()).limit(25))).all():
            score = max(_rank(q, ent.legal_name, ent.display_name, ent.code), float(s or 0) * 0.85)
            out[str(ent.id)] = {"kind": "company", "entity_id": str(ent.id),
                                "name": ent.display_name or ent.legal_name,
                                "legal_name": ent.legal_name, "sector": ent.sector,
                                "city": ent.city, "score": round(score, 3)}
    else:
        rd.note_restricted("clients")

    # Leads that never settled a client master still name a company.
    for lead in await rd.rows(Lead, "leads", "leads", Lead.entity_id.is_(None),
                              func.lower(Lead.company).like(like), limit=25):
        key = "lead:" + _norm(lead.company)
        if key not in out:
            out[key] = {"kind": "company", "entity_id": None, "name": lead.company,
                        "via": "lead", "score": round(_rank(q, lead.company) * 0.95, 3)}

    if rd.can("prospects"):
        for p in (await ctx.session.execute(select(Prospect).where(
                Prospect.tenant_id == ctx.tenant_id, Prospect.deleted_at.is_(None),
                Prospect.entity_id.is_(None),
                func.lower(Prospect.name).like(like)).limit(15))).scalars().all():
            key = "prospect:" + _norm(p.name)
            if key not in out and ("lead:" + _norm(p.name)) not in out:
                out[key] = {"kind": "company", "entity_id": None, "name": p.name,
                            "via": "prospect", "score": round(_rank(q, p.name) * 0.9, 3)}
    cands = sorted(out.values(), key=lambda c: -c["score"])
    return [c for c in cands if c["score"] > 0][:limit]


async def _people_rows(rd: _Reader) -> list[Any]:
    from app.models import Person

    return list((await rd.ctx.session.execute(select(Person).where(
        Person.tenant_id == rd.ctx.tenant_id, Person.deleted_at.is_(None)))).scalars().all())


async def _person_candidates(rd: _Reader, q: str) -> list[dict[str, Any]]:
    ctx = rd.ctx
    ql = _norm(q)
    if ql in _ME and ctx.user is not None:
        ql = _norm(ctx.user.email)
    cands = []
    for p in await _people_rows(rd):
        email = _norm(p.email)
        score = max(_rank(ql, p.name, p.full_name), 1.0 if ql and ql in (email, email.split("@")[0]) else 0.0)
        if score == 0 and len(ql) > 3:
            score = round(_NEAR_WEIGHT * _near(ql, p.name, p.full_name), 3)
        if score > 0:
            cands.append({"kind": "person", "name": p.full_name, "handle": p.name,
                          "email": p.email, "role": p.role, "inactive": p.inactive,
                          "reports_to": p.reports_to, "score": round(score, 3), "_row": p})
    # An inactive namesake never outranks the active colleague of the same name.
    cands.sort(key=lambda c: (-c["score"], c["inactive"]))
    return cands


def _public(c: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in c.items() if not k.startswith("_")}


def _likely_person(companies: list[dict[str, Any]], people: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The colleague a name most likely means, when no company matches it as a whole word
    ("Bhavna" sits inside "Bhavnagar" but is Bhavana's name) and the colleague fits as well."""
    top = companies[0]["score"] if companies else 0.0
    if top < 0.8 and people and people[0]["score"] >= 0.6 and people[0]["score"] >= top - 0.1:
        return _public(people[0])
    return None


@router.get("/v1/assistant/find", summary="Find companies and people by name, as the caller sees them")
async def assistant_find(ctx: RequestContext = Depends(get_context),
                         q: str = Query(min_length=2, max_length=200)) -> dict[str, Any]:
    _need_user(ctx)
    rd = _Reader(ctx)
    companies = await _company_candidates(rd, q)
    people: list[dict[str, Any]] = []
    likely: dict[str, Any] | None = None
    if rd.can("employees"):
        cands = await _person_candidates(rd, q)
        likely = _likely_person(companies, cands)
        people = [_public(c) for c in cands[:6]]
    else:
        rd.note_restricted("employees")
    return {"query": q, "companies": companies, "people": people,
            **({"likely_person": likely} if likely else {}), "restricted": rd.restricted}


# --------------------------------------------------------------------------------------
# One company: Company 360 + the loan book + what moved lately
# --------------------------------------------------------------------------------------
async def _loan_book(rd: _Reader, eid: uuid.UUID, lending: list[Any]) -> dict[str, Any]:
    """What we lent and how it is behaving: accounts, balance, repayments, conditions."""
    from app.core.config import get_settings
    from app.models.advaya import DisbursementTranche
    from app.models.lms import LoanAccount, LoanAccountCondition, LoanLedgerEntry

    # Servicing (the loan account + statement ledger) is a separate switch, off until a
    # servicing team runs it: then repayments are simply not recorded in PRISM, and the
    # answer must say so instead of implying "no repayments".
    servicing = "on" if get_settings().lms_enabled else "off"
    if not rd.can("lending"):
        rd.note_restricted("loan_book")
        return {"servicing": servicing, "accounts": [], "tranches": []}
    ctx = rd.ctx
    lend_ids = [str(r.id) for r in lending]
    if not lend_ids:
        return {"servicing": servicing, "accounts": [], "tranches": []}
    tracker_of = {str(r.id): r.tracker_no for r in lending}
    accts = (await ctx.session.execute(select(LoanAccount).where(
        LoanAccount.tenant_id == ctx.tenant_id, LoanAccount.deleted_at.is_(None),
        LoanAccount.lending_id.in_(lend_ids)).order_by(LoanAccount.account_no))).scalars().all()
    accounts = []
    for a in accts:
        entries = (await ctx.session.execute(select(LoanLedgerEntry).where(
            LoanLedgerEntry.tenant_id == ctx.tenant_id, LoanLedgerEntry.deleted_at.is_(None),
            LoanLedgerEntry.account_id == a.id)
            .order_by(LoanLedgerEntry.entry_date, LoanLedgerEntry.entry_no))).scalars().all()
        repayments = [e for e in entries if e.credit]
        conds = (await ctx.session.execute(select(LoanAccountCondition).where(
            LoanAccountCondition.tenant_id == ctx.tenant_id,
            LoanAccountCondition.deleted_at.is_(None),
            LoanAccountCondition.account_id == a.id))).scalars().all()
        pending = [c for c in conds if c.required and str(c.status or "").lower() not in _DONE_WORDS]
        accounts.append({
            "line": tracker_of.get(a.lending_id), "account_no": a.account_no,
            "facility": a.facility_type, "disbursed_on": _iso(a.disbursed_on),
            "amount": _num(a.amount), "rate_pct": _num(a.rate_pct), "rate_kind": a.rate_kind,
            "tenor_months": a.tenor_months, "emi": _num(a.emi_amount),
            "repayment_start": _iso(a.repayment_start),
            "status": a.status, "overdue_position": a.overdue_position,
            "provisioning": _num(a.provisioning_amount), "closed_on": _iso(a.closed_on),
            "outstanding": _num(entries[-1].balance) if entries else _num(a.amount),
            "repaid_total": round(sum(float(e.credit or 0) for e in repayments), 2) if repayments else 0.0,
            "last_repayment": None if not repayments else {
                "on": _iso(repayments[-1].entry_date), "amount": _num(repayments[-1].credit),
                "particulars": repayments[-1].particulars},
            "recent_entries": [{"on": _iso(e.entry_date), "type": e.entry_type,
                                "particulars": e.particulars, "debit": _num(e.debit),
                                "credit": _num(e.credit), "balance": _num(e.balance)}
                               for e in entries[-6:]],
            "conditions_pending": [{"label": _clip(c.label, 160), "type": c.condition_type,
                                    "status": c.status, "due": _iso(c.expiry_date)}
                                   for c in pending[:15]],
            "conditions_pending_count": len(pending),
            "note": a.note,
        })
    tranches = (await ctx.session.execute(select(DisbursementTranche).where(
        DisbursementTranche.tenant_id == ctx.tenant_id,
        DisbursementTranche.deleted_at.is_(None),
        DisbursementTranche.lending_id.in_(lend_ids))
        .order_by(DisbursementTranche.disbursed_on.asc().nulls_last()))).scalars().all()
    return {"servicing": servicing, "accounts": accounts, "tranches": [{
        "line": tracker_of.get(t.lending_id), "ref": t.tranche_ref, "amount": _num(t.amount),
        "disbursed_on": _iso(t.disbursed_on),
        "status": getattr(t, "booking_status", None)} for t in tranches]}


def _change_request_gate(rd: _Reader) -> Any:
    """The /v1/requests rule, verbatim: a request is visible for a subject type the caller
    may approve (Admin/Management: all) or one the caller raised."""
    from app.authz.matrix import APPROVER_FOR_SUBJECT
    from app.models.users import ChangeRequest

    assert rd.ctx.user is not None
    approvable = {st for st, roles in APPROVER_FOR_SUBJECT.items() if rd.ctx.user.roles & roles}
    return or_(ChangeRequest.subject_type.in_(approvable or {"__none__"}),
               ChangeRequest.requested_by == rd.ctx.user.email)


async def _pending_changes(rd: _Reader, subjects: list[tuple[str, Any]],
                           requested_by: str | None = None,
                           every: bool = False) -> list[dict[str, Any]]:
    from app.models.users import ChangeRequest

    ctx = rd.ctx
    conds = [ChangeRequest.tenant_id == ctx.tenant_id, ChangeRequest.deleted_at.is_(None),
             ChangeRequest.status == "Pending", _change_request_gate(rd)]
    if requested_by:
        conds.append(func.lower(ChangeRequest.requested_by) == requested_by.lower())
        # Only on lines the caller can see — a colleague's request elsewhere stays hidden.
        conds.append(ChangeRequest.subject_id.in_([s[1] for s in subjects] or [uuid.UUID(int=0)]))
    elif subjects:
        conds.append(ChangeRequest.subject_id.in_([s[1] for s in subjects]))
    elif not every:
        return []
    rows = (await ctx.session.execute(select(ChangeRequest).where(*conds)
                                      .order_by(ChangeRequest.created_at.desc()).limit(25))).scalars().all()
    return [{"subject": r.subject_type, "field": r.field, "from": r.from_value, "to": r.to_value,
             "requested_by": r.requested_by, "requested_on": _iso(r.created_at),
             "note": _clip(r.note, 200)} for r in rows]


async def _audit_sentences(rd: _Reader, *, since: datetime, actor: str | None = None,
                           resource_ids: set[str] | None = None,
                           limit: int = 40) -> list[dict[str, Any]] | None:
    """The Activity Log's sentences — Admin-only, the same gate as its own screen.
    None = the caller may not read it (named in ``restricted`` by the caller)."""
    from app.api.activity import (
        _companies_for,
        _interaction_bits,
        _lender_bits,
        _row_detail,
        _sentence,
        _vox_bits,
    )
    from app.db.base import AuditLog

    if not rd.can("activity_log"):
        return None
    ctx = rd.ctx
    conds = [AuditLog.tenant_id == ctx.tenant_id, AuditLog.at >= since,
             AuditLog.resource_type != "session"]
    if actor:
        conds.append(func.lower(AuditLog.actor) == actor.lower())
    if resource_ids is not None:
        if not resource_ids:
            return []
        conds.append(AuditLog.resource_id.in_(list(resource_ids)))
    rows = list((await ctx.session.execute(select(AuditLog).where(*conds)
                                           .order_by(AuditLog.at.desc()).limit(limit))).scalars().all())
    companies = await _companies_for(ctx.session, ctx.tenant_id, rows)
    ib = await _interaction_bits(ctx.session, ctx.tenant_id, rows)
    lb = await _lender_bits(ctx.session, ctx.tenant_id, rows)
    vb = await _vox_bits(ctx.session, ctx.tenant_id, rows)
    out = []
    for r in rows:
        company, _code = companies.get(r.resource_id or "", ("", ""))
        out.append({"at": r.at.isoformat(), "who": r.actor or "", "company": company,
                    "what": _sentence(r.action, r.resource_type, r.changes, company,
                                      _row_detail(r, ib, lb, vb))})
    return out


def _slim_panorama(p: dict[str, Any], today: date) -> dict[str, Any]:
    """Company 360 without what a reader never needs (ladders, row ids, 50 file rows),
    with days-in-stage worked out so nobody subtracts dates in their head."""
    p = dict(p)
    for r in p.get("lending", []):
        r.pop("ladder", None)
        r.pop("id", None)
        r["days_in_stage"] = _days_since(
            date.fromisoformat(r["stage_updated_at"][:10]) if r.get("stage_updated_at") else None, today)
    for key in ("syndication", "asset_monetisation"):
        for r in p.get(key, []):
            r.pop("ladder", None)
    from app.repositories import folders

    def folder(d: dict[str, Any]) -> str | None:
        """The Data Register folder a document is in, by name (release 414) — not its code."""
        if not d.get("section"):
            return None
        _top, leaf = folders.leaf_of(d.get("section"), d.get("slot_key"),
                                     d.get("original_filename") or d.get("title"),
                                     d.get("subject_type"), d.get("doc_type"))
        return folders.LEAVES[leaf]["title"] if leaf in folders.LEAVES else folders.UNSORTED.get(leaf, leaf)

    docs = p.get("documents", [])
    p["documents"] = [{**{k: d.get(k) for k in ("title", "doc_type", "uploaded_at", "uploaded_by")},
                       "section": folder(d)} for d in docs[:10]]
    p["documents_total"] = len(docs)
    anchor = dict(p.get("anchor") or {})
    for k in ("pan", "gstin", "tags", "promoter_group_code"):
        anchor.pop(k, None)
    p["anchor"] = anchor
    p.pop("brief_full", None)
    return p


@router.get("/v1/assistant/company",
            summary="Everything about one company: owners, stages, loans, what's pending and what moved")
async def assistant_company(ctx: RequestContext = Depends(get_context),
                            q: str | None = Query(default=None, max_length=300),
                            entity_id: str | None = Query(default=None),
                            days: int = Query(default=30, ge=1, le=365)) -> dict[str, Any]:
    from app.models import AssetMonetisation, Deal, Lead, LendingTracker, SyndicationTracker

    _need_user(ctx)
    rd = _Reader(ctx)
    today = tenant_today()
    eid: uuid.UUID | None = None
    name_only: str | None = None
    candidates: list[dict[str, Any]] = []
    if entity_id:
        try:
            eid = uuid.UUID(entity_id)
        except ValueError as exc:
            raise ValidationAppError("entity_id must be a UUID.") from exc
    else:
        if not (q or "").strip():
            raise ValidationAppError("Pass q (a company name) or entity_id.")
        candidates = await _company_candidates(rd, q or "")
        best, ambiguous = _pick(candidates)
        if rd.can("employees"):
            person = _likely_person(candidates, await _person_candidates(rd, q or ""))
            if person is not None:
                return {"found": False, "query": q, "looks_like_person": person | {
                    "hint": "This reads as a colleague's name; ask about their work instead."},
                    "candidates": candidates[:3], "restricted": rd.restricted}
        if ambiguous:
            return {"ambiguous": True, "query": q, "candidates": candidates,
                    "restricted": rd.restricted}
        if best is None:
            return {"found": False, "query": q, "candidates": [], "restricted": rd.restricted}
        if best.get("entity_id"):
            eid = uuid.UUID(best["entity_id"])
        else:
            name_only = best["name"]

    p = await company_panorama(ctx=ctx, entity_id=str(eid) if eid else None, company=name_only)
    restricted = list(dict.fromkeys(rd.restricted + list(p.get("restricted") or [])))
    rd.restricted = restricted
    out = _slim_panorama(p, today)

    lending: list[Any] = []
    subjects: list[tuple[str, Any]] = []
    if eid is not None:
        lending = await rd.rows(LendingTracker, "lending", "lending", LendingTracker.entity_id == eid)
        synd = await rd.rows(SyndicationTracker, "syndication", "syndication",
                             SyndicationTracker.entity_id == eid)
        am = await rd.rows(AssetMonetisation, "asset_monetisation", "asset_monetisation",
                           AssetMonetisation.entity_id == eid)
        leads = await rd.rows(Lead, "leads", "leads", Lead.entity_id == eid)
        deals = await rd.rows(Deal, "deals", "deals", Deal.entity_id == eid)
        subjects = ([("Lending", r.id) for r in lending] + [("Syndication", r.id) for r in synd]
                    + [("AssetMonetisation", r.id) for r in am] + [("Lead", r.id) for r in leads]
                    + [("Deal", r.id) for r in deals])
        # Days in stage for the mandates, from their own history.
        hist = {r.tracker_no: _history_date(r.status_history) for r in synd + am}
        for key in ("syndication", "asset_monetisation"):
            for r in out.get(key, []):
                r["days_in_status"] = _days_since(hist.get(r.get("tracker_no")), today)
        # Company 360 names the disbursed amount; the dates belong beside it.
        dates = {r.tracker_no: r for r in lending}
        for r in out.get("lending", []):
            src = dates.get(r.get("tracker_no"))
            if src is not None:
                r["disbursement_date"] = _iso(src.disbursement_date)
                r["proposed_disbursement"] = {"amount_cr": _num(src.proposed_disbursement_amount),
                                              "date": _iso(src.proposed_disbursement_date)}
        out["loan_book"] = await _loan_book(rd, eid, lending)
        out["pending_changes"] = await _pending_changes(rd, subjects)
        ids = {str(eid)} | {str(s[1]) for s in subjects}
        activity = await _audit_sentences(rd, since=datetime.now(UTC) - timedelta(days=days),
                                          resource_ids=ids)
        if activity is None:
            rd.note_restricted("activity_log")
        out["recent_activity"] = activity or []
    out["restricted"] = rd.restricted
    out["as_of"] = today.isoformat()
    if candidates and len(candidates) > 1:
        out["other_matches"] = [c["name"] for c in candidates[1:4]]
    return out


# --------------------------------------------------------------------------------------
# One person: their book, what waits on them, what they did lately
# --------------------------------------------------------------------------------------
async def _access_user_id(ctx: RequestContext, email: str | None) -> tuple[uuid.UUID | None, str | None]:
    """The person's Access user id (assignments key on it). (None, why) when unknown."""
    if not email:
        return None, "no e-mail on the roster, so assignments could not be read"
    try:
        from app.api.people_sync import _list_access_users

        users = await _list_access_users(ctx.tenant_code)
    except Exception:  # noqa: BLE001 - the workload still answers from names
        return None, ("formal assignments could not be read (Access did not answer); "
                      "lines are matched by name only")
    for u in users:
        if _norm(u.get("email")) == _norm(email) and u.get("id"):
            try:
                return uuid.UUID(str(u["id"])), None
            except ValueError:
                break
    return None, "no sign-in found for this e-mail, so assignments could not be read"


def _person_names(person: Any, everyone: list[Any]) -> set[str]:
    """Every name this person is written as on rows — the ``build_scope`` rule (handle,
    full name, e-mail local part, e-mail) plus the first name when no colleague shares it."""
    names = {_norm(person.name), _norm(person.full_name)}
    if person.email:
        names |= {_norm(person.email), _norm(person.email).split("@")[0]}
    first = _norm(person.full_name).split(" ")[0] if person.full_name else ""
    if first and len(first) > 2:
        shared = [p for p in everyone if p.id != person.id
                  and (_norm(p.full_name).split(" ")[0] == first or _norm(p.name) == first)]
        if not shared:
            names.add(first)
    return {n for n in names if n}


_LINE_KINDS: list[tuple[str, str, str]] = [
    # (subject_type, view, label)
    ("Lending", "lending", "Lending"),
    ("Syndication", "syndication", "Platform deal"),
    ("AssetMonetisation", "asset_monetisation", "Asset monetisation"),
    ("Deal", "deals", "Deal"),
    ("Lead", "leads", "Lead"),
]


def _line_state(subject: str, r: Any) -> tuple[str | None, str]:
    """(stage/status text, bucket) for any line kind."""
    if subject == "Lending":
        return r.stage, _bucket(r.stage, LENDING_DEAD, LENDING_DONE)
    if subject == "Syndication":
        return r.status, _bucket(r.status, SYN_DEAD, SYN_DONE)
    if subject == "AssetMonetisation":
        return r.status, _bucket(r.status, AM_DEAD, AM_DONE)
    if subject == "Lead":
        state = "Converted" if r.converted_deal_id else (r.status or "Active")
        return state, ("done" if r.converted_deal_id else "flight" if state == "Active"
                       else "hold" if state in ON_HOLD else "dead")
    # The deal funnel (evam_backend_core.lifecycle.DEAL_FUNNEL_STAGES).
    return r.stage, _bucket(r.stage, {"Screened Out", "Closed Lost", "Dropped", "Rejected"},
                            {"Closed Won"})


def _line_view(subject: str, label: str, r: Any, company: str, role: str,
               today: date) -> dict[str, Any]:
    state, bucket = _line_state(subject, r)
    since: date | None = None
    if subject == "Lending":
        since = r.stage_updated_at
    elif subject in ("Syndication", "AssetMonetisation"):
        since = _history_date(r.status_history)
    elif subject == "Deal":
        since = _history_date(r.stage_history)
    if since is None and getattr(r, "updated_at", None) is not None:
        since = r.updated_at.date()
    amount = (_num(getattr(r, "indicative_value_cr", None)) if subject == "AssetMonetisation"
              else _num(getattr(r, "amount_cr", None)))
    view: dict[str, Any] = {
        "kind": label, "company": company,
        "ref": getattr(r, "tracker_no", None) or getattr(r, "lead_no", None) or getattr(r, "code", None),
        "stage": state, "bucket": bucket, "role": role,
        "amount_cr": amount, "pending_with": getattr(r, "pending_with", None),
        "days_in_stage": _days_since(since, today),
    }
    if subject == "Lead":
        view.update({"temperature": r.temperature, "next_action": _clip(r.next_action, 200),
                     "next_action_date": _iso(r.next_action_date),
                     "last_touch": _iso(r.last_interaction_date)})
    if subject == "Lending":
        view.update({"sanction_date": _iso(r.sanction_date),
                     "disbursed_amount_cr": _num(r.disbursed_amount),
                     "remarks": _clip(r.remarks, 200)})
    return view


@router.get("/v1/assistant/person",
            summary="What one person is handling: their lines, what waits on them, what they did lately")
async def assistant_person(ctx: RequestContext = Depends(get_context),
                           q: str = Query(min_length=1, max_length=200),
                           days: int = Query(default=14, ge=1, le=120)) -> dict[str, Any]:
    from app.authz.scope import _SUBJECT_MODELS
    from app.models import Interaction
    from app.models.covenants import EwsCase
    from app.models.users import LineAssignment

    _need_user(ctx)
    rd = _Reader(ctx)
    if not rd.can("employees"):
        raise ForbiddenError("Your role cannot look up colleagues (the team roster is not in your access).")
    cands = await _person_candidates(rd, q)
    best, ambiguous = _pick(cands)
    if ambiguous:
        return {"ambiguous": True, "query": q, "candidates": [_public(c) for c in cands[:6]]}
    if best is None:
        return {"found": False, "query": q, "candidates": []}
    person = best["_row"]
    everyone = await _people_rows(rd)
    names = _person_names(person, everyone)
    today = tenant_today()
    notes: list[str] = []

    user_id, why = await _access_user_id(ctx, person.email)
    assigned: dict[tuple[str, uuid.UUID], str] = {}
    if user_id is not None:
        for st, sid, role in (await ctx.session.execute(select(
                LineAssignment.subject_type, LineAssignment.subject_id,
                LineAssignment.assignment_role).where(
                LineAssignment.tenant_id == ctx.tenant_id, LineAssignment.user_id == user_id,
                LineAssignment.ended_at.is_(None), LineAssignment.deleted_at.is_(None)))).all():
            assigned[(st, sid)] = role
    elif why:
        notes.append(why)

    matched: set[str] = set()
    found: list[tuple[str, str, Any, str]] = []
    for subject, view, label in _LINE_KINDS:
        model = _SUBJECT_MODELS[subject]
        cols = [c for c in (getattr(model, "rm", None), getattr(model, "analyst", None)) if c is not None]
        ids = [sid for (st, sid) in assigned if st == subject]
        clauses = [func.lower(func.trim(c)).in_(names) for c in cols]
        if ids:
            clauses.append(model.id.in_(ids))
        rows = await rd.rows(model, view, view, or_(*clauses), limit=1000)
        if len(rows) >= 1000:
            notes.append(f"only the first 1000 {label} rows were read")
        for r in rows:
            roles = []
            for attr in ("rm", "analyst"):
                v = getattr(r, attr, None)
                if v and _norm(v) in names:
                    roles.append("RM" if attr == "rm" else "Analyst")
                    matched.add(v.strip())
            if (subject, r.id) in assigned:
                roles.append(assigned[(subject, r.id)])
            found.append((subject, label, r, " / ".join(dict.fromkeys(roles)) or "assigned"))

    companies = await rd.names_of_entities({getattr(r, "entity_id", None) for _, _, r, _ in found})
    lines = [_line_view(s, label, r, companies.get(str(getattr(r, "entity_id", "")))
                        or getattr(r, "company", None) or "", role, today)
             for s, label, r, role in found]
    # One company, one story: a deal row is shown only when none of its product lines
    # (where the work actually happens) is already on the list.
    with_lines = {ln["company"] for ln in lines if ln["kind"] not in ("Deal", "Lead")}
    lines = [ln for ln in lines if not (ln["kind"] == "Deal" and ln["company"] in with_lines)]
    live = [ln for ln in lines if ln["bucket"] in ("flight", "hold")]
    live.sort(key=lambda ln: (ln["kind"] == "Lead", -(ln["days_in_stage"] or 0)))
    done = [ln for ln in lines if ln["bucket"] == "done"]

    # ---- what waits on them --------------------------------------------------------
    waiting: list[dict[str, Any]] = []
    for ln in live:
        if ln["kind"] == "Lead" and ln.get("next_action_date") and ln["next_action_date"] < today.isoformat():
            waiting.append({"what": "overdue lead follow-up", "company": ln["company"],
                            "due": ln["next_action_date"], "detail": ln.get("next_action")})
    ews_names = names | ({_norm(person.email)} if person.email else set())
    for e in await rd.rows(EwsCase, "deals", "ews", func.lower(func.trim(EwsCase.assigned_to)).in_(ews_names),
                           EwsCase.status != "Closed", order=EwsCase.created_at.desc(), limit=25):
        nm = (await rd.names_of_entities({e.entity_id})).get(str(e.entity_id), "")
        waiting.append({"what": f"early-warning case ({e.severity})", "company": nm,
                        "since": _iso(e.created_at), "detail": e.title, "status": e.status})
    visible = [(s, r.id) for s, _label, r, _role in found]
    pending = await _pending_changes(rd, visible, requested_by=person.email) if person.email else []
    for c in pending:
        waiting.append({"what": "change awaiting approval", "detail":
                        f"{c['subject']} {c['field']}: {c['from'] or '—'} → {c['to']}",
                        "since": c["requested_on"]})

    # ---- what they did lately ------------------------------------------------------
    since_dt = datetime.now(UTC) - timedelta(days=days)
    inters = await rd.rows(Interaction, "deals" if rd.can("deals") else "leads", "interactions",
                           func.lower(func.trim(Interaction.performed_by)).in_(names),
                           Interaction.occurred_at >= since_dt,
                           order=Interaction.occurred_at.desc(), limit=25)
    inter_companies = await rd.names_of_entities({i.entity_id for i in inters})
    for i in inters:
        if i.performed_by:
            matched.add(i.performed_by.strip())
    activity = (await _audit_sentences(rd, since=since_dt, actor=person.email, limit=40)
                if person.email else [])
    if activity is None:
        rd.note_restricted("activity_log")

    by_kind: dict[str, int] = {}
    for ln in live:
        by_kind[ln["kind"]] = by_kind.get(ln["kind"], 0) + 1
    return {
        "person": {"name": person.full_name, "handle": person.name, "email": person.email,
                   "role": person.role, "reports_to": person.reports_to,
                   "inactive": person.inactive, "geography": person.geography,
                   "sectors": person.sectors},
        "matched_names": sorted(matched),
        "searched_names": sorted(names),
        # product_lines is the count the desk workload uses, so the two answers agree.
        "summary": {"live": len(live), "by_kind": by_kind, "done": len(done),
                    "product_lines": sum(1 for ln in live if ln["kind"] not in ("Deal", "Lead")),
                    "waiting_on_them": len(waiting),
                    "live_amount_cr": round(sum(ln["amount_cr"] or 0 for ln in live
                                                if ln["kind"] != "Lead"), 2)},
        "live": live[:80],
        "live_total": len(live),
        "recently_done": done[:10],
        "waiting_on_them": waiting[:40],
        "recent_interactions": [{
            "on": _iso(i.occurred_at), "type": i.interaction_type,
            "company": inter_companies.get(str(i.entity_id), ""),
            "summary": _clip(i.summary or i.notes, 220), "next_action": _clip(i.next_action, 160)}
            for i in inters],
        "recent_activity": activity or [],
        "days": days,
        "notes": notes,
        "restricted": rd.restricted,
        "as_of": today.isoformat(),
    }


# --------------------------------------------------------------------------------------
# The whole desk: pipeline, stuck lines, loans, early warnings, who carries what
# --------------------------------------------------------------------------------------
def _next_due(first: date | None, frequency: str | None, today: date) -> date | None:
    """The covenant's next due date on or after today (Monthly/Quarterly/Half-yearly/Annual)."""
    if first is None:
        return None
    step = {"monthly": 1, "quarterly": 3, "half-yearly": 6, "half yearly": 6,
            "semi-annual": 6, "annual": 12, "annually": 12, "yearly": 12}.get(_norm(frequency), 0)
    if step == 0:
        return first
    import calendar

    due = first
    n = 0
    while due < today and n < 1200:
        n += 1
        m0 = first.month - 1 + step * n
        y, m = first.year + m0 // 12, m0 % 12 + 1
        due = date(y, m, min(first.day, calendar.monthrange(y, m)[1]))
    return due


@router.get("/v1/assistant/portfolio",
            summary="The desk at a glance: pipeline by stage, stuck lines, loans, early warnings, workload")
async def assistant_portfolio(ctx: RequestContext = Depends(get_context),
                              owner: str | None = Query(default=None, max_length=200),
                              product: str | None = Query(default=None, max_length=40),
                              stuck_days: int = Query(default=_STUCK_DAYS, ge=1, le=720),
                              horizon_days: int = Query(default=30, ge=1, le=180)) -> dict[str, Any]:
    from app.authz.scope import _SUBJECT_MODELS
    from app.models import Lead
    from app.models.covenants import Covenant, EwsCase
    from app.models.lms import LoanAccount

    _need_user(ctx)
    rd = _Reader(ctx)
    today = tenant_today()
    owner_names: set[str] | None = None
    owner_label = None
    if owner:
        if not rd.can("employees"):
            raise ForbiddenError("Your role cannot filter by a colleague.")
        best, ambiguous = _pick(await _person_candidates(rd, owner))
        if ambiguous or best is None:
            return {"owner_unresolved": owner, "ambiguous": ambiguous,
                    "candidates": [_public(c) for c in (await _person_candidates(rd, owner))[:6]]}
        owner_names = _person_names(best["_row"], await _people_rows(rd))
        owner_label = best["name"]
    want = _norm(product)
    products = {"lending", "platform", "platform deal", "platform deals", "syndication", "syn",
                 "am", "asset", "asset monetisation", "assetmonetisation"}
    if want and want not in products:
        raise ValidationAppError("product must be lending, platform (syndication) or am.")
    kinds = [k for k in _LINE_KINDS[:3]
             if not want or want in _norm(k[2]) or want in _norm(k[0])
             or (want in ("platform", "syndication", "syn") and k[0] == "Syndication")
             or (want in ("am", "asset") and k[0] == "AssetMonetisation")]

    live: list[dict[str, Any]] = []
    capped: list[str] = []
    for subject, view, label in kinds:
        model = _SUBJECT_MODELS[subject]
        conds = []
        if owner_names is not None:
            conds.append(or_(func.lower(func.trim(model.rm)).in_(owner_names),
                             func.lower(func.trim(model.analyst)).in_(owner_names)))
        rows = await rd.rows(model, view, view, *conds, limit=5000)
        if len(rows) >= 5000:
            capped.append(label)
        names = await rd.names_of_entities({r.entity_id for r in rows})
        for r in rows:
            v = _line_view(subject, label, r, names.get(str(r.entity_id), ""), "", today)
            if v["bucket"] in ("flight", "hold"):
                v["rm"] = r.rm
                v["analyst"] = getattr(r, "analyst", None)
                live.append(v)

    pipeline: dict[str, dict[str, Any]] = {}
    for v in live:
        key = f"{v['kind']} · {v['stage'] or 'no stage'}"
        b = pipeline.setdefault(key, {"kind": v["kind"], "stage": v["stage"], "count": 0, "amount_cr": 0.0})
        b["count"] += 1
        b["amount_cr"] = round(b["amount_cr"] + (v["amount_cr"] or 0), 2)
    stuck = sorted([v for v in live if (v["days_in_stage"] or 0) >= stuck_days and v["bucket"] == "flight"],
                   key=lambda v: -(v["days_in_stage"] or 0))
    # Rows name people however they were typed ("Bhavana", "bhavana.s", "Bhavana Sridhar"):
    # fold each spelling onto the roster's full name so one colleague is one row.
    roster: dict[str, str] = {}
    if rd.can("employees"):
        everyone = await _people_rows(rd)
        for person in everyone:
            for n in _person_names(person, everyone):
                roster.setdefault(n, person.full_name or person.name)
    workload: dict[str, dict[str, Any]] = {}
    for v in live:
        for who in {roster.get(_norm(x), x.strip()) for x in (v.get("rm"), v.get("analyst"))
                    if x and x.strip()}:
            w = workload.setdefault(who, {"name": who, "lines": 0, "amount_cr": 0.0, "stuck": 0})
            w["lines"] += 1
            w["amount_cr"] = round(w["amount_cr"] + (v["amount_cr"] or 0), 2)
            if (v["days_in_stage"] or 0) >= stuck_days:
                w["stuck"] += 1

    # ---- loans: classification and overdue -------------------------------------------
    loans: dict[str, Any] = {"by_status": {}, "watch": []}
    if rd.can("lending"):
        lend_scope = await rd.rows(_SUBJECT_MODELS["Lending"], "lending", "lending", limit=5000)
        if owner_names is not None:
            lend_scope = [r for r in lend_scope
                          if _norm(r.rm) in owner_names or _norm(r.analyst) in owner_names]
        ids = {str(r.id): r for r in lend_scope}
        if ids:
            accts = (await ctx.session.execute(select(LoanAccount).where(
                LoanAccount.tenant_id == ctx.tenant_id, LoanAccount.deleted_at.is_(None),
                LoanAccount.closed_on.is_(None),
                LoanAccount.lending_id.in_(list(ids))))).scalars().all()
            names = await rd.names_of_entities({ids[a.lending_id].entity_id for a in accts})
            for a in accts:
                loans["by_status"][a.status] = loans["by_status"].get(a.status, 0) + 1
                if a.status != "Standard" or _norm(a.overdue_position) not in ("nil", "", "0", "regular"):
                    loans["watch"].append({"company": names.get(str(ids[a.lending_id].entity_id), a.borrower),
                                           "account_no": a.account_no, "status": a.status,
                                           "overdue_position": a.overdue_position,
                                           "amount": _num(a.amount)})
            loans["open_accounts"] = len(accts)
    else:
        rd.note_restricted("loan_book")

    # ---- early warnings and covenants --------------------------------------------------
    ews = await rd.rows(EwsCase, "deals", "ews", EwsCase.status != "Closed",
                        order=EwsCase.created_at.desc(), limit=1000)
    ews_names = await rd.names_of_entities({e.entity_id for e in ews})
    covs = await rd.rows(Covenant, "deals", "covenants", Covenant.is_active.is_(True), limit=2000)
    cov_names = await rd.names_of_entities({c.entity_id for c in covs})
    due_soon = []
    for c in covs:
        nd = _next_due(c.first_due_on, c.frequency, today)
        if nd is not None and today <= nd <= today + timedelta(days=horizon_days):
            due_soon.append({"company": cov_names.get(str(c.entity_id), ""), "covenant": c.name,
                             "due": nd.isoformat(), "frequency": c.frequency})
    due_soon.sort(key=lambda d: d["due"])

    # ---- leads with a follow-up date already gone ---------------------------------------
    lead_conds = [Lead.converted_deal_id.is_(None), Lead.status == "Active",
                  Lead.next_action_date < today]
    if owner_names is not None:
        lead_conds.append(func.lower(func.trim(Lead.rm)).in_(owner_names))
    overdue_leads = await rd.rows(Lead, "leads", "leads", *lead_conds,
                                  order=Lead.next_action_date.asc(), limit=2000)

    pending: list[dict[str, Any]] = []
    pending_count: int | None = None
    if rd.can("deals"):
        pending = await _pending_changes(rd, [], every=True)
        from app.models.users import ChangeRequest

        pending_count = (await ctx.session.execute(select(func.count()).select_from(ChangeRequest).where(
            ChangeRequest.tenant_id == ctx.tenant_id, ChangeRequest.deleted_at.is_(None),
            ChangeRequest.status == "Pending", _change_request_gate(rd)))).scalar_one()

    return {
        "as_of": today.isoformat(),
        "filters": {"owner": owner_label, "product": product, "stuck_days": stuck_days,
                    # Early warnings, covenants and approvals are the whole visible desk,
                    # never narrowed by owner/product — said, so they are not misattributed.
                    "not_narrowed": (["early_warnings", "covenants_due", "pending_changes"]
                                     if (owner_label or product) else [])},
        "live_lines": len(live),
        "pipeline": sorted(pipeline.values(), key=lambda b: (b["kind"], -b["count"])),
        "stuck": stuck[:30], "stuck_total": len(stuck),
        "workload": sorted(workload.values(), key=lambda w: -w["lines"])[:40],
        "workload_counts": "Lending, Platform-deal and AM lines in flight or on hold, as RM "
                           "or analyst; deals in screening and leads are not counted",
        "loans": loans,
        "early_warnings": {"open": len(ews), "by_severity": {
            s: sum(1 for e in ews if e.severity == s) for s in sorted({e.severity for e in ews})},
            "latest": [{"company": ews_names.get(str(e.entity_id), ""), "severity": e.severity,
                        "title": e.title, "status": e.status, "assigned_to": e.assigned_to,
                        "since": _iso(e.created_at)} for e in ews[:15]]},
        "covenants_due": due_soon[:30], "covenants_due_total": len(due_soon),
        "overdue_lead_followups": [{"company": ld.company, "rm": ld.rm,
                                    "due": _iso(ld.next_action_date),
                                    "next_action": _clip(ld.next_action, 160)} for ld in overdue_leads[:25]],
        "overdue_lead_followups_total": len(overdue_leads),
        "pending_changes": pending_count,
        "pending_changes_list": pending,
        "capped": capped + (["early_warnings"] if len(ews) >= 1000 else [])
        + (["overdue_lead_followups"] if len(overdue_leads) >= 2000 else []),
        "restricted": rd.restricted,
    }


# --------------------------------------------------------------------------------------
# Free text: what was said, written or noted — Postgres full-text search
# --------------------------------------------------------------------------------------
@router.get("/v1/assistant/notes",
            summary="Search notes, remarks, call summaries and early-warning write-ups (full text)")
async def assistant_notes(ctx: RequestContext = Depends(get_context),
                          q: str = Query(min_length=2, max_length=300),
                          company: str | None = Query(default=None, max_length=300),
                          days: int = Query(default=365, ge=1, le=3650),
                          limit: int = Query(default=20, ge=1, le=60)) -> dict[str, Any]:
    """Postgres full-text search (``websearch_to_tsquery``, ranked with ``ts_rank_cd``,
    snippets from ``ts_headline``) over every free-text field the desk writes. When the
    words do not stem (Hinglish, names, short forms) it falls back to a plain contains
    match, and says so."""
    from app.models import Interaction, Lead, LendingTracker, SyndicationTracker
    from app.models.covenants import EwsCase
    from app.models.trackers import SyndicationLender

    _need_user(ctx)
    rd = _Reader(ctx)
    eids: list[uuid.UUID] | None = None
    company_name: str | list[str] | None = None
    if company:
        cands = await _company_candidates(rd, company)
        best, ambiguous = _pick(cands)
        if ambiguous:
            # "Zeon" fits Zeon Electric and Zeon Charging: search all of them and let each
            # hit name its company, rather than return nothing.
            tied = [c for c in cands if c.get("entity_id")
                    and cands[0]["score"] - c["score"] < _CLEAR_LEAD][:5]
            if tied:
                eids = [uuid.UUID(c["entity_id"]) for c in tied]
                company_name = [c["name"] for c in tied]
        elif best is not None and best.get("entity_id"):
            eids = [uuid.UUID(best["entity_id"])]
            company_name = best["name"]
        if eids is None:
            return {"company_unresolved": company, "ambiguous": ambiguous, "hits": [],
                    "candidates": cands[:5]}
    since = datetime.now(UTC) - timedelta(days=days)
    tsq = func.websearch_to_tsquery("english", q)
    words = [w for w in re.findall(r"[\w']+", q.lower()) if len(w) > 2][:6]

    def text_of(*cols: Any) -> Any:
        return func.concat_ws(" · ", *[func.coalesce(cast(c, Text), "") for c in cols])

    sources = [
        # (label, model, view, text expr, date col, who col, entity col)
        ("interaction", Interaction, "deals" if rd.can("deals") else "leads",
         text_of(Interaction.summary, Interaction.notes, Interaction.outcome,
                 Interaction.next_action, Interaction.transcript),
         Interaction.occurred_at, Interaction.performed_by, Interaction.entity_id),
        ("lead note", Lead, "leads", text_of(Lead.company, Lead.notes, Lead.next_action),
         Lead.updated_at, Lead.rm, Lead.entity_id),
        ("lending remark", LendingTracker, "lending", text_of(LendingTracker.remarks),
         LendingTracker.updated_at, LendingTracker.rm, LendingTracker.entity_id),
        ("platform-deal remark", SyndicationTracker, "syndication",
         text_of(SyndicationTracker.remarks, SyndicationTracker.mandate_status),
         SyndicationTracker.updated_at, SyndicationTracker.rm, SyndicationTracker.entity_id),
        ("early warning", EwsCase, "deals",
         text_of(EwsCase.title, EwsCase.summary, EwsCase.investigation_note,
                 EwsCase.escalation_note, EwsCase.closure_note),
         EwsCase.created_at, EwsCase.assigned_to, EwsCase.entity_id),
    ]
    hits: list[dict[str, Any]] = []
    fallback = False
    match: Any
    rank: Any
    snippet: Any
    for attempt in ("fts", "contains"):
        for label, model, view, txt, when, who, ent_col in sources:
            if attempt == "fts":
                match = func.to_tsvector("english", txt).op("@@")(tsq)
                rank = func.ts_rank_cd(func.to_tsvector("english", txt), tsq)
                snippet = func.ts_headline("english", txt, tsq,
                                           "StartSel=«,StopSel=»,MaxWords=35,MinWords=12,MaxFragments=2")
            else:
                if not words:
                    continue
                match = or_(*[func.lower(txt).like(f"%{w}%") for w in words])
                rank = literal(0.01)
                snippet = func.left(txt, 300)
            conds = [match, when >= since]
            if eids is not None:
                conds.append(ent_col.in_(eids))
            from app.authz import Access

            acc = rd.access(view)
            if acc is Access.NONE:
                rd.note_restricted(label)
                continue
            stmt = select(model, rank.label("rank"), snippet.label("snip")).where(
                model.tenant_id == ctx.tenant_id, model.deleted_at.is_(None), *conds)
            if acc is Access.SCOPED:
                from app.authz.scope import _SUBJECT_MODELS, company_scoped_condition, list_condition

                scope = await rd.scope()
                subject = next((k for k, m in _SUBJECT_MODELS.items() if m is model), None)
                stmt = stmt.where(list_condition(scope, subject) if subject
                                  else company_scoped_condition(scope, model))
            for row, rk, snip in (await ctx.session.execute(
                    stmt.order_by(rank.desc()).limit(limit))).all():
                hits.append({"source": label, "entity_id": getattr(row, "entity_id", None),
                             "on": _iso(getattr(row, when.key)), "who": getattr(row, who.key),
                             "snippet": _clip(snip, 400), "rank": float(rk or 0)})
        if hits or attempt == "contains":
            fallback = attempt == "contains" and bool(hits)
            break
    # Syndication lenders' chase/reply notes ride their mandate's company.
    if rd.can("syndication"):
        txt = text_of(SyndicationLender.lender_name, SyndicationLender.last_chase_note,
                      SyndicationLender.last_reply_note, SyndicationLender.note)
        match = (func.to_tsvector("english", txt).op("@@")(tsq) if not fallback
                 else or_(literal(False), *[func.lower(txt).like(f"%{w}%") for w in words]))
        stmt = select(SyndicationLender, SyndicationTracker.entity_id, func.left(txt, 300)).join(
            SyndicationTracker, SyndicationTracker.id == SyndicationLender.syndication_id).where(
            SyndicationLender.tenant_id == ctx.tenant_id, SyndicationLender.deleted_at.is_(None),
            SyndicationLender.updated_at >= since, match)
        from app.authz import Access

        if rd.access("syndication") is Access.SCOPED:
            from app.authz.scope import list_condition

            stmt = stmt.where(list_condition(await rd.scope(), "Syndication"))
        if eids is not None:
            stmt = stmt.where(SyndicationTracker.entity_id.in_(eids))
        for lender, ent, snip in (await ctx.session.execute(stmt.limit(limit))).all():
            hits.append({"source": "lender note", "entity_id": ent, "on": _iso(lender.updated_at),
                         "who": lender.lender_name, "snippet": _clip(snip, 400), "rank": 0.05})

    names = await rd.names_of_entities({h["entity_id"] for h in hits})
    for h in hits:
        h["company"] = names.get(str(h.pop("entity_id")), "")
    # Best match first; among equals, the newest.
    hits.sort(key=lambda h: h["on"] or "", reverse=True)
    hits.sort(key=lambda h: -h["rank"])
    return {"query": q, "company": company_name,
            **({"several_companies": True} if isinstance(company_name, list) else {}),
            "matching": "contains" if fallback else "full-text",
            "hits": hits[:limit], "shown": min(limit, len(hits)),
            "note": f"best {limit} per source, then the best {limit} overall",
            "restricted": rd.restricted}


# --------------------------------------------------------------------------------------
# What happened: the Activity Log, filtered (Admin-only, like its screen)
# --------------------------------------------------------------------------------------
@router.get("/v1/assistant/activity",
            summary="Who did what lately — the Activity Log's sentences, filtered by person or company")
async def assistant_activity(ctx: RequestContext = Depends(get_context),
                             days: int = Query(default=7, ge=1, le=90),
                             person: str | None = Query(default=None, max_length=200),
                             company: str | None = Query(default=None, max_length=300),
                             limit: int = Query(default=60, ge=1, le=200)) -> dict[str, Any]:
    _need_user(ctx)
    rd = _Reader(ctx)
    if not rd.can("activity_log"):
        raise ForbiddenError("The activity log is Admin-only.")
    actor = None
    who = None
    if person:
        best, ambiguous = _pick(await _person_candidates(rd, person))
        if ambiguous or best is None:
            return {"person_unresolved": person, "ambiguous": ambiguous, "items": []}
        actor, who = best["email"], best["name"]
    since = datetime.now(UTC) - timedelta(days=days)
    items = await _audit_sentences(rd, since=since, actor=actor, limit=500 if company else limit) or []
    if company:
        cl = _norm(company)
        items = [i for i in items if cl in _norm(i["company"])][:limit]
    return {"days": days, "person": who, "company": company, "items": items,
            "count": len(items), "as_of": tenant_today().isoformat()}
