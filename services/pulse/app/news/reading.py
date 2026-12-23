"""The search agents as the desk's readers: every story PULSE filed unread gets read.

WHY. The rules grade a story from its headline. The paid analyst (``analyst.py``) reads
adverse stories before they are filed — and only while it has credit. Everything else
reaches the screen unread: wins graded by a word list, a namesake that is a Nasdaq
chip maker, a margin squeeze headlined "Q2 results". Scored against the desk's own
event list, the stories PULSE had on file but had wrong were exactly these: filed on
the headline, never read.

So the agents that already search the book each night (Claude, the Grok Bot) also take
a reading queue: the stories filed unread in the last few days, adverse first. They open
each one and return the analyst's verdict, in the analyst's words. PULSE applies it to
the Register row as the analyst's reading would have been: re-graded, or set aside as a
namesake or a repeat of an event the desk already has — dismissed with the reason, never
deleted, so a person can restore it.

Each story is leased to one agent for a while, so two runs never read the same one; a
reading that could not be written is offered again.
"""

from __future__ import annotations

import time
from typing import Any

from app.news import analyst as ana

# Stories per ask and the window looked back over.
READ_MAX = 25
READ_DAYS = 7
READ_DAYS_MAX = 30
# A story handed out and not answered comes back after this.
READ_LEASE_S = 2 * 3600
# Stories read, remembered so they are not handed out again.
READ_KEPT = 20000
# The snippet sent with a story: enough to tell who it is about.
SNIPPET_MAX = 600

READING = """READING — the stories PULSE filed that no one has read yet. The radar graded
them from the headline alone; you read them. Ask for them (the reading queue), and for
EACH story: open it (the url; if it will not open, search its headline), decide by the
rules above who it is about and what it means for the lender, and return the full
verdict with the story's id ("story"). A namesake or routine noise is bucket REJECT with
its reject_code — that takes it off the desk's screen, with your reason. An event the
desk already has ("known_events") is "same_event" with its key. Never guess: a story you
could not open is "read": "headline_only" with "confidence": "low"."""


def unread(row: dict[str, Any]) -> bool:
    """A story the monitor filed and nobody read: no reading, or one that says the
    analyst could not read it. The agents' own finds arrive read; official records and
    stories about a person keep their own matching."""
    p = row.get("payload") or {}
    if (row.get("is_dismissed") or not p.get("monitor") or row.get("intel_type") != "News"
            or p.get("about")):
        return False
    reading = p.get("analyst") or {}
    return not reading.get("bucket")


def day_of(row: dict[str, Any]) -> str:
    """The story's date as YYYYMMDD: its publication day, else the day it was filed."""
    when = str((row.get("payload") or {}).get("when") or "")
    if len(when) >= 8 and when[:8].isdigit():
        return when[:8]
    return str(row.get("created_at") or "")[:10].replace("-", "")


def queue_item(row: dict[str, Any], firm: dict[str, Any],
               events: list[dict[str, Any]]) -> dict[str, Any]:
    """One story to read: its id, the firm's public facts and known events, the story.
    Nothing from the desk's own record goes out — the same profile the analyst sees."""
    p = row.get("payload") or {}
    known = [{"key": e.get("key"), "type": e.get("type"), "stage": e.get("stage"),
              "what": e.get("what"), "date": e.get("date")}
             for e in events[-ana.KNOWN_EVENTS_SHOWN:]]
    return {k: v for k, v in {
        "story": str(row["id"]), "firm": str(firm["id"]),
        "profile": ana.public_profile(firm), "known_events": known,
        "headline": str(row.get("title") or "")[:400], "url": row.get("url") or "",
        "publisher": p.get("publisher") or "",
        "published": day_of(row),
        "snippet": str(row.get("summary") or "")[:SNIPPET_MAX],
        "radar_grade": p.get("severity") or "",
    }.items() if v not in (None, "")}


def state(tenant_state: dict[str, Any]) -> dict[str, Any]:
    """The tenant's reading memory: stories out on lease, and stories read."""
    r = tenant_state.setdefault("reading", {})
    r.setdefault("leased", {})
    r.setdefault("done", {})
    return r


def remember_read(r: dict[str, Any], story: str) -> None:
    r["done"][story] = time.time()
    r["leased"].pop(story, None)
    if len(r["done"]) > READ_KEPT:
        for k in sorted(r["done"], key=r["done"].get)[:len(r["done"]) - READ_KEPT]:
            del r["done"][k]


def reader_name(agent: str) -> str:
    """Who read it, as the screen says it: the agent, not a model id it cannot vouch for."""
    return {"claude": "Claude (agent)", "grok": "Grok Bot (agent)"}.get(agent, f"{agent} (agent)")


def kept(verdict: dict[str, Any]) -> dict[str, Any]:
    """What a set-aside row keeps of the reading, so a person can see why and undo it."""
    return {k: verdict.get(k) for k in ("bucket", "reject_code", "identity", "identity_basis",
                                        "what", "meaning", "read", "confidence", "model")
            if verdict.get(k) not in (None, "")}
