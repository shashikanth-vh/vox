"""The monitor — the news searched overnight, a slice an hour, and kept.

WHY. Google News lets a cloud host ask ~450 searches an hour, however politely they
are spaced. The digest used to ask all of them in the hour before the email — five
hundred firms and their directors — so it ran into that wall every morning, and every
fix (spacing, pauses, retries, a twenty-minute give-up) only decided how gracefully it
waited once it was over. Spread across the day the same allowance is ~10,000 searches:
room for every firm, its people and an adverse-words search, twice a day.

So the monitor wakes once an hour and searches the firms whose last COMPLETE search is
oldest, within a Google budget for the hour (``google_per_hour``, below Google's limit
so a desk's own searches still get through). A firm whose search had a gap is not
marked searched, so it is first in line next hour — no firm is left behind, and none
is chased for hours. Each batch also reads the official sources (SEBI orders, IBBI
insolvency announcements) once for the whole book.

ONLY AT NIGHT (``hours``, 00:00-06:00 on the desk's clock by default). The book is ~1,100
Google searches a pass — two a firm, one more for its people — so six batches of 300
cover it with a retry hour to spare, the day's searching stays out of the desk's way, and
the last batch ends an hour before the 7 AM digest reads what was filed. A firm is due
again after ``refresh_hours`` (20), so each one is searched once a night. "Scan all now"
and the history pass are asked for, and run whenever they are asked.

WHAT IT FINDS IS FILED IN THE REGISTER, as ``external-intelligence`` rows (News and
Regulatory), each once per firm and story. The Register is the source of truth and its
RBAC holds: the News Radar reads them as the signed-in user, and the all-firms digest
reads them instead of searching — so the 7 AM email takes seconds and is never late.

"Scan all now" is the same pass over every firm, ignoring the hourly budget (the
Google gate still paces it), in the background; its progress is the monitor's status.

THE ANALYST (``analyst.py``, off until a key is set) reads each new story before it is
filed: a namesake is set aside with the fact that tells it apart, a parent's event is
filed as the parent's, a dismissed petition as dismissed, and a second report of an event
the desk already has is counted on that event instead of filed again. What it sets aside
is remembered with its reason (``judged``) and never filed; what it could not read is
filed by the rules and says so. For a few firms a night it also goes and searches.

State (which firm was searched when, what was filed, the official sources' last read,
the events and the analyst's ledger) is a JSON file on the PULSE volume, like the
schedules: a few hundred rows a tenant.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
import threading
import time
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from evam_backend_core.logging import get_logger

from app.news import analyst as ana
from app.news import bot, grokmail, nclt, official, ratings
from app.news import reading as rd
from app.news.evidence import read_evidence
from app.news.names import GENERIC, short_name, too_common, watch_names
from app.news.schedules import desk_tz, story_key, trading_name
from app.news.search import in_window, mentions
from app.news.triage import triage

log = get_logger("pulse.monitor")

GOOGLE = "Google News"
# How long the monitor remembers a story it filed for a firm. Longer than any digest or
# screen window, so a story is never filed twice for the same firm.
FILED_MEMORY_DAYS = 120
FILED_MEMORY_MAX = 50000
# Firms searched at once. The Google gate is the real pace; this only overlaps the
# Bing and Register round trips.
CONCURRENCY = 4
# A firm searched again looks back to a little before its last complete search: a
# source dates a story when IT saw it, often a few days late.
OVERLAP_DAYS = 3
# The analyst's own searching may spend this much of the day's budget; the rest is the
# reader's, so a night of searching never leaves the morning's stories unread.
DISCOVER_SHARE = 0.6

# Adverse stories kept per firm for the search agents to take further (``leads``).
LEADS_KEPT = 25


def parse_hours(spec: str) -> tuple[int, int] | None:
    """``"0-6"`` -> (0, 6): batches START from 00:00 until (not at) 06:00, desk time.
    ``"22-5"`` wraps midnight. Blank, ``"all"`` or ``"0-24"`` -> None: all day. Anything
    else is refused — a typo must not quietly turn the night window into all day."""
    spec = (spec or "").strip().lower()
    if spec in ("", "all", "0-24"):
        return None
    m = re.fullmatch(r"(\d{1,2})\s*-\s*(\d{1,2})", spec)
    if not m or int(m[1]) > 23 or int(m[2]) > 24 or int(m[1]) == int(m[2]) % 24:
        raise ValueError(f"monitor hours {spec!r}: expected START-END, e.g. 0-6")
    return int(m[1]), int(m[2]) % 24


def in_hours(hours: tuple[int, int] | None, now: datetime) -> bool:
    if hours is None:
        return True
    start, end = hours
    return start <= now.hour < end if start < end else now.hour >= start or now.hour < end


def hours_label(hours: tuple[int, int] | None) -> str | None:
    return None if hours is None else f"{hours[0]:02d}:00–{hours[1]:02d}:00"


@dataclass
class MonitorConfig:
    enabled: bool = True
    google_per_hour: int = 300
    refresh_hours: float = 12.0
    window_days: int = 30
    batch_every_s: int = 3600
    # When hourly batches may START, on the desk's clock (see parse_hours); None = all day.
    hours: tuple[int, int] | None = None
    ibbi_pages: int = 3
    ibbi_history_pages: int = 100
    # The history pass ("📜 12-month history") searches this far back for every firm.
    history_days: int = 365
    sebi: bool = True
    ibbi: bool = True
    nse: bool = True
    # CRISIL, ICRA and CARE's rating actions; NCLT's daily cause lists.
    ratings: bool = True
    nclt: bool = True
    adverse_query: bool = True


# The relationship stages (the Register's ``lifecycle``) at which a firm is a client of
# ours rather than a name we are chasing. ``exposure`` "live", when a caller knows it,
# says the same. Used only to order the deep checks; never handed to an agent.
CLIENT_LIFECYCLES = ("onboarded", "active", "serviced", "vistaar")


def is_client(firm: dict[str, Any]) -> bool:
    if str(firm.get("exposure") or "").lower() == "live":
        return True
    stage = str(firm.get("lifecycle") or "").strip().lower()
    return any(stage.startswith(c) for c in CLIENT_LIFECYCLES)


class MonitorStoreError(RuntimeError):
    pass


SWEEP_DAYS_MAX = 90


# A deep sweep's firm whose deep report fell short this many times is counted covered,
# and named as short: its stories were filed each time, and one firm the agent cannot get
# deeper on must not hold the sweep open for the rest of the book. It stays owed its deep
# check, and leaves the short list when one passes.
DEEP_SWEEP_TRIES = 3


def open_sweep(store: MonitorStore, tenant: str, agent: str, days: int, *, by: str,
               total: int = 0, deep: bool = False) -> dict[str, Any]:
    """Record a new sweep for ``agent`` (see ``Monitor.start_sweep``); the caller saves.
    ``total`` 0 is filled in by the agent's next worklist.

    A ``deep`` sweep hands every firm at the deep depth, and a firm is covered only when
    its deep check passes (or fell short ``DEEP_SWEEP_TRIES`` times — named in ``short``).
    A firm whose deep check passed in the last day is covered from the start: it was
    read at least as far back."""
    days = max(1, min(int(days), SWEEP_DAYS_MAX))
    now = time.time()
    done: list[str] = []
    if deep:
        firms = store.tenant(tenant.upper()).get("firms") or {}
        done = [fid for fid, st in firms.items()
                if isinstance(st, dict) and float(st.get("deep_full_at") or 0) >= now - 86400]
    sweep: dict[str, Any] = {
        "agent": agent, "days": days, "by": by, "deep": bool(deep),
        "started_at": now, "ended_at": 0.0, "total": int(total), "done": done}
    if deep:
        sweep["short"] = []
        sweep["tries"] = {}
    store.tenant(tenant.upper()).setdefault("sweeps", {})[agent] = sweep
    return sweep


class MonitorStore:
    """The monitor's memory, persisted atomically, guarded by a lock (the loop and the
    API both touch it). One section per tenant."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {}
        self.load()

    def load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            self._data = data if isinstance(data, dict) else {}
        except FileNotFoundError:
            self._data = {}
        except (OSError, ValueError) as exc:
            # A corrupt file costs the monitor its memory (every firm is due again),
            # never the service.
            log.error("pulse_monitor_store_unreadable", extra={"path": self.path,
                                                               "error": str(exc)})
            self._data = {}

    def save(self) -> None:
        with self._lock:
            try:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(self._data, fh)
                    # On disk before it takes the old file's place: a power cut between
                    # the two must leave the old memory, not an empty file.
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.path)
            except OSError as exc:
                log.error("pulse_monitor_save_failed", extra={"error": str(exc)})

    def probe(self) -> tuple[bool, str]:
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path + ".probe", "w", encoding="utf-8") as fh:
                fh.write("ok")
            os.remove(self.path + ".probe")
            return True, ""
        except OSError as exc:
            return False, str(exc)

    def tenant(self, tenant: str) -> dict[str, Any]:
        with self._lock:
            t = self._data.setdefault(tenant.upper(), {})
            t.setdefault("firms", {})
            t.setdefault("filed", {})
            t.setdefault("official", {})
            t.setdefault("run", {})
            t.setdefault("next_batch", 0.0)
            # The analyst's memory: each firm's events (so a repeat is told from news),
            # and the stories it set aside, with the reason.
            t.setdefault("events", {})
            t.setdefault("judged", {})
            t.setdefault("unfiled", {})
            return t

    def was_filed(self, tenant: str, key: str) -> bool:
        with self._lock:
            return key in self.tenant(tenant)["filed"]

    def mark_filed(self, tenant: str, key: str) -> None:
        with self._lock:
            filed = self.tenant(tenant)["filed"]
            filed[key] = time.time()
            if len(filed) > FILED_MEMORY_MAX:
                cutoff = time.time() - FILED_MEMORY_DAYS * 86400
                for k in [k for k, at in filed.items() if at < cutoff]:
                    del filed[k]
                while len(filed) > FILED_MEMORY_MAX:
                    del filed[min(filed, key=filed.get)]

    def firm(self, tenant: str, entity_id: str) -> dict[str, Any]:
        with self._lock:
            return self.tenant(tenant)["firms"].setdefault(entity_id, {})


def filed_key(tenant: str, entity_id: str, article: dict[str, Any]) -> str:
    """One story about one firm, however many sources and URLs carry it."""
    ident = story_key(article)
    return f"pulse:{tenant}:{entity_id}:{hashlib.sha256(ident.encode()).hexdigest()[:32]}"


SIGNAL_OF = {"UGLY": "RED", "BAD": "AMBER", "GOOD": "GREEN", "POLICY": "BLUE"}


def intel_row(firm: dict[str, Any], article: dict[str, Any]) -> dict[str, Any]:
    """The Register row for one finding. The payload keeps everything the screen and
    the digest need to show it as the radar does — severity, why, who it is about,
    which name it was found under — plus the evidence reading."""
    when = article.get("when") or ""
    observed = None
    if len(when) >= 8 and when[:8].isdigit():
        observed = f"{when[:4]}-{when[4:6]}-{when[6:8]}T00:00:00+05:30"
    official_rec = bool(article.get("official"))
    return {
        "entity_id": firm["id"],
        "intel_type": "Regulatory" if official_rec else "News",
        "source": f"PULSE:{article.get('source') or article.get('via') or ''}"[:120],
        "signal": SIGNAL_OF.get(str(article.get("severity") or ""), "AMBER"),
        "title": str(article.get("title") or "")[:400],
        "summary": (article.get("snippet") or None),
        "url": article.get("url") or None,
        "observed_at": observed,
        "payload": {k: v for k, v in {
            "severity": article.get("severity"), "category": article.get("category"),
            "reason": article.get("reason"), "matched": article.get("matched"),
            "about": article.get("about"), "via": article.get("via"),
            "publisher": article.get("source"), "when": when,
            "evidence": article.get("evidence"), "story_key": story_key(article),
            "record_type": article.get("record_type"), "monitor": True,
            "analyst": article.get("analyst"),
            # The live channel's: when PULSE first saw the story and when it was
            # published, so the screen can show how early it was caught.
            "seen_at": article.get("seen_at"), "published_at": article.get("published_at"),
            # A post on LinkedIn, X …: read by an agent through a search index only.
            "channel": article.get("channel"),
        }.items() if v not in (None, "")},
    }


def with_evidence(article: dict[str, Any]) -> dict[str, Any]:
    """Adverse stories carry the evidence reading; a win needs none — and nor does a
    story the analyst read, whose reading is of the story and not only its headline."""
    if (article.get("evidence") or article.get("severity") not in ("UGLY", "BAD")
            or (article.get("analyst") or {}).get("bucket")):
        return article
    return {**article, "evidence": read_evidence(article.get("title", ""),
                                                 article.get("snippet", ""))}


# The designations that make a lead's contact someone whose news is the firm's news.
# Managers, consultants, aggregators and BD people are not; a contact with no
# designation is not guessed at.
LEADER_ROLE = re.compile(
    r"\b(director|md|managing|ceo|cfo|coo|founder|co[- ]?founder|promot[eo]r|chairman|"
    r"chairperson|chair|owner|proprietor|partner|president|whole[- ]?time|wtd|"
    r"chief executive|chief financial|board)\b", re.I)


