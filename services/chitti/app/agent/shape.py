"""What code decides so the model does not have to.

With reasoning off (₹0.39 for the ten desk questions instead of ₹1.44, first words in
under 2 s instead of 8–18 s) sarvam-105b still phrases well but stops working things out:
it skipped the second read after a name lookup ("What's happening with Bhavna?" answered
from the lookup alone), and filled a missing "pending with" with a plausible guess. So the
judgement moves here, where it is deterministic and free:

* ``follow_ups`` — the read a result plainly calls for next (a name that is a colleague's
  → their workload; a lookup with one clear company → its record), run by the loop
  itself, still AS the caller through the same Register tools;
* ``shape`` — a ``headline`` in the desk's words with every count labelled, and
  "not recorded" where the Register holds no value for who has the ball, so an empty field
  is visibly empty instead of silently absent;
* ``hard_turn`` — when a turn needs real reasoning (an ambiguous name, a follow-up that
  says "those", a "why"), so reasoning can be paid for only there.
"""

from __future__ import annotations

import re
from typing import Any

# Fields whose absence the desk must see: who holds the ball and who owns the line.
_SAY_MISSING = ("pending_with", "rm", "analyst")
_NOT_RECORDED = "not recorded"


def mark_missing(value: Any) -> Any:
    """A copy with "not recorded" where a line has no pending-with / RM / analyst."""
    if isinstance(value, dict):
        out = {k: mark_missing(v) for k, v in value.items()}
        # Only on a line (it has a stage or status), never on an arbitrary dict.
        if "stage" in value or "status" in value:
            for k in _SAY_MISSING:
                if k in value and value[k] in (None, ""):
                    out[k] = _NOT_RECORDED
        return out
    if isinstance(value, list):
        return [mark_missing(v) for v in value]
    return value


def _n(v: Any) -> str:
    return f"{v:g}" if isinstance(v, float) else str(v)


def headline(name: str, r: dict[str, Any]) -> str | None:
    """One sentence with the counts already labelled, so the model copies rather than
    infers what a number means (product lines vs deals vs leads)."""
    if name == "person_workload" and r.get("person") and r.get("summary"):
        s = r["summary"]
        kinds = s.get("by_kind") or {}
        # Amounts per product, added here: with reasoning off the model summed eight
        # lending lines of ₹10.5 Cr to "₹11.5 Cr".
        amounts: dict[str, float] = {}
        for ln in r.get("live") or []:
            if isinstance(ln, dict) and isinstance(ln.get("amount_cr"), int | float):
                amounts[str(ln.get("kind"))] = amounts.get(str(ln.get("kind")), 0.0) + ln["amount_cr"]
        clipped = int(r.get("live_total") or 0) > len(r.get("live") or [])
        products = ", ".join(
            f"{k} {kinds[k]}"
            + (f" worth ₹{_n(round(amounts[k], 2))} Cr" if amounts.get(k) and not clipped else "")
            for k in ("Lending", "Platform deal", "Asset monetisation") if kinds.get(k))
        head = (f"{r['person'].get('name')}: {s.get('product_lines', 0)} product lines"
                f"{' (' + products + ')' if products else ''} — the count the desk workload uses. "
                f"Separately {kinds.get('Deal', 0)} deals in the funnel and {kinds.get('Lead', 0)} leads. "
                f"{s.get('done', 0)} done lately; {s.get('waiting_on_them', 0)} item(s) waiting on them")
        if s.get("live_amount_cr"):
            head += f"; ₹{_n(s['live_amount_cr'])} Cr live (leads not counted)"
        return head + "."
    if name == "portfolio" and "live_lines" in r:
        f = r.get("filters") or {}
        scope = " for " + " / ".join(str(x) for x in (f.get("owner"), f.get("product")) if x) \
            if (f.get("owner") or f.get("product")) else " on the desk"
        ews = (r.get("early_warnings") or {}).get("open", 0)
        return (f"{r['live_lines']} live product lines{scope} (Lending, Platform deals, AM; deals in "
                f"screening and leads are not counted); {r.get('stuck_total', 0)} of them stuck "
                f"{f.get('stuck_days', 45)}+ days in one stage; {ews} open early warning(s); "
                f"{r.get('overdue_lead_followups_total', 0)} overdue lead follow-up(s). "
                f"Workload 'lines' per person count the same product lines.")
    if name == "company_status" and r.get("anchor"):
        owners = ", ".join(map(str, r.get("owners") or [])) or _NOT_RECORDED
        lines = [f"Lending ₹{_n(x.get('amount_cr') or 0)} Cr at {x.get('stage')}, pending with "
                 f"{x.get('pending_with') or _NOT_RECORDED}" for x in r.get("lending") or []]
        lines += [f"Platform deal ₹{_n(x.get('amount_cr') or 0)} Cr at {x.get('status')}"
                  for x in r.get("syndication") or []]
        return (f"{r['anchor'].get('name')}: handled by {owners}. "
                + ("; ".join(lines) + "." if lines else "No product line recorded."))
    return None


