"""The brief of a company's interactions: what it covers, what is owed, what was written.

The Register does not write the brief — PULSE does, with Sarvam (``app.api.briefs``). Here:
which entries make up a company's log, what kind each is, the facts that need no model
(how many, of what kind, over what dates), and the row that holds the brief.
"""

from __future__ import annotations

import re
import uuid
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.briefs import InteractionBrief
from app.models.interactions import Interaction

MAX_ENTRIES = 1500          # a brief reads this many of a company's entries, the newest
STUCK_AFTER_S = 600         # asked this long ago and nothing written: say so on the screen

KIND_LABEL = {"email": "E-mail", "vox": "VOCX conversation", "call": "Phone call", "meeting": "Meeting",
              "message": "Message", "note": "Note"}

# "None stated; data already shared", "N/A", "No further action" — a next step that says
# there is none (staging, Dec 2026: such entries counted among those "with a next step").
_NO_STEP = re.compile(r"^\W*(none|nil|n\.?/?a\.?|not applicable|no (next|further|follow[- ]?up) "
                      r"(step|steps|action|actions)|nothing( further)?( required| needed| pending)?)\b", re.I)
_ISO = re.compile(r"20\d\d-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])")


def next_step(text: Any) -> str:
    """The entry's next step, or "" when it has none or says it has none."""
    said = " ".join(str(text or "").split())
    return "" if _NO_STEP.match(said) else said


def kind_of(t: Any) -> str:
    """One of KIND_LABEL's keys, from the entry's type and where it came from."""
    typ, src = (t.interaction_type or "").lower(), (t.source or "").lower()
    if "vox" in typ or src == "vox":
        return "vox"
    if "mail" in typ or "correspondence" in typ or src == "email":
        return "email"
    if any(w in typ for w in ("meeting", "visit", "presentation", "negotiation", "committee", "review")):
        return "meeting"
    if "whatsapp" in typ or "text" in typ or "message" in typ:
        return "message"
    if "phone" in typ or "call" in typ:
        return "call"
    return "note"


async def entries(session: AsyncSession, tenant_id: uuid.UUID, entity_id: uuid.UUID, *,
                  limit: int = MAX_ENTRIES) -> list[Interaction]:
    """The company's log, newest first — the rows its timeline shows."""
    return list((await session.execute(
        select(Interaction).where(Interaction.tenant_id == tenant_id, Interaction.entity_id == entity_id,
                                  Interaction.deleted_at.is_(None))
        .order_by(Interaction.occurred_at.desc(), Interaction.id.desc()).limit(limit))).scalars().all())


async def log_state(session: AsyncSession, tenant_id: uuid.UUID,
                    entity_id: uuid.UUID) -> tuple[int, str]:
    """How many entries the company has and the fingerprint of the log as it stands: a
    new entry, an edited one and a removed one each change it."""
    n, last = (await session.execute(
        select(func.count(Interaction.id), func.max(Interaction.updated_at))
        .where(Interaction.tenant_id == tenant_id, Interaction.entity_id == entity_id,
               Interaction.deleted_at.is_(None)))).one()
    return int(n or 0), f"{int(n or 0)}:{last.strftime('%Y%m%dT%H%M%S%f') if last else '-'}"


def facts(rows: list[Interaction]) -> dict[str, Any]:
    """What can be said of the log without a model."""
    kinds = Counter(kind_of(t) for t in rows)
    ways = Counter((t.direction or "").lower() for t in rows)
    return {
        "total": len(rows),
        "first": rows[-1].occurred_at.isoformat() if rows else None,
        "last": rows[0].occurred_at.isoformat() if rows else None,
        "kinds": [{"kind": k, "label": KIND_LABEL[k], "count": kinds[k]} for k in KIND_LABEL if kinds[k]],
        "inbound": ways["inbound"], "outbound": ways["outbound"],
        "open": sum(1 for t in rows if next_step(t.next_action)),
    }


def _short(text: Any, n: int) -> str:
    return " ".join(str(text or "").split())[:n]


def line(t: Interaction) -> dict[str, Any]:
    """One entry as PULSE's writer reads it: who, when, what was said and agreed."""
    intel = t.key_intel if isinstance(t.key_intel, dict) else {}

    def some(key: str) -> list[str]:
        v = intel.get(key) or []
        return [_short(x, 200) for x in (v if isinstance(v, list) else [v]) if _short(x, 200)][:6]

    out: dict[str, Any] = {
        "at": t.occurred_at.date().isoformat(), "kind": KIND_LABEL[kind_of(t)],
        "direction": t.direction or None, "with": _short(t.contact_name or t.lender_name, 120) or None,
        "by": _short(t.performed_by, 80) or None, "summary": _short(t.summary or t.notes, 400),
        "decisions": some("decisions"), "amounts": some("amounts"),
        "next": _short(next_step(t.next_action), 300) or None,
    }
    signal = str(intel.get("signal") or "").upper()
    if signal in ("RED", "AMBER"):
        out["signal"] = f"{signal}: {_short(intel.get('signal_reason'), 200)}".rstrip(": ")
    return {k: v for k, v in out.items() if v}


STAGES = ("Disbursed", "Sanctioned", "Term sheet", "In discussion", "Stalled", "Declined")


