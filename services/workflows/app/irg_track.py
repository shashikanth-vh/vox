"""A living IRG: what each grade was built from, what has changed since, what is due.

The CAM is written once for a credit decision; the IRG is kept up to date as new data
arrives. So every finished IRG is stored in the Register with a MANIFEST of its inputs,
and Company 360 asks "what changed since the last grade?" — answered here, in plain
code with no model call:

* ``manifest`` — the files (id, kind, checksum), the records (keyed by when they were
  made), the news (headline, colour), the lines' stages, the open early warnings;
* ``changes`` — today's manifest against the last grade's, each change named in the
  desk's words, tagged with the rubric pillar it bears on, and MATERIAL when it can
  move the grade (a new audited set, a RED headline, a line sanctioned…);
* ``expected`` — data that should have arrived by now (the last year's audited accounts
  after 30 Sep, a bank statement in the last 90 days, a bureau report in the last 180).

Who starts a regrade does not change: a person, one company per click. This only says
when one is due and why.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from typing import Any

PILLARS = {"A": "Financial strength", "B": "Credit & banking conduct", "C": "Market validation",
           "D": "Reputation", "E": "Documentation & transparency",
           "F": "Engagement & process health", "G": "Industry"}

# A file's kind (risk_grade.kind_of) → the pillar it bears on.
_KIND_PILLAR = {
    "financial statements": "A", "CMA / projections": "A", "net worth statement": "A",
    "income tax return": "B", "bank statement": "B", "bank statement analysis": "B",
    "GST return": "B", "credit bureau report": "B", "sanction letter": "B", "debt profile": "B",
    "term sheet": "B", "order / PO": "C", "debtor / creditor ageing": "C", "company profile": "C",
    "legal / litigation report": "D", "KYC": "E", "constitution / registration": "E",
    "management profile": "E"}
# Kinds whose arrival or replacement can move the grade.
_MATERIAL_KINDS = {"financial statements", "income tax return", "bank statement",
                   "bank statement analysis", "GST return", "credit bureau report",
                   "legal / litigation report", "CMA / projections", "debt profile",
                   "sanction letter", "net worth statement"}
# Stages whose arrival changes the exposure or the story.
_MATERIAL_STAGES = {"sanctioned", "disbursed", "on hold", "dropped", "rejected", "closed lost",
                    "npa", "written off", "closed"}
_RECORD_PILLAR = {"interactions": "F", "intelligence": "D", "financials": "A", "monitoring": "B"}
_RECORD_STAMP = {"interactions": "occurred_at", "intelligence": "observed_at",
                 "financials": "period_end", "monitoring": "due_date"}
_NEWS_MATERIAL = {"RED": "a RED headline", "AMBER": "an AMBER headline"}


def _key(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, default=str, sort_keys=True).encode()).hexdigest()[:16]


def _date(v: Any) -> date | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(str(v)[:10])
        except ValueError:
            return None


def manifest(*, panorama: dict[str, Any], rows: list[dict[str, Any]],
             records: dict[str, list[dict[str, Any]]], news: list[dict[str, Any]],
             dossier: str = "", kind_of: Any = None) -> dict[str, Any]:
    """What a grade is built from, small enough to keep with every version."""
    docs = []
    for d in rows or []:
        name = str(d.get("original_filename") or d.get("title") or d.get("id"))
        kind = kind_of(name, str(d.get("section") or "")) if kind_of else None
        docs.append({"id": str(d.get("id")), "name": name, "kind": kind,
                     "section": d.get("section"), "status": d.get("status"),
                     "checksum": str(d.get("checksum") or d.get("size_bytes") or ""),
                     "on": str(d.get("created_at") or d.get("updated_at") or "")[:10]})
    recs: dict[str, list[dict[str, Any]]] = {}
    for kind, items in (records or {}).items():
        stamp = _RECORD_STAMP.get(kind, "created_at")
        out = []
        for r in items or []:
            if not isinstance(r, dict):
                continue
            ident = _key(kind, r.get("created_at"), r.get(stamp), r.get("record_type"),
                         r.get("intel_type"), r.get("statement_type"), r.get("interaction_type"))
            body = {k: v for k, v in r.items() if k not in ("updated_at", "version")}
            out.append({"key": ident, "body": _key(body), "on": str(r.get(stamp) or "")[:10],
                        "what": str(r.get("title") or r.get("covenant_name") or r.get("summary")
                                    or r.get("statement_type") or r.get("record_type")
                                    or r.get("interaction_type") or kind)[:160],
                        "signal": r.get("signal"), "breached": r.get("breached"),
                        "status": r.get("status")})
        recs[kind] = out
    lines = []
    for kind, key, state in (("Lending", "lending", "stage"), ("Platform deal", "syndication", "status"),
                             ("Asset monetisation", "asset_monetisation", "status"),
                             ("Deal", "deals", "stage")):
        for ln in panorama.get(key) or []:
            if isinstance(ln, dict):
                lines.append({"kind": kind,
                              "ref": str(ln.get("tracker_no") or ln.get("deal_no") or ln.get("code")
                                         or ln.get("id") or ""),
                              "stage": ln.get(state), "pending_with": ln.get("pending_with"),
                              "amount_cr": ln.get("amount_cr")})
    post = panorama.get("post_disbursement") or {}
    ews = [{"title": e.get("title"), "severity": e.get("severity"), "status": e.get("status")}
           for e in post.get("ews") or [] if isinstance(e, dict)
           and str(e.get("status") or "").lower() not in ("closed", "resolved")]
    return {"documents": docs, "records": recs, "lines": lines, "ews": ews,
            "news": [{"headline": n.get("headline"), "severity": n.get("severity"),
                      "when": n.get("when")} for n in news or []],
            "dossier": dossier}


def _change(what: str, pillar: str, material: bool, why: str = "", kind: str = "") -> dict[str, Any]:
    return {"what": what, "pillar": pillar, "pillar_name": PILLARS.get(pillar, pillar),
            "material": material, "why": why, "kind": kind}


def changes(old: dict[str, Any], new: dict[str, Any]) -> list[dict[str, Any]]:
    """Today's inputs against the last grade's, material first."""
    out: list[dict[str, Any]] = []
    # Files ------------------------------------------------------------------------
    before = {d["id"]: d for d in old.get("documents") or []}
    now = {d["id"]: d for d in new.get("documents") or []}
    for i, d in now.items():
        kind = d.get("kind")
        label = f"{d['name']}" + (f" ({kind})" if kind else "")
        pillar = _KIND_PILLAR.get(kind or "", "E")
        material = kind in _MATERIAL_KINDS
        if i not in before:
            out.append(_change(f"File added: {label}", pillar, material,
                               f"a new {kind} can move the grade" if material else "", "document"))
        elif before[i].get("checksum") != d.get("checksum"):
            out.append(_change(f"File replaced: {label}", pillar, material,
                               f"the {kind} the grade read has changed" if material else "", "document"))
    for i, d in before.items():
        if i not in now:
            kind = d.get("kind")
            material = kind in _MATERIAL_KINDS
            out.append(_change(f"File no longer on record: {d['name']}" + (f" ({kind})" if kind else ""),
                               _KIND_PILLAR.get(kind or "", "E"), material,
                               "the grade relied on it" if material else "", "document"))
    # News -------------------------------------------------------------------------
    seen = {str(n.get("headline") or "").lower() for n in old.get("news") or []}
    for n in new.get("news") or []:
        head = str(n.get("headline") or "")
        if head and head.lower() not in seen:
            sev = str(n.get("severity") or "").upper()
            out.append(_change(f"News{' (' + sev + ')' if sev else ''}: {head}", "D",
                               sev in _NEWS_MATERIAL, _NEWS_MATERIAL.get(sev, ""), "news"))
    # Lines ------------------------------------------------------------------------
    lines_before = {(ln["kind"], ln["ref"]): ln for ln in old.get("lines") or []}
    for ln in new.get("lines") or []:
        prev = lines_before.get((ln["kind"], ln["ref"]))
        ref = f" {ln['ref']}" if ln.get("ref") else ""
        stage = str(ln.get("stage") or "")
        if prev is None:
            out.append(_change(f"New {ln['kind']} line{ref} at {stage or 'no stage'}", "F", True,
                               "a new line changes the exposure", "line"))
        elif str(prev.get("stage") or "") != stage:
            material = stage.lower() in _MATERIAL_STAGES
            out.append(_change(f"{ln['kind']}{ref}: {prev.get('stage') or '—'} → {stage or '—'}", "F",
                               material, f"moved to {stage}" if material else "", "line"))
    # Early warnings ---------------------------------------------------------------
    ews_before = {str(e.get("title")) for e in old.get("ews") or []}
    for e in new.get("ews") or []:
        if str(e.get("title")) not in ews_before:
            out.append(_change(f"Early warning opened: {e.get('title')}"
                               + (f" ({e.get('severity')})" if e.get("severity") else ""), "B", True,
                               "an open early-warning case", "ews"))
    for t in ews_before - {str(e.get("title")) for e in new.get("ews") or []}:
        out.append(_change(f"Early warning closed: {t}", "B", False, "", "ews"))
    # Records ----------------------------------------------------------------------
    for kind, items in (new.get("records") or {}).items():
        prev = {r["key"]: r for r in (old.get("records") or {}).get(kind) or []}
        added = [r for r in items if r["key"] not in prev]
        edited = [r for r in items if r["key"] in prev and prev[r["key"]]["body"] != r["body"]]
        pillar = _RECORD_PILLAR.get(kind, "F")
        if kind == "interactions":
            if added:
                out.append(_change(f"{len(added)} new interaction(s) logged", pillar, False, "", "record"))
            continue
        for r in added + edited:
            verb = "New" if r in added else "Updated"
            if kind == "monitoring":
                material = bool(r.get("breached")) or str(r.get("status") or "").lower() in (
                    "overdue", "breached", "missed")
                why = "a covenant breached or missed" if material else ""
            elif kind == "intelligence":
                material = str(r.get("signal") or "").lower() in ("negative", "red", "amber", "bad", "ugly")
                why = "a negative signal" if material else ""
            else:  # financials
                material, why = True, "new figures for the financial pillar"
            out.append(_change(f"{verb} {kind[:-1] if kind.endswith('s') else kind} record: {r['what']}",
                               pillar, material, why, "record"))
    if (old.get("dossier") or "") != (new.get("dossier") or "") and new.get("dossier"):
        out.append(_change("Digital-presence research updated", "D", False, "", "record"))
    out.sort(key=lambda c: (not c["material"], c["pillar"]))
    return out


# ---- data expected as time passes ---------------------------------------------------
_YEAR = re.compile(r"(?<!\d)(20\d\d)(?!\d)")
_SHORT = re.compile(r"(?:'|-|fy\s?)(\d\d)(?!\d)", re.I)


def _years(name: str) -> list[int]:
    return [int(y) for y in _YEAR.findall(name)] + [2000 + int(y) for y in _SHORT.findall(name)]


def expected(new: dict[str, Any], today: date) -> list[dict[str, Any]]:
    """Data that should be on file by now and is not — to ask the client for, and a
    reason the grade may be out of date. Judged from the files' names and filing dates."""
    docs = new.get("documents") or []
    out: list[dict[str, Any]] = []
    # Audited accounts: FY ending 31 Mar Y are due by 30 Sep Y.
    fy_end = today.year if today >= date(today.year, 9, 30) else today.year - 1
    fin = [d for d in docs if d.get("kind") == "financial statements"]
    latest = max((y for d in fin for y in _years(d["name"])), default=None)
    if fin and (latest is None or latest < fy_end):
        out.append({"what": f"Financial statements for FY{fy_end - 1}-{fy_end % 100:02d}",
                    "pillar": "A", "pillar_name": PILLARS["A"],
                    "why": f"due by 30 Sep {fy_end}; the newest on file is "
                           + (f"for {latest}" if latest else "undated by name")})
    elif not fin:
        out.append({"what": "Financial statements", "pillar": "A", "pillar_name": PILLARS["A"],
                    "why": "none on file"})

    def newest(kinds: set[str]) -> date | None:
        return max((d0 for d in docs if d.get("kind") in kinds and (d0 := _date(d.get("on")))),
                   default=None)

    for kinds, label, days, pillar in (({"bank statement", "bank statement analysis"}, "A recent bank statement", 90, "B"),
                                       ({"credit bureau report"}, "A fresh credit-bureau report", 180, "B"),
                                       ({"GST return"}, "Recent GST returns", 120, "B")):
        last = newest(kinds)
        if last is None:
            if kinds != {"GST return"}:            # GST is not asked of every borrower
                out.append({"what": label, "pillar": pillar, "pillar_name": PILLARS[pillar],
                            "why": "none on file"})
        elif (today - last).days > days:
            out.append({"what": label, "pillar": pillar, "pillar_name": PILLARS[pillar],
                        "why": f"the newest was filed {last.strftime('%d %b %Y')}, "
                               f"{(today - last).days} days ago (expected every {days})"})
    return out


def summary(last: dict[str, Any] | None, new: dict[str, Any], today: date) -> dict[str, Any]:
    """The answer Company 360 shows: the last grade, its age, what changed, what is due."""
    due = expected(new, today)
    if last is None:
        return {"last": None, "age_days": None, "changes": [], "material": 0,
                "regrade_due": True, "why_due": "No IRG on record for this company yet.",
                "expected": due}
    found = changes(last.get("manifest") or {}, new)
    material = [c for c in found if c["material"]]
    made = _date(last.get("created_at"))
    return {"last": {k: last.get(k) for k in ("id", "version_no", "rating", "score", "confidence_pct",
                                              "created_at", "created_by")},
            "age_days": (today - made).days if made else None,
            "changes": found, "material": len(material),
            "regrade_due": bool(material),
            "why_due": ("; ".join(sorted({c["pillar_name"] for c in material}))
                        + f" — {len(material)} material change(s) since the last grade") if material else "",
            "expected": due}