def _actor(who: Any) -> Any:
    """A service account as the desk knows it ("svc_pulse" → "PULSE (automated)")."""
    if isinstance(who, str) and who.startswith("svc_"):
        return who[4:].upper() + " (automated)"
    return who


def shape(name: str, result: Any) -> Any:
    """The result the model reads: headline first, missing owners named, nothing the
    model would echo as a field name or a service account."""
    if not isinstance(result, dict):
        return result
    marked = mark_missing(result)
    person = (marked.get("person") or {}).get("name") if isinstance(marked.get("person"), dict) else None
    if marked.get("matched_names") and set(marked["matched_names"]) <= {person}:
        marked.pop("matched_names")  # only the name itself: nothing to say, and it was echoed raw
    if name == "recent_activity":
        marked["items"] = [{**i, "who": _actor(i.get("who"))} if isinstance(i, dict) else i
                           for i in marked.get("items") or []]
    head = headline(name, result)
    return {"headline": head, **marked} if head else marked


# ---- reads the result calls for -----------------------------------------------------
_CLEAR = 0.8
_LEAD = 0.15


def follow_ups(name: str, args: dict[str, Any], ok: bool, r: Any) -> list[tuple[str, dict[str, Any]]]:
    """The next read a result makes obvious. Never more than one, never a guess: a
    colleague only when the Register itself says the name is one, a company only when
    one match leads clearly and no colleague fits."""
    if not ok or not isinstance(r, dict) or r.get("ambiguous"):
        return []
    person = r.get("looks_like_person") if name == "company_status" else \
        r.get("likely_person") if name == "find" else None
    if isinstance(person, dict) and (person.get("email") or person.get("name")):
        return [("person_workload", {"person": person.get("email") or person.get("name")})]
    if name == "find":
        comps = sorted(r.get("companies") or [], key=lambda c: -float(c.get("score") or 0))
        people = r.get("people") or []
        if comps and float(comps[0].get("score") or 0) >= _CLEAR and (
                len(comps) == 1 or float(comps[0]["score"]) - float(comps[1].get("score") or 0) >= _LEAD) \
                and not any(float(p.get("score") or 0) >= 0.6 for p in people):
            return [("company_status", {"company": comps[0].get("name")})]
    return []


# ---- when a turn deserves reasoning -------------------------------------------------
_BACK_REFERENCE = re.compile(
    r"\b(those|these|them|that one|the same|her|his|their|it|which of|unke|uske|inme|unme)\b", re.I)
_WHY = re.compile(r"\b(why|compare|versus|vs\.?|difference|explain|kyun|kyon)\b", re.I)


def hard_question(question: str, has_history: bool) -> bool:
    return bool(_WHY.search(question) or (has_history and _BACK_REFERENCE.search(question)))


def hard_results(outcomes: list[Any]) -> bool:
    """Results that need judgement to write up: several matches, a name that turned out
    to be someone else, a failed read, or two separate companies to weigh."""
    companies = 0
    for o in outcomes:
        r = o.result if isinstance(o.result, dict) else {}
        if not o.ok or r.get("ambiguous") or r.get("looks_like_person") or r.get("found") is False:
            return True
        if o.name == "company_status":
            companies += 1
    return companies >= 2