def clean(brief: Any) -> dict[str, Any] | None:
    """The writer's answer cut to the shape the screen shows; None when it says nothing.
    ``parties`` may carry a ``stage`` (one of STAGES) and, from release 435, when the party
    was first and last heard of (``since``, ``as_of``); an open step is ``{"what", "who",
    "by", "since"}`` — a plain sentence, as briefs before release 430 had, becomes its
    ``what``; ``timeline`` is ``[{"at", "what"}]``. A date field holds a whole date
    (2026-12-29) or is left out."""
    if not isinstance(brief, dict):
        return None
    text = " ".join(str(brief.get("brief") or "").split())[:2400]
    if not text:
        return None
    stage = {x.lower(): x for x in STAGES}

    def dates(src: dict[str, Any], *keys: str) -> dict[str, str]:
        return {k: str(src[k]) for k in keys if isinstance(src.get(k), str) and _ISO.fullmatch(src[k])}

    parties = []
    for p in brief.get("parties") or []:
        if isinstance(p, dict) and _short(p.get("party"), 80) and _short(p.get("status"), 400):
            row = {"party": _short(p.get("party"), 80), "status": _short(p.get("status"), 400)}
            said = stage.get(_short(p.get("stage"), 40).lower())
            parties.append({**row, **({"stage": said} if said else {}), **dates(p, "since", "as_of")})

    def strings(key: str, most: int) -> list[str]:
        v = brief.get(key) or []
        return [_short(x, 300) for x in (v if isinstance(v, list) else [v]) if _short(x, 300)][:most]

    steps = []
    v = brief.get("open") or []
    for x in (v if isinstance(v, list) else [v]):
        if isinstance(x, dict):
            step = {"what": _short(x.get("what"), 300), "who": _short(x.get("who"), 80),
                    "by": _short(x.get("by"), 40), **dates(x, "since")}
        else:
            step = {"what": _short(x, 300)}
        if step["what"]:
            steps.append({k: val for k, val in step.items() if val})
    events = []
    for x in brief.get("timeline") or []:
        if isinstance(x, dict) and _short(x.get("what"), 300) and _short(x.get("at"), 24):
            events.append({"at": _short(x.get("at"), 24), "what": _short(x.get("what"), 300)})
    return {"brief": text, "parties": parties[:24], "open": steps[:10], "watch": strings("watch", 8),
            "timeline": events[:12]}


async def stored(session: AsyncSession, tenant_id: uuid.UUID,
                 entity_id: uuid.UUID) -> InteractionBrief | None:
    return (await session.execute(select(InteractionBrief).where(
        InteractionBrief.tenant_id == tenant_id, InteractionBrief.entity_id == entity_id,
        InteractionBrief.deleted_at.is_(None)))).scalar_one_or_none()


def state(row: InteractionBrief | None, total: int, fingerprint: str) -> dict[str, Any]:
    """What the screen shows above the log."""
    has = row is not None and bool(row.brief)
    now = datetime.now(UTC)
    wanted = row.wanted_at if row is not None else None
    return {
        "brief": row.brief if row is not None and has else None,
        "written_at": row.written_at.isoformat() if row is not None and has and row.written_at else None,
        "engine": row.engine if row is not None and has else None,
        "covers": int(row.covers or 0) if row is not None and has else 0,
        "total": total,
        # entries added since (an edit changes the fingerprint without adding one)
        "new_since": max(0, total - int(row.covers or 0)) if row is not None and has else total,
        "stale": bool(total) and (not has or (row is not None and row.fingerprint != fingerprint)),
        "writing": wanted is not None,
        "stuck": wanted is not None and (now - wanted).total_seconds() > STUCK_AFTER_S,
        "error": row.error if row is not None else None,
    }


async def want(session: AsyncSession, tenant_id: uuid.UUID, entity_id: uuid.UUID, actor: str) -> None:
    """Ask for the brief to be written (again). Asking twice keeps the first place in the
    queue; asking again after a failure clears it."""
    now = datetime.now(UTC)
    stmt = pg_insert(InteractionBrief).values(
        tenant_id=tenant_id, entity_id=entity_id, covers=0, wanted_at=now, wanted_by=actor[:120],
        created_by=actor[:120], updated_by=actor[:120])
    await session.execute(stmt.on_conflict_do_update(
        constraint="uq_interaction_briefs_entity",
        set_={"wanted_at": func.coalesce(InteractionBrief.wanted_at, now), "wanted_by": actor[:120],
              "error": None, "deleted_at": None, "updated_at": now}))


async def done(session: AsyncSession, tenant_id: uuid.UUID, entity_id: uuid.UUID, *,
               brief: dict[str, Any] | None, error: str | None, covers: int, fingerprint: str,
               engine: str | None) -> bool:
    """Keep what the writer sent. A failure keeps the brief there was and says why."""
    now = datetime.now(UTC)
    vals: dict[str, Any] = {"wanted_at": None, "error": (error or None) and str(error)[:600],
                            "updated_at": now, "updated_by": "pulse"}
    if brief is not None:
        vals.update(brief=brief, covers=covers, fingerprint=fingerprint[:80], written_at=now,
                    engine=(engine or "")[:80] or None, error=None)
    r = await session.execute(update(InteractionBrief).where(
        InteractionBrief.tenant_id == tenant_id, InteractionBrief.entity_id == entity_id).values(**vals))
    return bool(r.rowcount)
