"""When mailboxes and Drives are read: every N hours, or daily at set times.

Set by an Admin or Management user in Employees → Mail & Drive reading, for the whole
firm (every mailbox and Drive). Stored with the readers' memory:

    {"mode": "every", "hours": 4}
    {"mode": "daily", "times": ["09:00", "18:30"], "tz": "Asia/Kolkata"}

Nothing set: every ``PULSE_MAIL_INTERVAL_S`` (an hour). Whatever the schedule, a
mailbox still CATCHING UP (reading its history, or owed conversations from a pass that
stopped early) is read hourly until it has caught up — a daily schedule must not turn
a 12-month backfill into a month-long one. "Read now" always works.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

EVERY_HOURS = (1, 2, 4, 6, 12, 24)
DEFAULT_TZ = "Asia/Kolkata"
CATCH_UP_S = 3600
_TIME_RX = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


class ScheduleError(ValueError):
    pass


def clean(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate what an admin sent; raises ScheduleError with the reason."""
    mode = str(raw.get("mode") or "").strip().lower()
    if mode == "every":
        try:
            asked: Any = raw.get("hours")       # None is a TypeError, reported below
            hours = int(asked)
        except (TypeError, ValueError):
            raise ScheduleError("Choose how many hours between reads.") from None
        if hours not in EVERY_HOURS:
            raise ScheduleError(f"Every {', '.join(map(str, EVERY_HOURS))} hours are allowed.")
        return {"mode": "every", "hours": hours}
    if mode == "daily":
        times = sorted({t.strip().zfill(5) for t in (raw.get("times") or []) if str(t).strip()})
        if not times or len(times) > 6:
            raise ScheduleError("Give one to six times of day, like 09:00.")
        for t in times:
            if not _TIME_RX.match(t):
                raise ScheduleError(f"“{t}” is not a time of day (HH:MM, 24-hour).")
        tz = str(raw.get("tz") or DEFAULT_TZ)
        try:
            ZoneInfo(tz)
        except Exception:  # noqa: BLE001 - any unknown zone name
            raise ScheduleError(f"Unknown time zone {tz}.") from None
        return {"mode": "daily", "times": times, "tz": tz}
    raise ScheduleError("The schedule is either every N hours or daily at set times.")


def describe(sched: dict[str, Any] | None, default_interval_s: int = 3600) -> str:
    if not sched:
        h = max(1, round(default_interval_s / 3600))
        return "every hour" if h == 1 else f"every {h} hours"
    if sched.get("mode") == "every":
        h = int(sched.get("hours") or 1)
        return "every hour" if h == 1 else ("once a day" if h == 24 else f"every {h} hours")
    tz = sched.get("tz") or DEFAULT_TZ
    zone = "IST" if tz == DEFAULT_TZ else tz
    return "daily at " + ", ".join(sched.get("times") or []) + f" ({zone})"


def _last_slot(now: float, sched: dict[str, Any]) -> float:
    """The most recent scheduled moment at or before ``now`` (epoch seconds)."""
    tz = ZoneInfo(sched.get("tz") or DEFAULT_TZ)
    local = datetime.fromtimestamp(now, tz)
    best = None
    for day in (0, 1):
        d = (local - timedelta(days=day)).date()
        for t in sched.get("times") or []:
            hh, mm = (int(x) for x in t.split(":"))
            slot = datetime(d.year, d.month, d.day, hh, mm, tzinfo=tz).timestamp()
            if slot <= now and (best is None or slot > best):
                best = slot
    return best or 0.0


def is_due(rec: dict[str, Any], now: float, sched: dict[str, Any] | None, default_interval_s: int) -> bool:
    """Is this mailbox's or Drive's next read due? (Not for one whose permission failed —
    the readers decide those separately.)"""
    last = float(rec.get("last_run") or 0)
    since = now - last
    catching_up = (not (rec.get("backfill") or {"done": True}).get("done", True)
                   or bool(rec.get("retry"))
                   or not (rec.get("att_backfill") or {"done": True}).get("done", True))
    if catching_up and since >= CATCH_UP_S:
        return True
    if not sched:
        return since >= default_interval_s
    if sched.get("mode") == "every":
        return since >= int(sched.get("hours") or 1) * 3600 - 60
    return last < _last_slot(now, sched)


def next_run(rec: dict[str, Any], now: float, sched: dict[str, Any] | None,
             default_interval_s: int) -> float | None:
    """When the next read is expected (epoch seconds), for the screens."""
    last = float(rec.get("last_run") or 0)
    if not sched:
        return max(now, last + default_interval_s)
    if sched.get("mode") == "every":
        return max(now, last + int(sched.get("hours") or 1) * 3600)
    tz = ZoneInfo(sched.get("tz") or DEFAULT_TZ)
    local = datetime.fromtimestamp(now, tz)
    for day in (0, 1):
        d = (local + timedelta(days=day)).date()
        for t in sched.get("times") or []:
            hh, mm = (int(x) for x in t.split(":"))
            slot = datetime(d.year, d.month, d.day, hh, mm, tzinfo=tz).timestamp()
            if slot > now:
                return slot
    return None