def lead_people(leads: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Promoters and directors per entity, from the desk's leads: the contact, when the
    designation is a leadership role and the name has two words or more ("Prashant"
    alone names thousands). ``source: lead`` tells the monitor to hold these to a
    stricter test than people an analyst listed (see Monitor._search_firm)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for lead in leads:
        eid = str(lead.get("entity_id") or "")
        name = re.sub(r"\s+", " ", str(lead.get("contact") or "")).strip()
        role = re.sub(r"\s+", " ", str(lead.get("designation") or "")).strip()
        words = re.findall(r"[A-Za-z]{2,}", name)
        if not eid or len(words) < 2 or len(words) != len(name.split()) \
                or not LEADER_ROLE.search(role):
            continue
        people = out.setdefault(eid, [])
        if all(p["name"].casefold() != name.casefold() for p in people):
            people.append({"name": name.title() if name.islower() else name,
                           "role": role[:60], "city": str(lead.get("city") or "").strip(),
                           "source": "lead"})
    return out


def merge_people(curated: list[dict[str, Any]], from_leads: list[dict[str, Any]],
                 ) -> list[dict[str, Any]]:
    """An analyst's list first; a lead contact only when it is not already on it."""
    seen = {str(p.get("name") or "").strip().casefold() for p in curated}
    return [*curated, *[p for p in from_leads if p["name"].casefold() not in seen]]


def article_of(row: dict[str, Any]) -> dict[str, Any]:
    """A stored intel row back in the article shape the digest and the screen render."""
    p = row.get("payload") or {}
    return {k: v for k, v in {
        "title": row.get("title") or "", "url": row.get("url") or "",
        "source": p.get("publisher") or str(row.get("source") or "").replace("PULSE:", ""),
        "when": p.get("when") or "", "via": p.get("via"),
        "severity": p.get("severity") or {"RED": "UGLY", "AMBER": "BAD", "GREEN": "GOOD",
                                          "BLUE": "POLICY"}.get(row.get("signal") or "", "BAD"),
        "category": p.get("category"), "reason": p.get("reason"),
        "about": p.get("about"), "matched": p.get("matched"),
        "evidence": p.get("evidence"), "snippet": row.get("summary") or "",
        "analyst": p.get("analyst"),
        "official": row.get("intel_type") == "Regulatory" or None,
    }.items() if v not in (None, "")}


def by_bot(article: dict[str, Any]) -> bool:
    """Found by an outside search agent (the Grok Bot, the Grok app's task, Claude), not
    by PULSE's own search: its ``via`` says so ("Grok Bot search", "Claude search")."""
    return str(article.get("via") or "").startswith(("Grok ", "Claude "))


def bot_coverage(state: dict[str, Any], dfrom: str, *, on: bool) -> dict[str, Any] | None:
    """The outside agent's nights inside the window, summed, for the digest — or, when
    the bridge is on and it has not run since the window opened, ``ran: False`` so the
    email says the digest is PULSE's own search only. None when the bridge is off."""
    if not on:
        return None
    nights = [n for n in (state.get("bot_night"), state.get("bot_night_before"))
              if isinstance(n, dict) and str(n.get("date") or "") >= (dfrom or "")
              and (n.get("handed") or n.get("reported"))]
    out: dict[str, Any] = {"ran": any(n.get("reported") for n in nights),
                           "nights": len(nights)}
    for k in ("handed", "reported", "filed", "held", "already_on_file"):
        out[k] = sum(int(n.get(k) or 0) for n in nights)
    out["capped"] = max((int(n.get("capped") or 0) for n in nights), default=0)
    by: dict[str, int] = {}
    for n in nights:
        for agent, k in (n.get("by") or {}).items():
            by[str(agent)] = by.get(str(agent), 0) + int(k or 0)
    out["by"] = by
    # The latest night on its own: the rule is every firm, every day.
    latest = max(nights, key=lambda n: str(n.get("date") or ""), default={})
    out["last_night"] = {"date": latest.get("date") or "",
                         "reported": int(latest.get("reported") or 0),
                         "resting": int(latest.get("resting") or 0)}
    last = max((float(n.get("last_at") or 0) for n in nights), default=0.0)
    out["last"] = (datetime.fromtimestamp(last, desk_tz()).strftime("%d %b %H:%M")
                   if last else "")
    return out


def findings_digest(rows: list[dict[str, Any]], firms: list[dict[str, Any]],
                    state: dict[str, Any], dfrom: str, dto: str, *, bot_on: bool = False,
                    ) -> tuple[list[tuple[str, list[dict[str, Any]]]], dict[str, Any]]:
    """(firm name, articles) per watched firm, and the coverage line, from the rows the
    monitor filed. A story is in when it was published inside the window (with the
    search's grace) — a first full pass files a month of history, and a weekly digest
    must not send all of it as this week's news.

    Coverage is honest about the monitor: a firm not COMPLETELY searched since the
    window opened is counted against the source that failed it (or "not reached yet"
    when it is still in the queue), and an official source that has not been read in a
    day is named too."""
    by_id = {str(f["id"]): f for f in firms}
    groups: dict[str, list[dict[str, Any]]] = {}
    held = unread = 0
    for r in rows:
        firm = by_id.get(str(r.get("entity_id")))
        if firm is None or r.get("is_dismissed"):
            continue
        a = article_of(r)
        if not in_window(a, dfrom, dto):
            continue
        reading = a.get("analyst") or {}
        if reading.get("bucket") in ana.HELD_BACK:
            # Unconfirmed or low-value: on the screen for a person to settle, not news.
            held += 1
            continue
        if reading.get("read") == "not_read":
            unread += 1
        if reading.get("event_key"):
            event = next((e for e in (state.get("events") or {}).get(str(firm["id"])) or []
                          if e.get("key") == reading["event_key"]), None)
            if event and int(event.get("reports") or 1) > 1:
                a["reports"] = int(event["reports"])
        groups.setdefault(str(firm["id"]), []).append(a)
    pairs = [(str(by_id[i].get("name") or ""), arts) for i, arts in groups.items()]
    try:
        opened = datetime.strptime(dfrom, "%Y-%m-%d").replace(tzinfo=desk_tz()).timestamp()
    except ValueError:
        opened = time.time() - 7 * 86400
    down: dict[str, int] = {}
    why: dict[str, str] = {}
    for f in firms:
        st = (state.get("firms") or {}).get(str(f["id"])) or {}
        if float(st.get("last_ok") or 0) >= opened:
            continue
        reasons = st.get("down") or {"News search": "not reached yet — still in the "
                                                    "monitor's queue"}
        for src, because in reasons.items():
            down[src] = down.get(src, 0) + 1
            why.setdefault(src, str(because or "no answer"))
    for src, o in (state.get("official") or {}).items():
        if not o.get("ok") or time.time() - float(o.get("at") or 0) > 86400:
            down[src] = len(firms)
            why[src] = (str(o.get("detail") or "") if not o.get("ok")
                        else "not read in the last day")
    # Stories the analyst set aside in the window although the headline rules had them
    # as adverse — never filed, so without this line no person would see a wrong call.
    aside = sorted((j for j in (state.get("judged") or {}).values()
                    if isinstance(j, dict) and float(j.get("at") or 0) >= opened
                    and j.get("rules") in ("UGLY", "BAD") and j.get("code") != "REPEAT"),
                   key=lambda j: (j.get("rules") != "UGLY", -float(j.get("at") or 0)))
    bot_cov = bot_coverage(state, dfrom, on=bot_on)
    if bot_cov is not None:
        bot_cov["book"] = sum(1 for f in firms if f.get("watch", True) is not False)
    return pairs, {"firms": len(firms), "down": down, "why": why,
                   "held": held, "not_read": unread,
                   "bot": bot_cov,
                   "bot_stories": sum(1 for _, arts in pairs for a in arts if by_bot(a)),
                   "set_aside_count": len(aside),
                   "set_aside": [{k: j.get(k) for k in ("firm", "title", "url", "code", "why")}
                                 for j in aside[:8]]}


def _analyst_failed(ledger: dict[str, Any], why: str) -> None:
    """The analyst's last failure, WITH its time (ISO, the desk's clock): the screen shows
    it as the state of things only while no later call has gone through
    (``_analyst_answered``). The screen reads ``analyst.today.last_error`` and
    ``last_error_at`` from the status."""
    ledger["last_error"] = why[:200]
    ledger["last_error_at"] = datetime.now(desk_tz()).isoformat()


def _analyst_answered(ledger: dict[str, Any]) -> None:
    """A call to the analyst went through: an earlier failure today is past, not current.
    The failure stays on the ledger for the record; ``last_ok_at`` after it is what says
    it has cleared."""
    ledger["last_ok_at"] = datetime.now(desk_tz()).isoformat()


def analyst_error_now(ledger: dict[str, Any]) -> bool:
    """Whether the analyst's last call failed — its last failure is newer than its last
    answer."""
    if not ledger.get("last_error"):
        return False
    try:
        failed = datetime.fromisoformat(str(ledger.get("last_error_at") or ""))
    except ValueError:
        return True             # a failure recorded before it carried a time
    try:
        ok = datetime.fromisoformat(str(ledger.get("last_ok_at") or ""))
    except ValueError:
        return True
    return failed > ok


_CONFIDENCE = {"low": 0, "medium": 1, "high": 2}


def take_card(st: dict[str, Any], card: dict[str, Any]) -> bool:
    """Keep a firm's identity card from a report or a search — unless the one on file is
    more certain. The card widens the names a link check accepts (``bot._names``), so one
    low-confidence report must not overwrite a settled identity. The less certain card is
    kept beside it as ``card_candidate``, for a person to see. True when it was taken."""
    new = {**card, "at": time.time()}
    old = st.get("card")
    if isinstance(old, dict) and (_CONFIDENCE.get(str(new.get("confidence")), -1)
                                  < _CONFIDENCE.get(str(old.get("confidence")), -1)):
        st["card_candidate"] = new
        return False
    st["card"] = new
    st.pop("card_candidate", None)
    return True


def _cut_answer(found: dict[str, Any]) -> dict[str, Any]:
    """What PULSE cut from an agent's report, for its answer: free text past the bound in
    a story's verdict, entries of its ``searched`` list. Never cut in silence."""
    out: dict[str, Any] = {}
    notes = [f"{str(a.get('title') or '')[:80]}: {ana.cut_note(a['verdict'])}"
             for a in found.get("items") or [] if (a.get("verdict") or {}).get("cut")]
    if notes:
        out["cut"] = notes
    sc = found.get("searched_cut") or {}
    if sc:
        out["searched_cut"] = (
            f"{sc.get('entries', 0)} entries past the first {bot.SEARCHED_MAX} not kept; "
            f"{sc.get('shortened', 0)} entries cut to 400 characters")
    return out


FirmsFn = Callable[[str], Awaitable[list[dict[str, Any]]]]
FileFn = Callable[[str, str, dict[str, Any]], Awaitable[None]]   # tenant, key, row
RowsFn = Callable[[str], Awaitable[list[dict[str, Any]]]]        # tenant → filed rows
UpdateFn = Callable[[str, dict[str, Any], dict[str, Any]], Awaitable[None]]  # tenant, row, data


# ------------------------------------------------------------- who a story is about
# What a story about a climate-finance borrower prints beside its name. A story found
# only under the automatic short name ("Acme" for Acme Energy) must carry one of these,
# the words the short name dropped, or the firm's city — a semiconductor maker sharing
# a short name and a village sharing another reached the desk as UGLY without
# (cipher-test, Oct 2026).
_SECTOR = re.compile(
    r"\b(?:solar|power|energy|renewables?|mw|gw|kwh|mwh|battery|batteries|ev|evs|electric|"
    r"wind|hydrogen|biogas|bio-?cng|grid|discom|rooftop|epc|charging|storage|bess|lithium|"
    r"climate|carbon|recycl\w*|waste|water|cleantech|green|pv|photovoltaic|modules?|"
    r"inverters?|wafers?|ribbons?|busbars?|e-?mobility|e-?scooters?|electric scooters?|"
    r"two-wheelers?|three-wheelers?|[23]w|e-?rickshaws?|lng|cng|ethanol|biofuels?|"
    r"electrolys[ei]rs?|switchgear|transformers?)\b", re.I)
# Deliberately not everyday words — "barbed wire", "fans cheer", "LED screen", "motors"
# revived a celebrity wedding for a solar firm sharing a first name (cipher-test, Oct 2026).
# A corporate suffix printed after a name ("… from Acme Power Private Limited") ties
# a story to a registered company even when its trading name is an everyday phrase.
_SUFFIXED = re.compile(r"\b(?:private\s+limited|pvt\.?\s*ltd\.?|limited|ltd\.?|llp)\b", re.I)


def firm_names(firm: dict[str, Any]) -> tuple[list[str], str | None, list[str]]:
    """(the names to search, in order; the automatic short name when it is one of them;
    the analyst's news names). The trading name without its "Limited" / "Pvt Ltd", the
    legal name when it differs, the analyst's names, the short name — each dropped if it
    is an everyday phrase, unless the analyst chose it."""
    trading = trading_name(str(firm.get("name") or ""))
    legal = trading_name(str(firm.get("legal_name") or ""))
    aliases = [str(a).strip() for a in (firm.get("aliases") or []) if str(a or "").strip()]
    names = [n for n in watch_names(trading, aliases,
                                    legal="" if legal.casefold() == trading.casefold() else legal)
             if n in aliases or not too_common(n)]
    short = short_name(trading)
    return names, (short if short and short in names and short not in aliases else None), aliases


def _named(article: dict[str, Any], name: str) -> bool:
    """The name is printed AS A NAME: whole words, the first one capitalised, the text
    in capitals, or exactly as the firm writes itself (a brand like "e-Acme" is lower-case by
    design) — "an organic-framework probe" and "a site consultant" print the
    words, not a firm."""
    text = f"{article.get('title', '')} {article.get('snippet', '')}"
    words = re.findall(r"[A-Za-z0-9&']+", name)
    if not words:
        return False
    rx = re.compile(r"(?<![A-Za-z0-9])" + r"[^A-Za-z0-9]+".join(map(re.escape, words))
                    + r"(?![A-Za-z0-9])", re.I)
    for m in rx.finditer(text):
        first = m.group(0)[0]
        # A name the firm itself writes in lower case ("e-…") is printed in any case
        # ("e-…", "E-…", "e-…" in capitals): its case says nothing.
        if (first.isupper() or first.isdigit() or m.group(0).isupper()
                or name.strip()[:1].islower()):
            return True
    return False


def _registered(article: dict[str, Any], firm: dict[str, Any]) -> bool:
    """The story prints the firm's registered name WITH its corporate suffix."""
    for full in (str(firm.get("legal_name") or ""), str(firm.get("name") or "")):
        if _SUFFIXED.search(full) and _named(article, full):
            return True
        core = trading_name(full)
        if core and core != full.strip():
            words = re.findall(r"[A-Za-z0-9&']+", core)
            rx = re.compile(r"(?<![A-Za-z0-9])" + r"[^A-Za-z0-9]+".join(map(re.escape, words))
                            + r"[\s,]+(?:private\s+limited|pvt\.?\s*ltd|limited|ltd|llp)\b",
                            re.I)
            if words and rx.search(f"{article.get('title', '')} {article.get('snippet', '')}"):
                return True
    return False


def about_firm(article: dict[str, Any], firm: dict[str, Any], names: list[str],
               short: str | None) -> bool:
    """Is this story about this firm, by today's rules?"""
    if _registered(article, firm):
        return True
    hit = next((n for n in names if _named(article, n)), None)
    if hit is None:
        return False
    if short and hit.casefold() == short.casefold():
        text = f"{article.get('title', '')} {article.get('snippet', '')}"
        dropped = [w for w in re.findall(r"[A-Za-z]+", trading_name(str(firm.get("name") or "")))
                   if w.casefold() != short.casefold() and w.lower() in GENERIC]
        anchors = [*dropped, str(firm.get("city") or "")]
        return bool(_SECTOR.search(text)) or any(mentions(article, w) for w in anchors if w)
    return True


def rejudge(row: dict[str, Any], firm: dict[str, Any]) -> dict[str, str] | None:
    """What today's rules make of a story the monitor filed earlier: {"dismiss": why}
    when it is no longer about the firm, {"regrade": severity} when its colour changed,
    None when it stands. Filed rows are never re-judged otherwise — the 16 Oct history
    pass on cipher-test kept thirteen UGLY namesakes on screen for ten days after the
    rules that would have refused them shipped. Official records and stories about a
    person keep their own matching and are left as filed."""
    p = row.get("payload") or {}
    if (not p.get("monitor") or row.get("intel_type") != "News" or p.get("about")
            or p.get("category") == "context-review"):
        return None
    reading = p.get("analyst") or {}
    if reading.get("bucket") and reading.get("identity") == "confirmed":
        # The analyst opened the story and confirmed who it is about; the name rules
        # and the headline's colour know less than that reading, and do not overrule it.
        return None
    if row.get("is_dismissed"):
        # Only what the re-check itself dismissed is judged again — and restored when
        # today's rules say it is about the firm. A person's dismissal is never touched.
        if p.get("dismissed_by") != "recheck" and not str(p.get("recheck") or "").startswith(
                ("not about", "“")):
            return None
        again = rejudge({**row, "is_dismissed": False}, firm)
        if again is None or "regrade" in again:
            return {"restore": (again or {}).get("regrade", "")}
        return None
    article = article_of(row)
    names, short, _aliases = firm_names(firm)
    if not names and _registered(article, firm):
        names = [str(firm.get("name") or "")]
    elif not names:
        # "Green Energy", "Sun Power": the name is an everyday phrase, so no story
        # can be told to be about this firm until the desk sets its news names.
        return {"dismiss": f"“{firm.get('name')}” is an everyday phrase, so this story "
                           "cannot be tied to the firm — set its news names to watch it"}
    if not about_firm(article, firm, names, short):
        return {"dismiss": f"not about {firm.get('name')} by today's name rules — a "
                           "namesake or an everyday phrase"}
    if reading.get("bucket"):
        # Read, but who it is about was left unconfirmed: the name rules may still
        # dismiss it; the headline does not re-colour a story someone has read.
        return None
    sev = triage(str(article.get("title") or "")).severity
    if sev != str(p.get("severity") or ""):
        return {"regrade": sev}
    return None


def match_book(records: list[dict[str, Any]], lists: list[tuple[dict[str, str], str]],
               firms: list[dict[str, Any]]) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Each firm with the official records and cause-list matters about it — the same
    hits as matching each firm on its own, with every record and list normalised once.
    Pure: run in a thread."""
    prepared = official.prepare_records(records)
    split = [(listing, text, nclt.items_of(text)) for listing, text in lists]
    out = []
    for f in firms:
        hits = official.match_official(records, f, prepared)
        for listing, text, items in split:
            hits += official.with_evidence(nclt.records_for(text, f, listing, items))
        out.append((f, hits))
    return out


class Monitor:
    """Runs the hourly batches and the on-demand full pass. ``firms(tenant)`` answers the
    tenant's watched firms (id, name, legal_name, aliases, people, city, group);
    ``file(tenant, row)`` writes one intel row to the Register."""

    def __init__(self, store: MonitorStore, search: Any, firms: FirmsFn, file: FileFn,
                 config: MonitorConfig, tenants: list[str], *, rows: RowsFn | None = None,
                 update: UpdateFn | None = None, analyst: ana.Analyst | None = None) -> None:
        self.store, self.search, self.firms, self.file = store, search, firms, file
        # The reader and the search desk; None or keyless = the rules alone, as before.
        self.analyst = analyst if analyst is not None and analyst.enabled else None
        # The two doors the re-check needs: the rows filed, and a change to one.
        self.rows, self.update = rows, update
        self.config = config
        self.tenants = [t.upper() for t in tenants if t.strip()]
        self.running: dict[str, asyncio.Task] = {}
        # The last firm list read per tenant, so a status poll does not re-read the
        # whole register every few seconds while a pass runs.
        self.last_firms: dict[str, list[dict[str, Any]]] = {}

    async def watched(self, tenant: str) -> list[dict[str, Any]]:
        firms = [f for f in await self.firms(tenant.upper()) if f.get("watch", True)]
        self.last_firms[tenant.upper()] = firms
        return firms

    async def scan_firm(self, tenant: str, entity_id: str, *, deep: bool = False,
                        ) -> int | None:
        """Search one firm now (the screen's per-firm Scan). None when it is not a
        watched firm of this tenant. ``deep`` also sends the analyst's search desk to
        look for what the headline search does not find."""
        tenant = tenant.upper()
        firm = next((f for f in await self.watched(tenant) if str(f["id"]) == entity_id),
                    None)
        if firm is None:
            return None
        self.store.firm(tenant, entity_id)["name"] = firm.get("name", "")
        n = await self._search_firm(tenant, firm)
        if deep and self.analyst is not None:
            n += await self._discover(tenant, firm, nightly=False)
        self.store.save()
        return n

    def search_desk_note(self, tenant: str, entity_id: str) -> dict[str, Any]:
        """What the analyst's own search of a firm last came to — or why it did not
        run — so "nothing found" is never read as "looked and found nothing"."""
        return dict(self.store.firm(tenant.upper(), entity_id).get("deep") or {})

    # ------------------------------------------------------------------ hours
    def in_hours(self, now: datetime | None = None) -> bool:
        return in_hours(self.config.hours, now or datetime.now(desk_tz()))

    def opens_at(self, now: datetime | None = None) -> float:
        """When the next hourly batch may start: now inside the window, else the hour
        it next opens."""
        now = now or datetime.now(desk_tz())
        if self.in_hours(now) or self.config.hours is None:
            return now.timestamp()
        opens = now.replace(hour=self.config.hours[0], minute=0, second=0, microsecond=0)
        if opens <= now:
            opens += timedelta(days=1)
        return opens.timestamp()

    # ------------------------------------------------------------------ status
    def status(self, tenant: str, firms: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        t = self.store.tenant(tenant)
        now = time.time()
        fresh_cut = now - self.config.refresh_hours * 3600
        day_cut = now - 86400
        rows = t["firms"]
        if firms is None:
            firms = self.last_firms.get(tenant.upper())
        known = firms if firms is not None else [
            {"id": k, "name": v.get("name", "")} for k, v in rows.items()]
        searched_fresh = searched_day = never = 0
        gaps: list[dict[str, Any]] = []
        for f in known:
            st = rows.get(str(f["id"])) or {}
            ok_at = float(st.get("last_ok") or 0)
            if ok_at >= fresh_cut:
                searched_fresh += 1
            if ok_at >= day_cut:
                searched_day += 1
            if not ok_at:
                never += 1
            if st.get("down") or not ok_at or ok_at < day_cut:
                gaps.append({"id": f["id"], "name": f.get("name") or st.get("name", ""),
                             "last_ok": ok_at or None, "down": st.get("down") or {},
                             "last_try": st.get("last_try") or None})
        gaps.sort(key=lambda g: g["last_ok"] or 0)
        run = dict(t["run"])
        run["running"] = tenant.upper() in self.running
        # Whose promoters are searched, and where their names came from: a firm with
        # nobody on file is searched by its name alone, and the screen says how many.
        with_people = [f for f in known if f.get("people")]
        people = {
            "firms_with_people": len(with_people),
            "from_leads": sum(1 for f in with_people
                              if any(p.get("source") == "lead" for p in f["people"])),
            "people": sum(len(f["people"]) for f in with_people),
        }
        return {
            "enabled": self.config.enabled, "people": people,
            "recheck": t.get("recheck"),
            "firms": len(known), "searched_fresh": searched_fresh,
            "searched_24h": searched_day, "never_searched": never,
            "refresh_hours": self.config.refresh_hours,
            "google_per_hour": self.config.google_per_hour,
            "hours": hours_label(self.config.hours),
            # Outside the window the next batch is when it opens, not an hour from now.
            "next_batch": (max(float(t["next_batch"] or 0), self.opens_at())
                           if self.config.enabled else None),
            "run": run, "gaps": gaps[:100], "gap_count": len(gaps),
            "official": t["official"],
            "not_covered": {**official.NOT_COVERED, **ratings.NOT_COVERED},
            "analyst": self._analyst_status(t),
            "deep": self.deep_status(tenant, known),
            # The Grok app's e-mailed sweep: the last one read, and whether it was whole.
            "grok_mail": {k: v for k, v in (t.get("grokmail") or {}).items()
                          if k != "seen"},
        }

    def _analyst_status(self, t: dict[str, Any]) -> dict[str, Any]:
        """Whether stories are being read, what today has cost, and what was set aside
        — names, headlines and reasons, so a person can see a wrong call."""
        if self.analyst is None:
            return {"enabled": False,
                    "note": "Stories are graded by the headline rules only — no analyst key is set."}
        cfg = self.analyst.config
        ledger = ana.today_ledger(t, datetime.now(desk_tz()).strftime("%Y-%m-%d"))
        aside = sorted((t.get("judged") or {}).values(), key=lambda j: -float(j.get("at") or 0))
        return {"enabled": True, "model": cfg.model, "daily_usd": cfg.daily_usd,
                "budget_spent": float(ledger.get("usd") or 0) >= cfg.daily_usd,
                # Whether the last failure (``today.last_error``, ``last_error_at``) is
                # still the state of things: a call that went through after it
                # (``today.last_ok_at``) clears it — the screen's Grok row.
                "error_now": analyst_error_now(ledger),
                "discover_per_night": cfg.discover_per_night,
                "today": ledger, "yesterday": t.get("analyst_yesterday"),
                "set_aside": len(aside), "set_aside_recent": aside[:25]}

    # ------------------------------------------------------------------ loop
    async def loop(self, tick_seconds: int = 60) -> None:
        """Wake once a minute; start a tenant's batch when it is due and the window is
        open. Cancelled on shutdown. A restart does not fire a catch-up storm: the next
        batch is simply due, and it is one hour's budget like any other."""
        while True:
            try:
                await asyncio.sleep(tick_seconds)
                if not self.config.enabled or not self.in_hours():
                    continue
                for tenant in self.tenants:
                    t = self.store.tenant(tenant)
                    if tenant in self.running or time.time() < float(t["next_batch"] or 0):
                        continue
                    self.start(tenant, full=False)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop itself must never die
                log.error("pulse_monitor_tick_failed", extra={"error": str(exc)})

    def start(self, tenant: str, *, full: bool, history: bool = False,
              official_only: bool = False) -> bool:
        """Start a pass in the background. False when one is already running.
        ``official_only`` reads the official sources' full history and matches every
        firm — minutes, and no Google at all."""
        tenant = tenant.upper()
        if tenant in self.running:
            return False
        task = asyncio.create_task(
            self.run_official(tenant) if official_only
            else self.run(tenant, full=full, history=history))
        self.running[tenant] = task

        def finished(_: asyncio.Task) -> None:
            self.running.pop(tenant, None)

        task.add_done_callback(finished)
        return True

    # ------------------------------------------------------------------ one pass
    async def run_official(self, tenant: str) -> dict[str, Any]:
        """The official sources only, with their history: no Google, a few minutes."""
        tenant = tenant.upper()
        t = self.store.tenant(tenant)
        started = time.time()
        t["run"] = {"kind": "official", "started": started, "done": 0, "total": 0,
                    "filed": 0, "note": "reading the official records' history…"}
        self.store.save()
        try:
            firms = await self.watched(tenant)
            filed = await self._official(tenant, firms, history=True)
            o = t["official"]
            note = (f"{filed} new findings from official records; "
                    + "; ".join(f"{k}: {v.get('detail')}" for k, v in o.items()))
        except Exception as exc:  # noqa: BLE001 - reported on the status
            filed, note = 0, f"could not read the register: {exc}"
        t["run"].update(finished=time.time(), filed=filed, note=note,
                        seconds=round(time.time() - started, 1))
        self.store.save()
        return t["run"]

    async def run(self, tenant: str, *, full: bool = False,
                  history: bool = False) -> dict[str, Any]:
        tenant = tenant.upper()
        t = self.store.tenant(tenant)
        started = time.time()
        # Re-armed FIRST: a pass that crashes must not be retried in a tight loop.
        t["next_batch"] = started + self.config.batch_every_s
        kind = "history" if history else "full" if full else "hourly"
        t["run"] = {"kind": kind, "started": started, "done": 0, "total": 0,
                    "filed": 0, "note": "reading the register…"}
        self.store.save()
        try:
            firms = await self.watched(tenant)
        except Exception as exc:  # noqa: BLE001 - reported on the status, retried next hour
            log.warning("pulse_monitor_firms_failed", extra={"tenant": tenant,
                                                             "error": str(exc)})
            t["run"].update(finished=time.time(), note=f"could not read the register: {exc}")
            self.store.save()
            return t["run"]
        for f in firms:
            self.store.firm(tenant, str(f["id"]))["name"] = f.get("name", "")
        filed = 0
        # Once a day, before searching: what was filed is judged again by today's rules.
        if time.time() - float((t.get("recheck") or {}).get("at") or 0) > 86400:
            try:
                await self.recheck(tenant, firms)
            except Exception as exc:  # noqa: BLE001 - a failed re-check never stops a pass
                log.warning("pulse_monitor_recheck_failed", extra={"tenant": tenant,
                                                                   "error": str(exc)})
        filed += await self._official(tenant, firms, history=history)
        # Which firms: all of them (full), or those whose last complete search is older
        # than the refresh interval, oldest first (never-searched first of all).
        def last_ok(f: dict[str, Any]) -> float:
            return float(self.store.firm(tenant, str(f["id"])).get("last_ok") or 0)
        due = sorted(firms, key=last_ok)
        if not full:
            cut = time.time() - self.config.refresh_hours * 3600
            due = [f for f in due if last_ok(f) < cut]
        t["run"].update(total=len(due), note=f"searching {len(due)} firms")
        self.store.save()
        budget = None if full else self.config.google_per_hour
        g0 = self.search.sent(GOOGLE)
        gate = asyncio.Semaphore(CONCURRENCY)
        stopped_for_budget = 0

        async def one(f: dict[str, Any]) -> int:
            nonlocal stopped_for_budget
            async with gate:
                if budget is not None and self.search.sent(GOOGLE) - g0 >= budget:
                    stopped_for_budget += 1
                    return 0
                n = await self._search_firm(
                    tenant, f, self.config.history_days if history else None)
                t["run"]["done"] = int(t["run"].get("done", 0)) + 1
                t["run"]["filed"] = int(t["run"].get("filed", 0)) + n
                # Saved now and then, not per firm: the filed-story memory runs to a few
                # MB, and a crash costs at most a few firms searched again.
                if t["run"]["done"] % 25 == 0:
                    self.store.save()
                return n

        filed += sum(await asyncio.gather(*(one(f) for f in due)))
        used = self.search.sent(GOOGLE) - g0
        deep_note = ""
        if not history and self.analyst is not None:
            looked, found = await self._discover_due(tenant, firms)
            filed += found
            if looked:
                deep_note = f"; the analyst searched {looked} firms itself ({found} findings)"
        took = round(time.time() - started, 1)
        note = (f"{t['run']['done']} of {len(due)} firms searched, {filed} new findings, "
                f"{used} Google searches in {int(took // 60)} min{deep_note}")
        if stopped_for_budget:
            note += (f"; {stopped_for_budget} firms wait for the next hour "
                     f"(Google budget {budget}/h)")
        t["run"].update(finished=time.time(), filed=filed, google=used, seconds=took,
                        note=note, skipped_for_budget=stopped_for_budget)
        if full:
            t["next_batch"] = time.time() + self.config.batch_every_s
        self.store.save()
        log.info("pulse_monitor_pass", extra={"tenant": tenant, "kind": kind,
                                              "firms": len(due), "done": t["run"]["done"],
                                              "filed": filed, "google": used,
                                              "seconds": took,
                                              "waiting": stopped_for_budget})
        return t["run"]

    async def recheck(self, tenant: str,
                      firms: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Judge every story filed for a watched firm again by today's rules: a namesake
        is dismissed and a changed colour re-graded, each with the reason in its payload
        (``recheck``). Nothing is deleted; a desk can restore a dismissed row."""
        tenant = tenant.upper()
        t = self.store.tenant(tenant)
        if self.rows is None or self.update is None:
            return {"note": "re-check not wired"}
        by_id = {str(f["id"]): f for f in (firms if firms is not None
                                           else await self.watched(tenant))}
        checked = dismissed = regraded = restored = failed = 0
        today = datetime.now(desk_tz()).strftime("%Y-%m-%d")
        for row in await self.rows(tenant):
            firm = by_id.get(str(row.get("entity_id")))
            if firm is None:
                continue
            checked += 1
            verdict = rejudge(row, firm)
            if not verdict:
                continue
            payload = {**(row.get("payload") or {}), "rechecked": today}
            if "dismiss" in verdict:
                data: dict[str, Any] = {"is_dismissed": True, "payload": {
                    **payload, "recheck": verdict["dismiss"], "dismissed_by": "recheck"}}
            elif "restore" in verdict:
                sev = verdict["restore"] or str(payload.get("severity") or "")
                payload.pop("dismissed_by", None)
                data = {"is_dismissed": False, "payload": {
                    **payload, "severity": sev or payload.get("severity"),
                    "recheck": "restored: about the firm by today's rules"}}
                if verdict["restore"]:
                    data["signal"] = SIGNAL_OF.get(sev, "AMBER")
            else:
                sev = verdict["regrade"]
                data = {"signal": SIGNAL_OF.get(sev, "AMBER"),
                        "payload": {**payload, "severity": sev, "recheck":
                                    f"re-graded {payload.get('severity')} → {sev} by today's "
                                    "rules"}}
            try:
                await self.update(tenant, row, data)
            except Exception as exc:  # noqa: BLE001 - the next day's re-check retries it
                failed += 1
                log.warning("pulse_monitor_recheck_row_failed",
                            extra={"tenant": tenant, "row": row.get("id"), "error": str(exc)})
                continue
            if "dismiss" in verdict:
                dismissed += 1
            elif "restore" in verdict:
                restored += 1
            else:
                regraded += 1
        t["recheck"] = {"at": time.time(), "checked": checked, "dismissed": dismissed,
                        "regraded": regraded, "restored": restored, "failed": failed}
        self.store.save()
        log.info("pulse_monitor_recheck", extra={"tenant": tenant, **t["recheck"]})
        return t["recheck"]

    async def _search_firm(self, tenant: str, firm: dict[str, Any],
                           lookback_days: int | None = None) -> int:
        """Search one firm (its names, with the adverse words; its people in one more
        query), file what is new, and record whether the search was complete.
        ``lookback_days`` (the history pass) searches that far back whatever was
        searched before."""
        st = self.store.firm(tenant, str(firm["id"]))
        st["last_try"] = time.time()
        today = datetime.now(desk_tz())
        last_ok = float(st.get("last_ok") or 0)
        if lookback_days:
            start = today - timedelta(days=lookback_days)
        else:
            start = (datetime.fromtimestamp(last_ok, desk_tz())
                     - timedelta(days=OVERLAP_DAYS)
                     if last_ok else today - timedelta(days=self.config.window_days))
            start = max(start, today - timedelta(days=self.config.window_days))
        dfrom, dto = start.strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d")
        down: dict[str, str] = {}
        found: list[dict[str, Any]] = []
        refused: list[dict[str, Any]] = []
        name = str(firm.get("name") or "")
        names, short, _aliases = firm_names(firm)
        if not names:
            # Not searched rather than searched badly: the gap is named on the screen and
            # in the digest until someone sets the firm's news names.
            down["News search"] = (f"“{name}” is a common word, so a search finds "
                                   "everything but this firm — set its news names")
        else:
            try:
                arts, sources = await self.search.search_detail(
                    name, dfrom, dto, 80, strict=True, names=names, bulk=True,
                    adverse=self.config.adverse_query)
                # Kept only when it names the firm AS a name, and — found under the short
                # name alone — carries the firm's sector or city.
                found.extend(a for a in arts if about_firm(a, firm, names, short))
                if self.analyst is not None and not lookback_days:
                    # What the name rules refuse they refuse on the headline alone. For
                    # an ADVERSE headline that is not enough to drop it: a reader opens
                    # a few and decides namesake or not, with the reason kept.
                    refused = [a for a in arts
                               if not about_firm(a, firm, names, short)
                               and a.get("severity") in ("UGLY", "BAD")
                               ][:self.analyst.config.refused_shown]
                down.update({s["name"]: s.get("error", "") for s in sources
                             if not s.get("ok") and s.get("name") != "GDELT"})
            except Exception as exc:  # noqa: BLE001 - one firm never ends a pass
                down["all sources"] = str(exc)[:200]
        people = [p for p in (firm.get("people") or []) if str(p.get("name") or "").strip()]
        if people:
            pnames = [str(p["name"]).strip() for p in people]
            # A person is searched with their city — or, for a lead contact with none,
            # the firm's — to narrow a common name to the one who runs this firm.
            ctx = {str(p["name"]).strip(): str(p.get("city") or "").strip()
                   or (str(firm.get("city") or "").strip() if p.get("source") == "lead"
                       else "")
                   for p in people}
            ctx = {k: v for k, v in ctx.items() if v}
            # What else a story must print to be about a LEAD contact rather than a
            # namesake: the firm, or the city. An analyst's own key people are trusted
            # as listed; a name read off a lead is not.
            firm_words = [n for n in [name, str(firm.get("legal_name") or ""),
                                      *names] if n.strip()]
            try:
                parts, sources = await self.search.search_detail(
                    f"people of {name}", dfrom, dto, 60, strict=True, names=pnames,
                    bulk=True, contexts=ctx)
                by_name = {n.casefold(): p for n, p in zip(pnames, people, strict=True)}
                for a in parts:
                    p = by_name.get(str(a.get("matched") or "").casefold()) or {}
                    if p.get("source") == "lead":
                        anchors = [*firm_words, ctx.get(str(p.get("name")), "")]
                        if not any(mentions(a, w) for w in anchors if w.strip()):
                            continue
                    role = str(p.get("role") or "").strip()
                    who = str(a.get("matched") or "")
                    found.append({**a, "about": f"{role} · {who}" if role else who})
                for s in sources:
                    if not s.get("ok") and s.get("name") != "GDELT":
                        down.setdefault(s["name"], s.get("error", ""))
            except Exception as exc:  # noqa: BLE001
                down.setdefault("all sources", str(exc)[:200])
        # A history pass files a year of stories: the rules grade those, and the day's
        # analyst budget is kept for what is new.
        n, failed = await self._file_all(tenant, firm, found, refused=refused,
                                         read=not lookback_days)
        if failed:
            # Not searched until what it found is on file: the firm stays first in line,
            # and the next search files what the Register refused this time.
            down["Register"] = (f"{failed} {'story' if failed == 1 else 'stories'} found "
                                "could not be filed; filed on the next search")
        if down:
            st["down"] = down
        else:
            st["last_ok"] = time.time()
            st["down"] = {}
        st["found"] = len(found)
        return n

    async def _file_all(self, tenant: str, firm: dict[str, Any],
                        articles: list[dict[str, Any]], *,
                        refused: list[dict[str, Any]] | None = None,
                        read: bool = True) -> tuple[int, int]:
        """File what is new for a firm. With the analyst on, each new story is read
        first: what it sets aside is remembered and not filed; what it reads is filed
        with the reading; what it could not read is filed by the rules, saying so.
        ``refused`` are stories the name rules turned down that the reader may still
        accept — never filed unless it does.

        Answers (filed, failed): a story the Register did not take is counted, so the
        caller does not mark the work done — the search, the agent's report, the official
        record that found it is done again, and the story filed then."""
        n = failed = 0
        seen: set[str] = set()
        reader = self.analyst if read else None
        t = self.store.tenant(tenant)
        # What the reader set aside stays aside while there is a reader to answer for
        # it. With the key taken away the rules decide again, as they did before.
        judged = t["judged"]
        events = t["events"].setdefault(str(firm["id"]), [])
        queue = [(a, True) for a in articles]
        if reader is not None:
            queue += [(a, False) for a in refused or []]
        for a, by_rules in queue:
            key = filed_key(tenant, str(firm["id"]), a)
            if key in seen or self.store.was_filed(tenant, key) or (
                    key in judged and (self.analyst is not None or a.get("verdict"))):
                continue
            seen.add(key)
            before = None
            if reader is not None or a.get("verdict"):
                before = copy.deepcopy(events)
                read_as = await self._judge(tenant, firm, key, a, by_rules)
                if read_as is None:
                    continue
                a = read_as
            try:
                await self.file(tenant, key, intel_row(firm, with_evidence(a)))
            except Exception as exc:  # noqa: BLE001 - retried on the next pass
                if before is not None:
                    # An event is the desk's only once its story is on file. Left in
                    # memory, the retry would match it and be set aside as a repeat of
                    # something nobody was told. The reading is kept (``unfiled``), so
                    # the retry is not paid for twice.
                    events[:] = before
                failed += 1
                log.warning("pulse_monitor_file_failed", extra={"tenant": tenant,
                                                                "entity": firm.get("id"),
                                                                "error": str(exc)})
                continue
            t["unfiled"].pop(key, None)
            self.store.mark_filed(tenant, key)
            bucket = (a.get("analyst") or {}).get("bucket")
            if bucket:
                ledger = ana.today_ledger(t, datetime.now(desk_tz()).strftime("%Y-%m-%d"))
                ledger["filed"] = int(ledger.get("filed") or 0) + 1
            if a.get("severity") in ("UGLY", "BAD") and bucket not in ana.HELD_BACK:
                # A firm with something adverse on file is searched by the analyst first.
                fst = self.store.firm(tenant, str(firm["id"]))
                fst["flagged_at"] = time.time()
                if not by_bot(a):
                    # A LEAD for the search agents: the story PULSE found itself (a feed,
                    # its own search, an official record) goes to the next agent run to
                    # be taken further — the primary record, the amounts, what follows.
                    leads = fst.setdefault("leads", [])
                    leads.append({"title": str(a.get("title") or "")[:300],
                                  "url": a.get("url") or "", "when": a.get("when") or "",
                                  "severity": a.get("severity"),
                                  "found_by": a.get("via") or "", "at": time.time()})
                    del leads[:-LEADS_KEPT]
            n += 1
        return n, failed

    async def _judge(self, tenant: str, firm: dict[str, Any], key: str,
                     article: dict[str, Any], by_rules: bool) -> dict[str, Any] | None:
        """One new story through the analyst. Answers the article to file, or None when
        it was set aside (a namesake, routine news, a repeat of an event the desk has).
        A story that arrives already read (the search desk's, the Bot's) needs no reader."""
        t = self.store.tenant(tenant)
        now = datetime.now(desk_tz())
        ledger = ana.today_ledger(t, now.strftime("%Y-%m-%d"))
        events = t["events"].setdefault(str(firm["id"]), [])
        # Read already: by the search desk, or on a pass whose Register write failed.
        verdict = article.get("verdict") or t["unfiled"].get(key)
        if (verdict is None and by_rules and self.analyst is not None
                and self.analyst.config.adverse_only
                and article.get("severity") not in ("UGLY", "BAD")):
            # Positive or policy news: filed by the rules, unread and not marked as a
            # failed read — the paid reader is kept for what can move a grade.
            ledger["not_sent"] = int(ledger.get("not_sent") or 0) + 1
            return article
        if verdict is None:
            who = str(article.get("matched") or "").strip().casefold()
            if who and any(p.get("source") == "lead"
                           and str(p.get("name") or "").strip().casefold() == who
                           for p in firm.get("people") or []):
                # Found under the name of a contact on one of the desk's leads. That
                # name is the desk's own CRM: the story is graded here, by the rules,
                # and the filing says no one read it and why.
                ledger["not_read"] = int(ledger.get("not_read") or 0) + 1
                return ana.not_read(article, "about a contact named on a lead, so it was "
                                             "not sent to the analyst")
            try:
                if self.analyst is None:
                    raise ana.AnalystError("the analyst is not set up (no key)")
                verdict = await self.analyst.read(ledger, self._with_card(tenant, firm),
                                                  article, events)
                _analyst_answered(ledger)
            except Exception as exc:  # noqa: BLE001 - one story never ends a pass
                known = isinstance(exc, ana.AnalystError)
                why = str(exc) if known else "the analyst's answer could not be used"
                ledger["not_read"] = int(ledger.get("not_read") or 0) + 1
                _analyst_failed(ledger, why)
                if not isinstance(exc, ana.BudgetSpentError):
                    log.warning("pulse_analyst_read_failed", extra={
                        "tenant": tenant, "entity": firm.get("id"),
                        "error": why if known else f"{type(exc).__name__}: {exc}"[:200]})
                # Passed by the rules: filed as before, and it SAYS no one read it.
                # Refused by the rules: stays refused, and is offered again next time.
                return ana.not_read(article, why) if by_rules else None
        if verdict["bucket"] == "REJECT":
            why = (verdict.get("identity_basis") if verdict.get("reject_code") == "NAMESAKE"
                   else "") or verdict.get("meaning") or verdict.get("what") or ""
            ana.remember_judged(t, key, firm, article, verdict.get("reject_code") or "", why)
            ledger["rejected"] = int(ledger.get("rejected") or 0) + 1
            t["unfiled"].pop(key, None)
            return None
        if not by_rules and not (verdict.get("identity") == "confirmed"
                                 and verdict.get("read") == "opened"):
            # The name rules refused it, and the reader could not open it and confirm
            # it is this firm. It is not filed against the firm on that — a filed row
            # counts in the firm's grade — and it is listed with what was set aside.
            ana.remember_judged(
                t, key, firm, article, "UNCONFIRMED",
                "refused by the name rules, and the analyst could not confirm it is about "
                "this firm: " + str(verdict.get("identity_basis") or verdict.get("what") or ""))
            ledger["rejected"] = int(ledger.get("rejected") or 0) + 1
            return None
        event, tag = ana.place_event(events, verdict, article, now)
        if tag == "REPEAT":
            ana.remember_judged(t, key, firm, article, "REPEAT",
                                f"another report of an event the desk already has ({event})")
            ledger["repeats"] = int(ledger.get("repeats") or 0) + 1
            t["unfiled"].pop(key, None)
            return None
        # Kept until the Register has the row: a failed write is retried from this
        # reading, not read (and paid for) again.
        t["unfiled"][key] = verdict
        for old in list(t["unfiled"])[:-200]:
            del t["unfiled"][old]
        return ana.apply_verdict(article, verdict, key=event, tag=tag)

    @staticmethod
    def search_window(st: dict[str, Any], first_sweep_days: int,
                      least_days: int) -> tuple[str, str]:
        """(from, to) for a firm's next search. The first search of a firm sweeps a
        month; later ones run from its last good search with a day's overlap — a day or
        two each night, more after a gap, never less than ``least_days``."""
        today = datetime.now(desk_tz())
        ok_at = float(st.get("deep_ok_at") or 0)
        since = (datetime.fromtimestamp(ok_at, desk_tz()) - timedelta(days=1) if ok_at
                 else today - timedelta(days=first_sweep_days))
        since = max(since, today - timedelta(days=first_sweep_days))
        since = min(since, today - timedelta(days=least_days))
        return since.strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d")

    # ------------------------------------------------------------- the outside agent
    # The whole book every day: each firm gets the short daily search over the last day,
    # whether or not its identity is settled (``PULSE_BOT_DAILY_ONLY``). A firm missed for
    # some days is searched from its last good search, at most this far back, at the same
    # cost — so a failed night leaves no hole. An open sweep is worked at this depth too:
    # its whole window, two searches a firm — how the book gets its first 30 days.
    bot_daily_only = False
    DAILY_CATCH_UP_DAYS = 7
    # A quiet firm (see ``resting``) is checked once in this many nights; 1 = every night.
    bot_quiet_every_days = 1
    # Or once a week, on one of these desk weekdays (0 = Monday … 6 = Sunday): the quiet
    # part of the book is read in the last nights of the plan's usage week, when what is
    # left of the week's allowance is known. Set, it overrules ``bot_quiet_every_days``.
    bot_quiet_weekdays: tuple[int, ...] = ()
    # A weekly firm is searched from its last good search with a day's overlap: eight days,
    # more if its night failed. The daily catch-up (seven) would cut that, so it reaches
    # back this far instead.
    WEEKLY_CATCH_UP_DAYS = 14
    # THE WEEKLY DEEP CHECK. Every night up to ``bot_deep_per_night`` firms are handed at
    # the "deep" depth (``bot.DEPTHS``): the firms that matter most once every
    # ``bot_deep_every_days``, everyone else in turn once every ``DEEP_REST_DAYS``. 0 = off.
    bot_deep_per_night = 0
    bot_deep_every_days = 7
    DEEP_REST_DAYS = 30
    DEEP_WINDOW_DAYS = 90
    FLAGGED_DEEP_DAYS = 90

    def deep_priority(self, firm: dict[str, Any], st: dict[str, Any], now: float) -> int:
        """0: a firm we have money out to or a client (the Register's lifecycle); 1: adverse
        news on it in the last three months; 2: the rest of the book."""
        if is_client(firm):
            return 0
        return 1 if float(st.get("flagged_at") or 0) >= now - self.FLAGGED_DEEP_DAYS * 86400 else 2

    def resting(self, firm: dict[str, Any], st: dict[str, Any], now: float) -> bool:
        """Whether a quiet firm's check waits for another night. Quiet: no client of ours,
        no adverse news in three months, no lead, its identity searched at least once. Each
        has its own night in the cycle, so the book is spread evenly; one not checked for a
        whole cycle (a failed run) is due at once, over all the days since."""
        every = self.bot_quiet_every_days
        weekdays = self.bot_quiet_weekdays
        ok_at = float(st.get("deep_ok_at") or 0)
        if ((every <= 1 and not weekdays) or not ok_at or st.get("leads")
                or self.deep_priority(firm, st, now) < 2):
            return False
        day = datetime.fromtimestamp(now, desk_tz()).date()
        today = day.toordinal()
        since = today - datetime.fromtimestamp(ok_at, desk_tz()).date().toordinal()
        pick = zlib.crc32(str(firm["id"]).encode())
        if weekdays:
            # Its own weekday among those named; a week gone by without a check (its
            # night failed) makes it due at once.
            return since < 7 and day.weekday() != weekdays[pick % len(weekdays)]
        return since < every and today % every != pick % every

    def catch_up_days(self) -> int:
        """How far back a daily-depth search may reach after a gap."""
        return self.WEEKLY_CATCH_UP_DAYS if self.bot_quiet_weekdays else self.DAILY_CATCH_UP_DAYS

    def deep_due(self, firm: dict[str, Any], st: dict[str, Any], now: float) -> bool:
        if self.bot_deep_per_night <= 0:
            return False
        every = (self.bot_deep_every_days if self.deep_priority(firm, st, now) < 2
                 else self.DEEP_REST_DAYS)
        return now - float(st.get("deep_full_at") or 0) >= every * 86400

    def deep_window(self, st: dict[str, Any]) -> tuple[str, str]:
        """From the last deep check (a day's overlap), at most three months back."""
        today = datetime.now(desk_tz())
        at = float(st.get("deep_full_at") or 0)
        since = today - timedelta(days=self.DEEP_WINDOW_DAYS)
        if at:
            since = max(since, datetime.fromtimestamp(at, desk_tz()) - timedelta(days=1))
        return since.strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d")

    def deep_status(self, tenant: str, firms: list[dict[str, Any]]) -> dict[str, Any]:
        """For the screen: the firms that get the weekly deep check, and how many had one
        that passed in the last week."""
        now = time.time()
        week = now - 7 * 86400
        top = [f for f in firms
               if self.deep_priority(f, self.store.firm(tenant, str(f["id"])), now) < 2]
        done = [f for f in firms
                if float(self.store.firm(tenant, str(f["id"])).get("deep_full_at") or 0) >= week]
        return {"per_night": self.bot_deep_per_night, "every_days": self.bot_deep_every_days,
                "priority": len(top), "priority_done_7d": sum(1 for f in top if f in done),
                "done_7d": len(done)}

    async def bot_worklist(self, tenant: str, limit: int, *, first_sweep_days: int,
                           least_days: int, lease_s: float, per_night: int = 0,
                           agent: str | None = None,
                           ) -> list[dict[str, Any]]:
        """The next firms for the outside search agent: flagged in the last month first,
        then the never-searched, then whoever was searched longest ago. A firm handed out
        is not handed again for ``lease_s`` unless reported — two runs never search the
        same firm, and one the agent dropped comes back. A firm searched today (by the
        agent or the analyst) is not due again until tomorrow.

        ``per_night`` (0 = no cap) is the most firms handed out in one desk day: each one
        spends the Bot seat's weekly usage, and a seat run dry stops searching for the
        rest of the week. Past it the list is empty, and the night says it was capped.

        ``agent`` (``claude``, ``grok``) books the firms to that agent's current run, and
        a run started with a firm limit gets no more than that: the limit is kept here,
        not left to the agent.

        While that agent has a sweep open (``start_sweep``), it is handed the firms the
        sweep has not covered yet, each at full depth over the sweep's whole window —
        searched today or not — until every watched firm is done."""
        tenant = tenant.upper()
        t = self.store.tenant(tenant)
        now = time.time()
        today = datetime.now(desk_tz()).strftime("%Y-%m-%d")
        month_ago = now - 30 * 86400
        night = self.bot_night(tenant)
        run = self.agent_run(tenant, agent) if agent else None
        sweep = self.sweep_of(tenant, agent) if agent else None
        swept = set(sweep["done"]) if sweep else set()
        deep_sweep = bool(sweep and sweep.get("deep"))
        # A deep sweep is the desk's deliberate order to go through the whole book: the
        # nightly number does not stop it (a run's own firm limit still does).
        if per_night > 0 and not deep_sweep:
            left = per_night - int(night["handed"])
            if left <= 0:
                night["capped"] = per_night
                if run is not None:
                    self._end_run(run, "night_cap")
                self.store.save()
                return []
            limit = min(limit, left)
        if run is not None and int(run.get("cap") or 0) > 0:
            left = int(run["cap"]) - int(run["handed"])
            if left <= 0:
                self._end_run(run, "cap")
                self.store.save()
                return []
            limit = min(limit, left)

        def leads_for(st: dict[str, Any]) -> list[dict[str, Any]]:
            """The firm's leads this agent may take: not a post it found itself — a
            second pair of eyes corroborates, not the same one."""
            return [ld for ld in st.get("leads") or [] if ld.get("not_for") != (agent or "")]
        watched = await self.watched(tenant)
        if sweep is not None and not sweep.get("total"):
            sweep["total"] = len(watched)   # opened by the operator command, offline

        def due(f: dict[str, Any]) -> bool:
            st = self.store.firm(tenant, str(f["id"]))
            if leads_for(st):
                # A fresh lead is taken further whatever else was done today.
                return now - float(st.get("bot_handed_at") or 0) >= lease_s
            if sweep is not None:
                return (str(f["id"]) not in swept
                        and now - float(st.get("bot_handed_at") or 0) >= lease_s)
            ok_at = float(st.get("deep_ok_at") or 0)
            if ok_at and datetime.fromtimestamp(ok_at, desk_tz()).strftime("%Y-%m-%d") == today:
                return False
            if self.resting(f, st, now):
                return False
            return now - float(st.get("bot_handed_at") or 0) >= lease_s

        # Tonight's deep checks: the most important due firms first, up to the night's
        # number (a deep firm handed and not yet reported counts against it). They come
        # before an open sweep's firms too — a sweep is a skim, and a deep check covers
        # the firm for it. A lead is taken further, not checked deeply.
        # A firm whose deep report fell short is owed it, outside the night's number.
        deep_left = max(0, self.bot_deep_per_night - int(night.get("deep_handed") or 0))
        deep_rank: dict[str, int] = {}
        # During a deep sweep every firm it has not covered is a deep check, outside the
        # night's number, most important first.
        if self.bot_deep_per_night > 0 or deep_sweep:
            owed: list[tuple[int, float, str]] = []
            cands: list[tuple[int, float, str]] = []
            for f in watched:
                st = self.store.firm(tenant, str(f["id"]))
                in_sweep = deep_sweep and str(f["id"]) not in swept
                if (leads_for(st) or now - float(st.get("bot_handed_at") or 0) < lease_s
                        or not (in_sweep or self.deep_due(f, st, now))):
                    continue
                rank = (self.deep_priority(f, st, now), float(st.get("deep_full_at") or 0),
                        str(f["id"]))
                (owed if st.get("bot_deep") or in_sweep else cands).append(rank)
            for i, (_, _, fid) in enumerate(sorted(owed) + sorted(cands)[:deep_left]):
                deep_rank[fid] = i
        deep_ids = set(deep_rank)

        def order(f: dict[str, Any]) -> tuple[int, float, float]:
            st = self.store.firm(tenant, str(f["id"]))
            fid = str(f["id"])
            return (0 if leads_for(st) else 1 if fid in deep_ids else
                    2 if float(st.get("flagged_at") or 0) >= month_ago else 3,
                    float(deep_rank.get(fid, 0)), float(st.get("deep_ok_at") or 0))

        def due_or_deep(f: dict[str, Any]) -> bool:
            # A deep check is owed whether or not the daily search ran today.
            return str(f["id"]) in deep_ids or due(f)

        out = []
        for f in sorted((f for f in watched if due_or_deep(f)), key=order)[:limit]:
            st = self.store.firm(tenant, str(f["id"]))
            st["bot_handed_at"] = now
            deep = str(f["id"]) in deep_ids and not leads_for(st)
            in_sweep = deep_sweep and str(f["id"]) not in swept
            if deep:
                if not st.get("bot_deep") and not in_sweep:
                    night["deep_handed"] = int(night.get("deep_handed") or 0) + 1
                st["bot_deep"] = True
            else:
                st.pop("bot_deep", None)
            if deep and in_sweep and sweep is not None:
                # The sweep's window, or the firm's own deep window when that reaches back
                # further (a firm never deep-checked reads three months).
                window = min(self.sweep_window(sweep), self.deep_window(st))
            elif deep:
                window = self.deep_window(st)
            elif sweep is not None:
                window = self.sweep_window(sweep)
            elif self.bot_daily_only:
                window = self.search_window(st, self.catch_up_days(), 1)
            else:
                window = self.search_window(st, first_sweep_days, least_days)
            handed = leads_for(st)
            for ld in handed:
                # Stamped: only the leads handed out are taken when the report comes in.
                ld["handed_at"] = now
            out.append(bot.worklist_entry(self._with_card(tenant, f), window,
                                          sweep is not None or not st.get("deep_ok_at"),
                                          t["events"].get(str(f["id"])) or [],
                                          daily_only=self.bot_daily_only,
                                          leads=handed, deep=deep,
                                          covers=bot.covered(st, t.get("official") or {},
                                                             now)))
        if sweep is not None and not out:
            # Nothing left to hand: every watched firm reported (or one is still out on
            # its lease — the sweep stays open for it).
            ids = {str(f["id"]) for f in watched}
            if ids <= swept:
                sweep["ended_at"] = now
        night["handed"] = int(night["handed"]) + len(out)
        # Said in the digest, so a firm whose night is tomorrow is not called missed.
        night["resting"] = 0 if sweep is not None else sum(
            1 for f in watched if str(f["id"]) not in deep_ids
            and self._waits(f, self.store.firm(tenant, str(f["id"])), now, today))
        if run is not None:
            run["handed"] = int(run["handed"]) + len(out)
            run["last_at"] = now
            if not out:
                self._end_run(run, "done")
        self.store.save()
        return out

    def _waits(self, firm: dict[str, Any], st: dict[str, Any], now: float, today: str) -> bool:
        """Resting, and not checked today either."""
        done = datetime.fromtimestamp(float(st.get("deep_ok_at") or 0), desk_tz())
        return self.resting(firm, st, now) and done.strftime("%Y-%m-%d") != today

    # One record per agent run — started from the screen, or by the agent's own schedule
    # (its first ask opens one). Claude's service reports no tokens per run, so this is
    # what PULSE can count for itself: firms, the searches and pages the agent says it
    # used, the time, and what came of it.
    RUN_IDLE_S = 45 * 60
    RUNS_KEPT = 60

    def agent_run(self, tenant: str, agent: str, *, open_one: bool = True,
                  reporting: bool = False) -> dict[str, Any] | None:
        """The agent's run in progress: its latest, unless ended or quiet for
        ``RUN_IDLE_S``. With ``open_one``, a new run when there is none. ``reporting``:
        a report may still come in just after its run stopped handing out firms (the
        limit was reached while the last firms were being searched) — it belongs to
        that run, not to a new one."""
        t = self.store.tenant(tenant.upper())
        runs = t.setdefault("agent_runs", [])
        now = time.time()
        for r in reversed(runs):
            if r.get("agent") != agent:
                continue
            if (reporting and r.get("ended") in ("cap", "done", "night_cap")
                    and now - float(r.get("last_at") or 0) < self.RUN_IDLE_S):
                return r
            if not r.get("ended_at"):
                if now - float(r.get("last_at") or 0) < self.RUN_IDLE_S:
                    return r
                self._end_run(r, "quiet", at=float(r.get("last_at") or now))
            break
        return self.start_agent_run(tenant, agent, by="schedule") if open_one else None

    # A sweep: every watched firm searched once more at full depth over the last ``days``
    # days, whatever its own window says — after a change to the method, or to look back
    # further than the nightly search does. It is a record here, not a session: the
    # agent's scheduled runs and any started from the screen work through it together.
    def sweep_of(self, tenant: str, agent: str | None) -> dict[str, Any] | None:
        """The agent's open sweep, if any."""
        sw = (self.store.tenant(tenant.upper()).get("sweeps") or {}).get(agent or "")
        return sw if isinstance(sw, dict) and not sw.get("ended_at") else None

    async def start_sweep(self, tenant: str, agent: str, days: int, *,
                          by: str, deep: bool = False) -> dict[str, Any]:
        """Open a sweep for ``agent`` over ``days`` (1–``SWEEP_DAYS_MAX``). An open one
        is replaced: its covered firms are not carried over. ``deep``: see ``open_sweep``."""
        sweep = open_sweep(self.store, tenant, agent, days, by=by,
                           total=len(await self.watched(tenant)), deep=deep)
        self.store.save()
        return sweep

    @staticmethod
    def sweep_window(sweep: dict[str, Any]) -> tuple[str, str]:
        today = datetime.now(desk_tz())
        since = datetime.fromtimestamp(float(sweep["started_at"]), desk_tz()) - timedelta(
            days=int(sweep["days"]))
        return since.strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d")

    def sweeps(self, tenant: str) -> dict[str, Any]:
        """Each agent's latest sweep, open or ended, with its progress."""
        out = {}
        for agent, sw in (self.store.tenant(tenant.upper()).get("sweeps") or {}).items():
            if isinstance(sw, dict):
                out[agent] = {k: v for k, v in sw.items() if k not in ("done", "tries")} | {
                    "covered": len(sw.get("done") or []), "open": not sw.get("ended_at")}
        return out

    def start_agent_run(self, tenant: str, agent: str, *, by: str, cap: int = 0,
                        session_url: str = "") -> dict[str, Any]:
        t = self.store.tenant(tenant.upper())
        runs = t.setdefault("agent_runs", [])
        now = time.time()
        run: dict[str, Any] = {
            "id": f"{agent}-{int(now)}", "agent": agent, "by": by, "cap": int(cap),
            "started_at": now, "last_at": now, "ended_at": 0.0, "ended": "",
            "session_url": session_url, "handed": 0, "reported": 0, "searches": 0,
            "pages": 0, "filed": 0, "held": 0, "already_on_file": 0, "shallow": 0,
            "leads": 0, "social": 0, "social_refused": 0, "to_read": 0, "read": 0,
            "regraded": 0, "set_aside": 0, "failed": 0}
        runs.append(run)
        del runs[:-self.RUNS_KEPT]
        self.store.save()
        return run

    @staticmethod
    def _end_run(run: dict[str, Any], why: str, *, at: float | None = None) -> None:
        if not run.get("ended_at"):
            run["ended_at"] = at if at is not None else time.time()
            run["ended"] = why

    def agent_runs(self, tenant: str, limit: int = 20) -> list[dict[str, Any]]:
        """Newest first, each closed if it has gone quiet; minutes from start to the
        last call."""
        t = self.store.tenant(tenant.upper())
        now = time.time()
        out = []
        closed = False
        for r in reversed(t.get("agent_runs") or []):
            if not r.get("ended_at") and now - float(r.get("last_at") or 0) >= self.RUN_IDLE_S:
                self._end_run(r, "quiet", at=float(r.get("last_at") or now))
                closed = True
            end = float(r.get("ended_at") or 0) or now
            out.append({"leads": 0, "social": 0, "social_refused": 0, "to_read": 0,
                        "read": 0, "regraded": 0, "set_aside": 0, "failed": 0,
                        "opened": 0, "deep": 0, "deep_ok": 0, **r,
                        "running": not r.get("ended_at"),
                        "minutes": round(max(0.0, end - float(r["started_at"])) / 60, 1)})
            if len(out) >= limit:
                break
        if closed:
            # Written only when a run was closed: the screen polls this, and the whole
            # memory (a few MB) written every few seconds held the loop for nothing.
            self.store.save()
        return out

    def bot_night(self, tenant: str) -> dict[str, Any]:
        """Tonight's work by the outside search agent (the desk's day): firms handed out
        and reported, stories filed, held, and already on file; ``capped`` when the
        nightly allowance stopped it. Yesterday's is kept for the morning digest."""
        t = self.store.tenant(tenant.upper())
        today = datetime.now(desk_tz()).strftime("%Y-%m-%d")
        night = t.get("bot_night")
        if not isinstance(night, dict) or night.get("date") != today:
            if isinstance(night, dict) and night.get("date"):
                t["bot_night_before"] = night
            night = t["bot_night"] = {"date": today, "handed": 0, "reported": 0,
                                      "filed": 0, "held": 0, "already_on_file": 0,
                                      "capped": 0, "last_at": 0.0}
        return night

    async def bot_findings(self, tenant: str, entity_id: str, raw: dict[str, Any],
                           client: Any, *, source: str = "Grok Bot",
                           agent: str | None = None, only_file: bool = False,
                           ) -> dict[str, Any] | None:
        """The agent's report for one firm: links opened by PULSE, then filed like the
        analyst's own findings. None when it is not a watched firm of this tenant.

        ``only_file``: stories brought over from another desk's report, not a search of
        this firm. They are checked and filed the same way, and the firm's own search
        record — its depth, its window, its leads, the night's count — is left alone, or
        the next search would think the firm had just been looked at."""
        tenant = tenant.upper()
        firm = next((f for f in await self.watched(tenant) if str(f["id"]) == entity_id),
                    None)
        if firm is None:
            return None
        if only_file:
            return await self._file_found(tenant, firm, raw, client, source)
        st = self.store.firm(tenant, entity_id)
        # The depth the worklist gave this firm (``bot.worklist_entry``). A full-depth report
        # is measured against the full method — for the record and the agent's own answer,
        # never to hold anything back: every story goes to the Register as usual.
        sweep = self.sweep_of(tenant, agent) if agent else None
        deep = bool(st.pop("bot_deep", False))
        # The leads handed out WITH this firm (stamped by ``bot_worklist``): a lead filed
        # after the hand-out — by the live channel, an e-mailed sweep — was never seen by
        # this agent, and stays for the next one.
        mine = [ld for ld in st.get("leads") or []
                if ld.get("handed_at") and ld.get("not_for") != (agent or "")]
        full = deep or not self.bot_daily_only and not mine and (
            sweep is not None or not (st.get("card") and st.get("deep_ok_at")))
        with_card = self._with_card(tenant, firm)
        found = await bot.accept(client, raw, with_card, source=source)
        # A daily report carries no card of its own: the names are the settled card's.
        card = found["card"] or with_card.get("card")
        people = bot.people_of(with_card, card if isinstance(card, dict) else None)
        language = bot.state_language(with_card, found["card"])
        # A daily report is measured too, against its own short list (the languages, the
        # promoters by name): unmeasured, a night of one search a firm read as a full one.
        # A lead is worked to its own list, and a sweep's long window at two searches a
        # firm: neither is a daily check, and neither is held to one.
        plain = not full and sweep is None and not mine
        depth = (bot.grade(found["searched"], people, deep=deep, language=language)
                 if full else bot.grade_daily(found["searched"], people, language=language)
                 if plain else {"ok": True, "missing": []})
        card_note = ""
        if found["card"] and not take_card(st, found["card"]):
            card_note = (f"The identity card sent (confidence {found['card'].get('confidence')})"
                         " was kept as a candidate: the one on file is more certain.")
        # A story the desk already has (filed by the nightly search, or set aside with a
        # reason) is not filed again — and is answered as such, not counted as held: the
        # agent and the log must be able to tell "a person will check" from "known".
        judged = self.store.tenant(tenant)["judged"]
        fresh = [a for a in found["items"] if not self._known(tenant, entity_id, a, judged)]
        n, not_filed = await self._file_all(tenant, firm, fresh, read=False)
        already = len(found["items"]) - len(fresh)
        now = time.time()
        st.pop("bot_handed_at", None)
        handed_leads = 0
        if not not_filed:
            # The leads handed with this firm are taken: a later one arrives on its own.
            st["leads"] = [ld for ld in st.get("leads") or [] if ld not in mine]
            handed_leads = len(mine)
        # A post on LinkedIn or X rests on one agent's reading: the OTHER agent is handed
        # it as a lead to corroborate (or contradict) on its next run — no person needed.
        for a in fresh:
            if a.get("channel") and self._known(tenant, entity_id, a, judged):
                st.setdefault("leads", []).append({
                    "title": str(a.get("title") or "")[:300], "url": a.get("url") or "",
                    "when": a.get("when") or "", "severity": a["verdict"].get("bucket"),
                    "found_by": a.get("via") or "", "at": time.time(),
                    "corroborate": True, "not_for": agent or ""})
                del st["leads"][:-LEADS_KEPT]
        level = "deep" if deep else "full" if full else "daily"
        if not_filed:
            # The report is not the firm's search until what it found is on file: no
            # marker moves (its window, its deep check, the sweep, its leads), and the
            # agent is told to report it again.
            if deep:
                st["bot_deep"] = True
        else:
            st["deep_ok_at"] = now
            if deep and depth["ok"]:
                st["deep_full_at"] = now
            elif deep:
                # Short of a deep check: owed still, and handed at that depth again.
                st["bot_deep"] = True
        st["deep"] = {"at": now, "ok": not not_filed, "via": source, "depth": level,
                      "depth_ok": depth["ok"], "missing": depth["missing"],
                      "found": len(found["items"]), "filed": n, "already_on_file": already,
                      "unlinked": found["unlinked"], "links": found["checks"],
                      "searched": found["searched"], "namesakes": found["namesakes"],
                      **({"not_filed": not_filed} if not_filed else {})}
        held = sum(1 for a in fresh if a["verdict"]["bucket"] == "VERIFY")
        night = self.bot_night(tenant)
        # Firms, not reports: PULSE asks for a short report again, and a firm reported
        # twice is one firm swept. The ids are kept for the night (a list: the JSON stays
        # plain), and ``reported`` is how many.
        swept_ids = night.setdefault("reported_ids", [])
        first_report = not not_filed and entity_id not in swept_ids
        if first_report:
            swept_ids.append(entity_id)
        night["reported"] = len(swept_ids)
        for k, v in (("filed", n), ("held", held), ("not_filed", not_filed),
                     ("already_on_file", already), ("shallow", 0 if depth["ok"] else 1),
                     ("leads", handed_leads)):
            night[k] = int(night.get(k) or 0) + v
        by = night.setdefault("by", {})
        if first_report:
            by[source] = int(by.get(source) or 0) + 1
        night["last_at"] = time.time()
        if sweep is not None and not not_filed:
            if deep and depth["ok"] and entity_id in (sweep.get("short") or []):
                sweep["short"].remove(entity_id)
            if entity_id not in sweep["done"]:
                if not sweep.get("deep") or (deep and depth["ok"]):
                    sweep["done"].append(entity_id)
                elif deep:
                    tries = sweep.setdefault("tries", {})
                    tries[entity_id] = int(tries.get(entity_id) or 0) + 1
                    if tries[entity_id] >= DEEP_SWEEP_TRIES:
                        sweep["done"].append(entity_id)
                        sweep.setdefault("short", []).append(entity_id)
        if agent:
            run = self.agent_run(tenant, agent, reporting=True)
            if run is not None:
                searches, pages = bot.searched_counts(found["searched"])
                social = sum(1 for a in found["items"] if a.get("channel"))
                for k, v in (("reported", 1), ("filed", n), ("held", held),
                             ("not_filed", not_filed),
                             ("already_on_file", already), ("searches", searches),
                             ("pages", pages), ("shallow", 0 if depth["ok"] else 1),
                             ("leads", handed_leads), ("social", social),
                             ("deep", 1 if deep else 0),
                             ("deep_ok", 1 if deep and depth["ok"] else 0),
                             ("social_refused", len(found["social_refused"]))):
                    run[k] = int(run.get(k) or 0) + v
                run["last_at"] = time.time()
        self.store.save()
        out = {"filed": n, "found": len(found["items"]), "already_on_file": already,
               "unlinked": found["unlinked"], "links": found["checks"], "held": held,
               "depth": level, "depth_ok": depth["ok"]}
        out.update(_cut_answer(found))
        if found["not_taken"]:
            out["items_not_taken"] = found["not_taken"]
        if card_note:
            out["identity_card"] = card_note
        if not depth["ok"]:
            out["missing"] = depth["missing"]
        if not_filed:
            out["not_filed"] = not_filed
            out["message"] = (f"Not filed: {not_filed} of the stories could not be written to "
                              "the desk's register just now. Nothing about this firm is marked "
                              "done — report this firm again.")
        elif not depth["ok"]:
            what = "deep check" if deep else "full method" if full else "daily check"
            out["message"] = (f"Filed. Short of the {what}: "
                              + "; ".join(str(m) for m in depth["missing"])
                              + ". Search the missing parts and report this firm again.")
        return out

    async def _file_found(self, tenant: str, firm: dict[str, Any], raw: dict[str, Any],
                          client: Any, source: str) -> dict[str, Any]:
        """Stories from another desk's report, checked and filed; nothing else is touched."""
        raw = {k: v for k, v in raw.items() if k != "identity_card"}
        found = await bot.accept(client, raw, self._with_card(tenant, firm), source=source)
        judged = self.store.tenant(tenant)["judged"]
        fresh = [a for a in found["items"]
                 if not self._known(tenant, str(firm["id"]), a, judged)]
        n, not_filed = await self._file_all(tenant, firm, fresh, read=False)
        self.store.save()
        return {"filed": n, "found": len(found["items"]),
                "already_on_file": len(found["items"]) - len(fresh),
                "unlinked": found["unlinked"], "links": found["checks"],
                "held": sum(1 for a in fresh if a["verdict"]["bucket"] == "VERIFY"),
                **({"items_not_taken": found["not_taken"]} if found["not_taken"] else {}),
                **_cut_answer(found),
                **({"not_filed": not_filed,
                    "message": f"Not filed: {not_filed} of the stories could not be written "
                               "to the desk's register just now — report them again."}
                   if not_filed else {}),
                "only_file": True}

    # ------------------------------------------------------------------ reading
    async def reading_queue(self, tenant: str, agent: str, limit: int, *,
                            days: int = rd.READ_DAYS,
                            lease_s: float = rd.READ_LEASE_S) -> list[dict[str, Any]]:
        """The next stories PULSE filed unread, for ``agent`` to read: adverse first,
        then the newest, from the last ``days``. Each is leased to the agent so another
        run does not read it too; one not answered comes back after the lease."""
        tenant = tenant.upper()
        if self.rows is None:
            return []
        t = self.store.tenant(tenant)
        r = rd.state(t)
        now = time.time()
        since = (datetime.now(desk_tz()) - timedelta(
            days=max(1, min(int(days), rd.READ_DAYS_MAX)))).strftime("%Y%m%d")
        by_id = {str(f["id"]): f for f in await self.watched(tenant)}
        due = []
        for row in await self.rows(tenant):
            sid = str(row.get("id") or "")
            firm = by_id.get(str(row.get("entity_id")))
            if (firm is None or not sid or not rd.unread(row) or sid in r["done"]
                    or rd.day_of(row) < since):
                continue
            lease = r["leased"].get(sid) or {}
            if now - float(lease.get("at") or 0) < lease_s:
                continue
            due.append((row, firm))
        adverse = ("UGLY", "BAD")
        # Adverse first; the newest first within each.
        due.sort(key=lambda rf: (
            0 if (rf[0].get("payload") or {}).get("severity") in adverse else 1,
            -int(rd.day_of(rf[0]) or 0) if rd.day_of(rf[0]).isdigit() else 0))
        out = []
        for row, firm in due[:max(1, min(int(limit), rd.READ_MAX))]:
            r["leased"][str(row["id"])] = {"at": now, "agent": agent}
            out.append(rd.queue_item(row, self._with_card(tenant, firm),
                                     t["events"].get(str(firm["id"])) or []))
        # Leases long past are forgotten: the story is due again, or was read.
        for sid in [k for k, v in r["leased"].items() if now - float(v.get("at") or 0)
                    > 7 * 86400]:
            del r["leased"][sid]
        run = self.agent_run(tenant, agent) if agent else None
        if run is not None:
            run["to_read"] = int(run.get("to_read") or 0) + len(out)
            run["last_at"] = now
        self.store.save()
        return out

    async def file_readings(self, tenant: str, agent: str, readings: list[dict[str, Any]],
                            client: Any) -> dict[str, Any]:
        """The agent's verdicts on stories from ``reading_queue``, each applied to its
        Register row as the analyst's reading would have been: re-graded with the
        reading kept, or set aside (a namesake, routine noise, a repeat of an event the
        desk has) — dismissed with the reason, never deleted. Answers each story's
        outcome; one that could not be applied says why and is offered again."""
        tenant = tenant.upper()
        if self.rows is None or self.update is None:
            return {"applied": 0, "results": [], "note": "reading is not wired here"}
        t = self.store.tenant(tenant)
        r = rd.state(t)
        rows = {str(row.get("id")): row for row in await self.rows(tenant)}
        by_id = {str(f["id"]): f for f in await self.watched(tenant)}
        now = datetime.now(desk_tz())
        results: list[dict[str, Any]] = []
        counts = {"read": 0, "regraded": 0, "set_aside": 0, "failed": 0, "opened": 0,
                  "refused": 0}
        for raw in readings:
            sid = str(raw.get("story") or "")
            row = rows.get(sid)
            firm = by_id.get(str((row or {}).get("entity_id")))
            if row is None or firm is None or not rd.unread(row) or sid in r["done"]:
                why = ("already read" if sid in r["done"] or (row is not None and not rd.unread(
                    row)) else "not a story from the reading queue")
                results.append({"story": sid, "ok": False, "error": why})
                continue
            lease = r["leased"].get(sid) or {}
            if lease.get("agent") != agent:
                # Only the agent the story was handed to answers for it: a key that can
                # report is not a licence to dismiss any unread story on the desk.
                results.append({"story": sid, "ok": False, "error": (
                    "not handed to you — leased to another reader" if lease else
                    "not handed to you — ask for the reading queue first")})
                counts["refused"] += 1
                continue
            article = article_of(row)
            story_url = str(article.get("url") or "")
            sites: set[str] = set()
            ev = str(raw.get("evidence_url") or "")
            if ev and ana._site(ana._host(ev)) != ana._site(ana._host(story_url)):
                # A link to another page is kept only when PULSE opens it and finds the
                # firm named there, as with the agents' own finds.
                ok, _why = await bot.check_link(client, ev, firm)
                if ok:
                    sites.add(ana._site(ana._host(ev)))
            try:
                verdict = ana.clean_verdict(raw, sites, story_url, rd.reader_name(agent))
            except ana.AnalystError as exc:
                results.append({"story": sid, "ok": False, "error": str(exc)})
                counts["failed"] += 1
                continue
            payload = dict(row.get("payload") or {})
            events = t["events"].setdefault(str(firm["id"]), [])
            before = copy.deepcopy(events)
            stamp = now.strftime("%Y-%m-%d")
            if verdict["bucket"] == "REJECT" and verdict.get("confidence") == "low":
                # Taking a story off the screen on a guess hides it from everyone: a
                # low-confidence "not ours" stays on screen, screened, with the reason.
                verdict["bucket"] = "SCREENED"
                verdict["meaning"] = ("possibly not about the firm (low confidence): "
                                      + str(verdict.get("identity_basis")
                                            or verdict.get("meaning") or ""))[:400]
            data: dict[str, Any]
            # A story set aside is remembered as the analyst's are (``judged``), with the
            # grade the rules gave it: the digest lists rules-adverse stories set aside,
            # so a person can see a wrong call.
            aside: tuple[str, str] | None = None
            if verdict["bucket"] == "REJECT":
                why = (verdict.get("identity_basis") if verdict.get("reject_code") == "NAMESAKE"
                       else "") or verdict.get("meaning") or verdict.get("what") or ""
                outcome = f"set aside: {verdict.get('reject_code') or 'REJECT'}"
                aside = (str(verdict.get("reject_code") or "REJECT"),
                         f"{rd.reader_name(agent)}: {why}")
                data = {"is_dismissed": True, "payload": {
                    **payload, "dismissed_by": "reader", "read_by": agent, "read_on": stamp,
                    "set_aside": f"{verdict.get('reject_code') or 'REJECT'}: {why}"[:300],
                    "reading": rd.kept(verdict)}}
            else:
                key, tag = ana.place_event(events, verdict, article, now)
                if tag == "REPEAT":
                    outcome = "set aside: REPEAT"
                    aside = ("REPEAT", f"another report of an event the desk already has ({key})")
                    data = {"is_dismissed": True, "payload": {
                        **payload, "dismissed_by": "reader", "read_by": agent,
                        "read_on": stamp, "reading": rd.kept(verdict), "set_aside":
                            f"REPEAT: another report of an event the desk already has ({key})"}}
                else:
                    read = ana.apply_verdict(article, verdict, key=key, tag=tag)
                    sev = str(read["severity"])
                    outcome = (f"re-graded {payload.get('severity')} → {sev}"
                               if sev != payload.get("severity") else f"read: {sev}")
                    data = {"signal": SIGNAL_OF.get(sev, "AMBER"), "payload": {
                        **payload, "severity": sev, "category": read.get("category"),
                        "analyst": read["analyst"], "read_by": agent, "read_on": stamp}}
            try:
                await self.update(tenant, row, data)
            except Exception as exc:  # noqa: BLE001 - offered again on the next ask
                events[:] = before
                r["leased"].pop(sid, None)
                counts["failed"] += 1
                log.warning("pulse_reading_update_failed",
                            extra={"tenant": tenant, "row": sid, "error": str(exc)[:200]})
                results.append({"story": sid, "ok": False,
                                "error": "the Register did not take it; it is offered again"})
                continue
            rd.remember_read(r, sid)
            if aside is not None:
                ana.remember_judged(t, filed_key(tenant, str(firm["id"]), article), firm,
                                    article, aside[0], aside[1])
            counts["read"] += 1
            if verdict.get("read") == "opened":
                counts["opened"] += 1
            if outcome.startswith("set aside"):
                counts["set_aside"] += 1
            elif outcome.startswith("re-graded"):
                counts["regraded"] += 1
            if data.get("signal") in ("RED", "AMBER") and not data.get("is_dismissed") and (
                    verdict["bucket"] not in ana.HELD_BACK):
                # Read as adverse: the firm is searched first on the next run.
                self.store.firm(tenant, str(firm["id"]))["flagged_at"] = time.time()
            done: dict[str, Any] = {"story": sid, "ok": True, "outcome": outcome}
            if verdict.get("cut"):
                done["cut"] = ana.cut_note(verdict)
            results.append(done)
        run = self.agent_run(tenant, agent, reporting=True) if agent else None
        if run is not None:
            for k, v in counts.items():
                run[k] = int(run.get(k) or 0) + v
            run["last_at"] = time.time()
        self.store.save()
        log.info("pulse_reading_filed", extra={"tenant": tenant, "agent": agent, **counts})
        answer = {"applied": counts["read"], **counts, "results": results}
        if counts["read"] and counts["opened"] * 2 < counts["read"]:
            # A reading is worth what was read: most of these were judged on the headline.
            answer["message"] = (f"{counts['read'] - counts['opened']} of {counts['read']} were "
                                 "judged on the headline alone. Open each story and read it "
                                 "before judging; say \"read\": \"opened\" only when you did.")
        return answer

    def _known(self, tenant: str, entity_id: str, article: dict[str, Any],
               judged: dict[str, Any]) -> bool:
        """The desk has this story for this firm already: on file, or set aside."""
        key = filed_key(tenant, entity_id, article)
        return self.store.was_filed(tenant, key) or key in judged

    async def grok_mail(self, tenant: str, message_id: str, sent_by: str, text: str,
                        client: Any) -> dict[str, Any] | None:
        """One e-mail from the Grok app's scheduled sweep (``grokmail``). None when it
        carries no sweep block: an ordinary e-mail, the mail reader goes on with it.
        Otherwise what was filed, also kept on the status so a broken or cut-off answer is
        seen. An e-mail is read once, whichever mailbox it lands in. A firm the answer does
        not mention is left as it was: not searched."""
        block = grokmail.read_block(text)
        if block is None:
            return None
        tenant = tenant.upper()
        t = self.store.tenant(tenant)
        gm = t.setdefault("grokmail", {"seen": [], "emails": 0})
        if message_id and message_id in gm["seen"]:
            return {"already": True}
        by_ref = {grokmail.ref_of(str(f["id"])): f for f in await self.watched(tenant)}
        per: dict[str, list[dict[str, Any]]] = {}
        unknown = 0
        for ev in block["events"]:
            if ev["ref"] in by_ref:
                per.setdefault(ev["ref"], []).append(ev)
            else:
                unknown += 1
        for ref in block["nothing"]:
            if ref in by_ref:
                per.setdefault(ref, [])
            else:
                unknown += 1
        filed = held = found = not_filed = 0
        for ref, events in per.items():
            # An e-mail cannot be asked for the rest: all of a firm's events are taken, a
            # report's worth at a time. Only the first counts as the firm's search.
            for at in range(0, max(len(events), 1), bot.MAX_ITEMS):
                out = await self.bot_findings(
                    tenant, str(by_ref[ref]["id"]),
                    {"items": events[at:at + bot.MAX_ITEMS]}, client,
                    source=grokmail.SOURCE, only_file=at > 0)
                if out:
                    filed += out["filed"]
                    held += out["held"]
                    found += out["found"]
                    not_filed += int(out.get("not_filed") or 0)
        report = {"at": time.time(), "from": sent_by[:120], "firms": len(per),
                  "events": len(block["events"]), "found": found, "filed": filed,
                  "held": held, "unknown_codes": unknown, "broken_lines": block["broken"],
                  "truncated": block["truncated"], "not_filed": not_filed}
        if message_id and not not_filed:
            # An e-mail whose stories the Register did not all take is read again on the
            # next pass (what was filed is known by then, and not filed twice).
            gm["seen"] = [*gm["seen"], message_id][-500:]
        gm["emails"] = int(gm.get("emails") or 0) + 1
        gm["last"] = report
        self.store.save()
        log.info("pulse_grok_mail", extra={"tenant": tenant, **{
            k: v for k, v in report.items() if k not in ("at", "from")}})
        return report

    def _with_card(self, tenant: str, firm: dict[str, Any]) -> dict[str, Any]:
        """The firm with the identity the news desk resolved for it earlier, if any."""
        card = self.store.firm(tenant, str(firm["id"])).get("card")
        return {**firm, "card": card} if isinstance(card, dict) else firm

    # ------------------------------------------------------------- the search desk
    async def _discover(self, tenant: str, firm: dict[str, Any], *, nightly: bool) -> int:
        """Send the analyst to search for one firm; file what it brings back. The
        outcome — what it tried, what it set aside, or why it could not — is kept on the
        firm, so "nothing found" is never confused with "not looked". A search asked
        for from the screen is held to the search desk's share of the day's budget like
        the night's own, so the reader is never left without one."""
        assert self.analyst is not None
        t = self.store.tenant(tenant)
        st = self.store.firm(tenant, str(firm["id"]))
        ledger = ana.today_ledger(t, datetime.now(desk_tz()).strftime("%Y-%m-%d"))
        if float(ledger.get("usd") or 0) >= self.analyst.config.daily_usd * DISCOVER_SHARE:
            # ``at`` is left as it was: a search that did not run is not a look.
            st["deep"] = {**(st.get("deep") or {}), "ok": False,
                          "note": "the search desk's share of today's analyst budget is "
                                  "spent — the rest is kept for reading new stories"}
            return 0
        events = t["events"].setdefault(str(firm["id"]), [])
        cfg = self.analyst.config
        ok_at = float(st.get("deep_ok_at") or 0)
        since, _ = self.search_window(st, cfg.first_sweep_days, cfg.discover_window_days)
        try:
            found = await self.analyst.discover(
                ledger, self._with_card(tenant, firm), events,
                stop_at_usd=cfg.daily_usd * DISCOVER_SHARE,
                since=since)
        except Exception as exc:  # noqa: BLE001 - one firm never ends a pass
            known = isinstance(exc, ana.AnalystError)
            why = str(exc) if known else "the analyst's answer could not be used"
            if not isinstance(exc, ana.BudgetSpentError):
                _analyst_failed(ledger, why)
            # ``deep_ok_at`` is NOT moved: the next search covers this one's window too.
            st["deep"] = {"at": time.time(), "ok": False, "note": why[:200]}
            if not isinstance(exc, ana.BudgetSpentError):
                log.warning("pulse_analyst_search_failed", extra={
                    "tenant": tenant, "entity": firm.get("id"),
                    "error": why if known else f"{type(exc).__name__}: {exc}"[:200]})
            return 0
        _analyst_answered(ledger)
        if found.get("card"):
            # Which registered company this is, as the news desk worked it out — kept
            # for every later reading, and shown so a person can correct a wrong one.
            take_card(st, found["card"])
        n, failed = await self._file_all(tenant, firm, found["items"])
        if failed:
            # Not a search done until what it found is on file: ``deep_ok_at`` stays, so
            # the next search covers this window again and files what was refused.
            st["deep"] = {"at": time.time(), "ok": False, "found": len(found["items"]),
                          "filed": n, "not_filed": failed,
                          "note": f"{failed} of the stories found could not be filed in the "
                                  "Register; searched again next time"}
            return n
        st["deep_ok_at"] = time.time()
        st["deep"] = {"at": time.time(), "ok": True, "found": len(found["items"]), "filed": n,
                      "window": found.get("window"), "first_sweep": not ok_at,
                      "unlinked": found.get("unlinked", 0), "desks": found.get("desks") or {},
                      "searched": found["searched"], "namesakes": found["namesakes"]}
        # The nightly count is the night's own: a search asked for from the screen
        # does not use it up.
        count = "deep" if nightly else "asked"
        ledger[count] = int(ledger.get(count) or 0) + 1
        return n

    async def _discover_due(self, tenant: str, firms: list[dict[str, Any]]) -> tuple[int, int]:
        """Tonight's share of the analyst's own searching: firms with something adverse
        on file in the last month first, then whoever it looked into longest ago.
        Stops at the nightly count, and at its share of the day's budget so the reader
        is never left without one. Answers (firms looked into, findings filed)."""
        assert self.analyst is not None
        cfg = self.analyst.config
        t = self.store.tenant(tenant)
        ledger = ana.today_ledger(t, datetime.now(desk_tz()).strftime("%Y-%m-%d"))
        left = cfg.discover_per_night - int(ledger.get("deep") or 0)
        if left <= 0:
            return 0, 0
        month_ago = time.time() - 30 * 86400

        def order(f: dict[str, Any]) -> tuple[int, float]:
            st = self.store.firm(tenant, str(f["id"]))
            # Flagged firms first; then the never-searched (their month's sweep is due);
            # then whoever was last searched longest ago.
            return (0 if float(st.get("flagged_at") or 0) >= month_ago else 1,
                    float(st.get("deep_ok_at") or 0))

        gate = asyncio.Semaphore(2)
        looked = 0

        async def one(f: dict[str, Any]) -> int:
            nonlocal looked
            async with gate:
                # Read afresh: a pass that crosses midnight is on a new day's ledger.
                today = ana.today_ledger(t, datetime.now(desk_tz()).strftime("%Y-%m-%d"))
                if float(today.get("usd") or 0) >= cfg.daily_usd * DISCOVER_SHARE:
                    return 0
                looked += 1
                return await self._discover(tenant, f, nightly=True)

        found = sum(await asyncio.gather(*(one(f) for f in sorted(firms, key=order)[:left])))
        return looked, found

    async def _official(self, tenant: str, firms: list[dict[str, Any]], *,
                        history: bool) -> int:
        """Read SEBI and IBBI once, match every firm, file what is new."""
        t = self.store.tenant(tenant)
        client = await self.search.http()
        records: list[dict[str, Any]] = []
        # Where ICRA's walk reached: kept only once every rationale it matched is on file.
        icra_next: list[int] = []
        sources: list[tuple[str, Callable[[], Awaitable[tuple[list[dict[str, Any]], str]]]]] = []

        async def sebi() -> tuple[list[dict[str, Any]], str]:
            recs = await official.fetch_sebi(client)
            return recs, f"{len(recs)} enforcement items in the feed"

        async def ibbi() -> tuple[list[dict[str, Any]], str]:
            # The history once a day, unasked: ~100 polite requests, a few minutes, no
            # Google — a firm added today is checked against ~19 months of insolvencies
            # by tomorrow (100 pages reached back to March 2025 on 16 Oct 2026). Every
            # other batch reads the newest pages.
            deep = history or time.time() - float(t.get("ibbi_deep_at") or 0) > 86400
            pages = self.config.ibbi_history_pages if deep else self.config.ibbi_pages
            recs, read = await official.fetch_ibbi(client, pages)
            if deep and read:
                t["ibbi_deep_at"] = time.time()
            return recs, f"{len(recs)} announcements from {read} of {pages} pages"

        async def nse() -> tuple[list[dict[str, Any]], str]:
            # The last two days each hour; a fortnight with the daily deep read.
            days = 14 if (history or time.time() - float(t.get("nse_deep_at") or 0)
                          > 86400) else 2
            recs = await official.fetch_nse(client, days)
            if days > 2:
                t["nse_deep_at"] = time.time()
            return recs, f"{len(recs)} adverse filings in the last {days} days"

        async def crisil() -> tuple[list[dict[str, Any]], str]:
            # About 70 actions a working day: 400 is the last week; 1,500 once a day.
            deep = history or time.time() - float(t.get("crisil_deep_at") or 0) > 86400
            recs = await ratings.fetch_crisil(client, 1500 if deep else 400)
            if deep:
                t["crisil_deep_at"] = time.time()
            adverse = sum(1 for r in recs if r["severity"] != "GOOD")
            return recs, f"{len(recs)} rating actions read, {adverse} adverse"

        async def icra() -> tuple[list[dict[str, Any]], str]:
            after = int(t.get("icra_last") or 0)
            recs, last, gaps = await ratings.fetch_icra(client, after)
            icra_next.append(last)
            return recs, (f"{len(recs)} new rationales (to no. {last})"
                          + "".join(f"; {g}" for g in gaps))

        async def care() -> tuple[list[dict[str, Any]], str]:
            deep = history or time.time() - float(t.get("care_deep_at") or 0) > 86400
            recs = await ratings.fetch_care(client, 8 if deep else 2)
            if deep:
                t["care_deep_at"] = time.time()
            return recs, f"{len(recs)} ratings from {8 if deep else 2} pages"

        if self.config.sebi:
            sources.append(("SEBI", sebi))
        if self.config.ibbi:
            sources.append(("IBBI", ibbi))
        if self.config.nse:
            sources.append(("NSE", nse))
        if self.config.ratings:
            sources += [("CRISIL", crisil), ("ICRA", icra), ("CARE", care)]
        for name, fetch in sources:
            try:
                recs, detail = await fetch()
                records.extend(recs)
                t["official"][name] = {"at": time.time(), "ok": True, "detail": detail}
            except Exception as exc:  # noqa: BLE001 - reported, never fatal
                log.warning("pulse_official_failed", extra={"source": name,
                                                            "error": str(exc)})
                t["official"][name] = {"at": time.time(), "ok": False,
                                       "detail": str(exc)[:200] or type(exc).__name__}
        lists: list[tuple[dict[str, str], str]] = []
        if self.config.nclt:
            try:
                lists, detail = await self._cause_lists(t, client)
                t["official"]["NCLT"] = {"at": time.time(), "ok": True, "detail": detail}
            except Exception as exc:  # noqa: BLE001 - reported, never fatal
                log.warning("pulse_official_failed", extra={"source": "NCLT",
                                                            "error": str(exc)})
                t["official"]["NCLT"] = {"at": time.time(), "ok": False,
                                         "detail": str(exc)[:200] or type(exc).__name__}
        n = 0
        matched: dict[str, int] = {}
        not_filed: dict[str, int] = {}
        lists_not_filed: set[str] = set()
        # Every firm against every record and list, off the event loop: 600 firms by 50
        # cause lists is a minute and more of matching, and the loop answers the health
        # check, the screen and the agents meanwhile. Each record and each list is
        # normalised once, for all the firms.
        per_firm = await asyncio.to_thread(match_book, records, lists, firms)
        for f, hits in per_firm:
            for h in hits:
                matched[h["source"]] = matched.get(h["source"], 0) + 1
            # Filed by source (and by cause list), so a failure is laid at the door of the
            # source that found it: that source's place is not moved past it.
            groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
            for h in hits:
                groups.setdefault((str(h.get("source")), str(h.get("url") or "")
                                   if h.get("source") == "NCLT" else ""), []).append(h)
            for (src, url), group in groups.items():
                # History (a year of records at once) is graded by the rules; what is
                # new each hour is read.
                got, failed = await self._file_all(tenant, f, group, read=not history)
                n += got
                if failed:
                    not_filed[src] = not_filed.get(src, 0) + failed
                    if url:
                        lists_not_filed.add(url)
        if icra_next and not not_filed.get("ICRA"):
            t["icra_last"] = icra_next[0]
        if lists:
            # A cause list is read once — once its matters are on file. One whose filing
            # failed is read again on the next pass.
            read = t.setdefault("nclt_read", {})
            for listing, _ in lists:
                if listing["url"] not in lists_not_filed:
                    read[listing["url"]] = time.time()
            if len(read) > self.NCLT_READ_KEPT:
                for k in sorted(read, key=read.get)[:len(read) - self.NCLT_READ_KEPT]:
                    del read[k]
        for name in [*(n_ for n_, _ in sources), *(["NCLT"] if self.config.nclt else [])]:
            if t["official"].get(name, {}).get("ok"):
                # Records about watched firms in what was read — old ones included;
                # what is NEW is the run's "filed".
                t["official"][name]["matched"] = matched.get(name, 0)
                if not_filed.get(name):
                    t["official"][name]["not_filed"] = not_filed[name]
                    t["official"][name]["detail"] += (
                        f"; {not_filed[name]} could not be filed in the Register — read and "
                        "filed again on the next pass")
        return n

    # The cause lists read per pass, at most: the first pass of a day meets ~50 new ones.
    NCLT_LISTS_PER_PASS = 80
    NCLT_READ_KEPT = 5000

    async def _cause_lists(self, t: dict[str, Any], client: Any,
                           ) -> tuple[list[tuple[dict[str, str], str]], str]:
        """NCLT's cause lists not read before: each PDF once, its text kept for this
        pass's matching only. A list that fails is named and tried on the next pass."""
        read = t.setdefault("nclt_read", {})
        index = await nclt.fetch_index(client, pages=3)
        new = [r for r in index if r["url"] not in read][:self.NCLT_LISTS_PER_PASS]
        out: list[tuple[dict[str, str], str]] = []
        failed: list[str] = []
        for listing in new:
            try:
                # Marked read by ``_official`` once its matters are on file.
                out.append((listing, await nclt.fetch_list(client, listing["url"])))
            except Exception as exc:  # noqa: BLE001 - named in the detail, retried
                failed.append(f"{listing['court']}: {str(exc)[:60] or type(exc).__name__}")
            await asyncio.sleep(0.5)
        detail = (f"{len(out)} new cause lists read of {len(index)} listed"
                  + (f"; {len(failed)} could not be read ({'; '.join(failed[:3])})"
                     if failed else ""))
        return out, detail
