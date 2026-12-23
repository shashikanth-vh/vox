"""The weekly deep check: which firms the search agent checks in depth each night, what
a deep report must show before it counts, and the reader told when it judged on the
headline alone. Every firm here is made up; nothing reaches the internet. Run with
PULSE_TESTS_NO_REGISTER=1."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any

import pytest

from app.news import bot, mailer
from app.news import mcp as newsmcp
from app.news import monitor as mon
from tests.test_news_analyst import FIRM, monitor
from tests.test_news_bot import FULL_SEARCHED, html, pages, public_hosts  # noqa: F401 - autouse
from tests.test_news_monitor import FakeSearch
from tests.test_news_reading import NO_WEB, desk, row, said

ASK: dict[str, Any] = {"first_sweep_days": 30, "least_days": 2, "lease_s": 0}
DAY = 86400

# A deep check as PULSE counts one: the full method, the natural sources, and five pages
# opened and read.
DEEP_SEARCHED = [*FULL_SEARCHED,
                 "site:linkedin.com/posts \"Acme Solar\" salary OR layoffs",
                 "Acme Solar ambitionbox reviews salary",
                 "Acme Solar GeM tender blacklisted",
                 "Acme Solar Surat plant fire youtube",
                 "\"Acme Green\" Surat customer complaint",
                 "https://acmesolar.example/news",
                 "https://news.example/acme-plant",
                 "https://www.icra.example/rationale/acme"]


def book(tmp_path, n: int = 4, per_night: int = 2):
    firms = [{**FIRM, "id": f"f{i}", "name": f"Acme{i} Solar", "aliases": [],
              "exposure": ""} for i in range(n)]
    m, filed = monitor(tmp_path, FakeSearch(), None, firms)
    m.bot_daily_only = True
    m.bot_deep_per_night = per_night
    return m, firms, filed


def settled(m: mon.Monitor, fid: str, *, deep_days_ago: float | None = None) -> dict[str, Any]:
    """A firm searched yesterday, its identity known."""
    st = m.store.firm("EVAM", fid)
    st["card"] = {"legal_name": "Acme Solar Private Limited", "confidence": "high"}
    st["deep_ok_at"] = time.time() - DAY
    if deep_days_ago is not None:
        st["deep_full_at"] = time.time() - deep_days_ago * DAY
    return st


@pytest.mark.asyncio
async def test_clients_then_flagged_firms_get_the_deep_check_first_up_to_the_nights_number(
        tmp_path):
    m, firms, _ = book(tmp_path, n=4, per_night=2)
    firms[3]["lifecycle"] = "Active"                         # a client of ours
    for f in firms:
        settled(m, f["id"])
    m.store.firm("EVAM", "f1")["flagged_at"] = time.time() - 40 * DAY   # adverse, 40 days ago
    out = await m.bot_worklist("EVAM", 10, **ASK)
    depth = {e["firm"]: e["depth"] for e in out}
    assert [e["firm"] for e in out][:2] == ["f3", "f1"], "the client, then the flagged firm"
    assert depth == {"f3": "deep", "f1": "deep", "f0": "daily", "f2": "daily"}
    three_months = (datetime.now(mon.desk_tz()) - timedelta(days=90)).strftime("%Y-%m-%d")
    assert out[0]["window"]["from"] == three_months, "a first deep check reads three months"
    assert "lifecycle" not in str(out[0]) and "Active" not in str(out[0]), \
        "the desk's relationship never leaves PULSE"
    night = m.bot_night("EVAM")
    assert night["deep_handed"] == 2
    for fid in ("f0", "f2"):                 # the two daily firms, due again
        m.store.firm("EVAM", fid).pop("bot_handed_at")
    later = await m.bot_worklist("EVAM", 10, **{**ASK, "lease_s": 3600})
    assert {e["firm"]: e["depth"] for e in later} == {"f0": "daily", "f2": "daily"}, \
        "two deep checks a night, no more"


@pytest.mark.asyncio
async def test_a_client_is_checked_weekly_and_the_rest_of_the_book_monthly(tmp_path):
    m, firms, _ = book(tmp_path, n=3, per_night=5)
    firms[0]["lifecycle"] = "Serviced"
    settled(m, "f0", deep_days_ago=8)        # a client, last deep check 8 days ago: due
    settled(m, "f1", deep_days_ago=10)       # the rest of the book, 10 days ago: not yet
    settled(m, "f2", deep_days_ago=31)       # the rest of the book, 31 days ago: due
    out = {e["firm"]: e["depth"] for e in await m.bot_worklist("EVAM", 10, **ASK)}
    assert out == {"f0": "deep", "f2": "deep", "f1": "daily"}


@pytest.mark.asyncio
async def test_a_short_deep_report_is_filed_but_owed_until_one_shows_the_pages_read(tmp_path):
    m, firms, filed = book(tmp_path, n=1, per_night=1)
    firms[0]["lifecycle"] = "Active"
    settled(m, "f0")
    (entry,) = await m.bot_worklist("EVAM", 5, **ASK)
    assert entry["depth"] == "deep"
    client = pages({"https://news.example/acme-plant": html("Acme0 Solar plant")})
    short = await m.bot_findings("EVAM", "f0", {"firm": "f0", "items": [],
                                                "searched": FULL_SEARCHED}, client,
                                 agent="claude")
    assert short["depth"] == "deep" and short["depth_ok"] is False
    assert any("5 pages opened" in x and "you opened 2" in x for x in short["missing"])
    assert "Short of the deep check" in short["message"]
    st = m.store.firm("EVAM", "f0")
    assert "deep_full_at" not in st, "a skim does not count as the week's deep check"
    (again,) = await m.bot_worklist("EVAM", 5, **{**ASK, "per_night": 0})
    assert again["depth"] == "deep", "offered again at the deep depth"
    whole = await m.bot_findings("EVAM", "f0", {"firm": "f0", "items": [],
                                                "searched": DEEP_SEARCHED}, client,
                                 agent="claude")
    assert whole["depth_ok"] is True and "missing" not in whole
    assert st["deep_full_at"] and st["deep"]["depth"] == "deep"
    run = m.agent_runs("EVAM")[0]
    assert (run["deep"], run["deep_ok"]) == (2, 1)
    status = m.deep_status("EVAM", firms)
    assert status == {"per_night": 1, "every_days": 7, "priority": 1,
                      "priority_done_7d": 1, "done_7d": 1}
    assert await m.bot_worklist("EVAM", 5, **ASK) == [], "done this week; searched today"


@pytest.mark.asyncio
async def test_a_lead_is_taken_further_not_checked_deeply_and_off_means_off(tmp_path):
    m, firms, _ = book(tmp_path, n=2, per_night=2)
    for f in firms:
        f["lifecycle"] = "Active"
        settled(m, f["id"])
    m.store.firm("EVAM", "f0")["leads"] = [{"title": "Acme0 Solar plant sealed",
                                            "url": "https://news.example/s", "at": time.time()}]
    depth = {e["firm"]: e["depth"] for e in await m.bot_worklist("EVAM", 5, **ASK)}
    assert depth == {"f0": "lead", "f1": "deep"}
    m2, firms2, _ = book(tmp_path / "off", n=1, per_night=0)
    firms2[0]["lifecycle"] = "Active"
    settled(m2, "f0")
    assert (await m2.bot_worklist("EVAM", 5, **ASK))[0]["depth"] == "daily"


def test_the_deep_depth_is_in_both_instructions_and_graded_against_its_own_floor():
    for text in (bot.instructions("https://pulse.example/bot", "claude"), newsmcp.instructions()):
        assert '"deep" (the firm\'s weekly deep check' in text
        assert "OPEN AND READ at least 5 pages" in text
    assert "open every story before you judge it" in bot.instructions("https://x", "claude")
    assert bot.grade(FULL_SEARCHED, [])["ok"], "the full sweep keeps its own measure"
    assert bot.grade(DEEP_SEARCHED, ["Asha Rao"], deep=True)["ok"]


@pytest.mark.asyncio
async def test_a_reader_judging_on_headlines_is_counted_and_told_to_open_the_story(tmp_path):
    rows = [row("a", "Acme Solar wins 20 MW order"), row("b", "Acme Solar opens Surat plant"),
            row("c", "Acme Solar Q2 results")]
    m, _ = desk(tmp_path, rows)
    await m.reading_queue("EVAM", "claude", 10)
    out = await m.file_readings("EVAM", "claude", [
        said("a", bucket="POSITIVE", event_type="order", matter_id="20 MW", read="headline_only",
             confidence="medium"),
        said("b", bucket="POSITIVE", event_type="expansion", matter_id="Surat plant",
             read="headline_only", confidence="medium"),
        said("c", bucket="WATCH", event_type="results", matter_id="Q2", read="opened")], NO_WEB)
    assert out["read"] == 3 and out["opened"] == 1
    assert out["message"].startswith("2 of 3 were judged on the headline alone")
    assert m.agent_runs("EVAM")[0]["opened"] == 1
    m2, _ = desk(tmp_path / "all-read", [row("d", "Acme Solar Q3 results")])
    await m2.reading_queue("EVAM", "claude", 10)
    fine = await m2.file_readings("EVAM", "claude", [
        said("d", bucket="WATCH", event_type="results", matter_id="Q3")], NO_WEB)
    assert fine["opened"] == 1 and "message" not in fine


@pytest.mark.asyncio
async def test_an_open_sweep_does_not_stop_the_deep_checks_and_a_deep_check_covers_it(tmp_path):
    m, firms, _ = book(tmp_path, n=3, per_night=1)
    firms[2]["lifecycle"] = "Active"
    for f in firms:
        settled(m, f["id"])
    mon.open_sweep(m.store, "EVAM", "claude", 30, by="desk", total=3)
    out = await m.bot_worklist("EVAM", 5, **ASK, agent="claude")
    assert [(e["firm"], e["depth"]) for e in out][0] == ("f2", "deep"), "the client first"
    assert {e["depth"] for e in out[1:]} <= {"full", "daily"}
    await m.bot_findings("EVAM", "f2", {"firm": "f2", "items": [],
                                        "searched": DEEP_SEARCHED}, pages({}), agent="claude")
    assert "f2" in m.sweep_of("EVAM", "claude")["done"]
    assert m.store.firm("EVAM", "f2")["deep_full_at"]


@pytest.mark.asyncio
async def test_a_deep_sweep_checks_every_firm_deeply_and_covers_one_only_when_it_passes(
        tmp_path):
    m, firms, _ = book(tmp_path, n=4, per_night=1)
    firms[1]["lifecycle"] = "Active"
    for f in firms:
        settled(m, f["id"], deep_days_ago=3)
    settled(m, "f3", deep_days_ago=0.2)              # deep-checked this morning
    sweep = mon.open_sweep(m.store, "EVAM", "claude", 30, by="ops", total=4, deep=True)
    assert sweep["done"] == ["f3"], "a deep check from the last day already covers the firm"
    out = await m.bot_worklist("EVAM", 10, **ASK, per_night=1, agent="claude")
    assert [(e["firm"], e["depth"]) for e in out] == [("f1", "deep"), ("f0", "deep"),
                                                      ("f2", "deep")], \
        "every uncovered firm, the client first, past both nightly numbers"
    month = (datetime.now(mon.desk_tz()) - timedelta(days=30)).strftime("%Y-%m-%d")
    assert {e["window"]["from"] for e in out} == {month}, "the sweep's 30 days"
    assert m.bot_night("EVAM").get("deep_handed", 0) == 0, "the sweep is not the night's"

    # A report short of the deep check is filed but leaves the firm owed, at deep depth.
    short = {"firm": "f0", "items": [], "searched": FULL_SEARCHED}
    said_back = await m.bot_findings("EVAM", "f0", short, pages({}), agent="claude")
    assert said_back["depth"] == "deep" and not said_back["depth_ok"]
    assert "f0" not in m.sweep_of("EVAM", "claude")["done"]
    again = await m.bot_worklist("EVAM", 10, **{**ASK, "lease_s": 3600}, agent="claude")
    assert [(e["firm"], e["depth"]) for e in again] == [("f0", "deep")], \
        "handed again at once; the other two are still out on their lease"
    # Short three times: covered, and named as short — one firm does not hold the book
    # open. It stays owed: a deep report that passes later takes it off the list.
    for _ in range(2):
        await m.bot_findings("EVAM", "f0", short, pages({}), agent="claude")
    for fid in ("f1", "f2"):
        await m.bot_findings("EVAM", fid, {"firm": fid, "items": [],
                                           "searched": DEEP_SEARCHED}, pages({}),
                             agent="claude")
    assert m.sweep_of("EVAM", "claude")["short"] == ["f0"]
    assert await m.bot_worklist("EVAM", 10, **ASK, agent="claude") == []
    done = m.sweeps("EVAM")["claude"]
    assert not done["open"] and done["covered"] == 4 and done["deep"] and "tries" not in done
    assert m.store.firm("EVAM", "f0").get("bot_deep"), "still owed its deep check"
    sw = m.store.tenant("EVAM")["sweeps"]["claude"]
    sw["ended_at"] = 0.0                     # a late redo while the sweep is still open
    late = await m.bot_findings("EVAM", "f0", {"firm": "f0", "items": [],
                                               "searched": DEEP_SEARCHED}, pages({}),
                                agent="claude")
    assert late["depth"] == "deep" and late["depth_ok"] and sw["short"] == []


def test_a_name_written_with_its_role_is_searched_as_the_name():
    card = {"promoters_and_directors": ["Ravi Menon (Managing Director)",
                                        "Anita Rao - Independent Director"]}
    people = bot.people_of({**FIRM, "id": "f1"}, card)
    assert "Ravi Menon" in people and "Anita Rao" in people
    searched = [*FULL_SEARCHED, "\"Anita Rao\" fraud OR arrest"]
    assert "the promoters and directors by name" not in bot.grade(searched, people)["missing"]


def test_pages_written_with_a_label_count_and_ones_not_read_do_not():
    searched = ["Acme Solar insolvency",
                "https://news.example/a",
                "OPENED: https://news.example/b",
                "read - https://www.icra.example/rationale",
                "Opened (403, not read): https://paywalled.example/c",
                "OPENED: https://blocked.example/d — failed",
                "opened the registry page",
                "site:https://news.example acme"]
    assert bot.searched_counts(searched) == (5, 3)


def test_the_operator_command_opens_a_deep_sweep(tmp_path):
    from app.news import sweep_cli
    path = str(tmp_path / "monitor.json")
    store = mon.MonitorStore(path)
    store.firm("EVAM", "f9")["deep_full_at"] = time.time() - 3600
    store.save()
    assert sweep_cli.main(["--file", path, "--deep"]) == 0
    sw = mon.MonitorStore(path).tenant("EVAM")["sweeps"]["claude"]
    assert sw["deep"] and sw["done"] == ["f9"] and sw["days"] == 30


def test_a_quiet_firm_is_checked_once_a_cycle_and_the_book_is_split_evenly(tmp_path):
    m, firms, _ = book(tmp_path, n=200)
    m.bot_quiet_every_days = 2
    start = datetime.now(mon.desk_tz()).replace(hour=0, minute=40).timestamp()
    last = {f["id"]: start for f in firms}            # the whole book, checked on day 0
    sizes = []
    for day in range(1, 8):
        now = start + day * DAY
        due = [f for f in firms if not m.resting(f, {"deep_ok_at": last[f["id"]]}, now)]
        sizes.append(len(due))
        for f in due:
            last[f["id"]] = now
        assert all(now - at < 2 * DAY for at in last.values()), "never two nights missed"
    assert all(70 <= n <= 130 for n in sizes), sizes


@pytest.mark.asyncio
async def test_only_quiet_firms_rest_and_the_digest_does_not_call_them_missed(tmp_path):
    m, firms, _ = book(tmp_path, n=12, per_night=0)
    m.bot_quiet_every_days = 2
    now = time.time()
    firms[0]["lifecycle"] = "Active"
    for f in firms:
        settled(m, f["id"])
    m.store.firm("EVAM", "f1")["flagged_at"] = now - 40 * DAY
    m.store.firm("EVAM", "f2")["leads"] = [{"title": "x", "url": "https://n.example/x"}]
    m.store.firm("EVAM", "f3")["deep_ok_at"] = now - 3 * DAY      # its night failed
    rest = {f["id"] for f in firms
            if m.resting(f, m.store.firm("EVAM", f["id"]), now)}
    assert rest and not rest & {"f0", "f1", "f2", "f3"}
    out = await m.bot_worklist("EVAM", 25, **ASK)
    assert {e["firm"] for e in out} == {f["id"] for f in firms} - rest
    late = next(e for e in out if e["firm"] == "f3")
    assert late["window"]["from"] <= (datetime.now(mon.desk_tz())
                                      - timedelta(days=3)).strftime("%Y-%m-%d")
    night = m.bot_night("EVAM")
    assert night["resting"] == len(rest)
    night["reported"] = len(out)
    cov = {**(mon.bot_coverage(m.store.tenant("EVAM"), "", on=True) or {}), "book": 12}
    note = mailer._bot_note(cov, 0)
    assert "not swept" not in note and f"{len(rest)} quiet firm" in note
    m.bot_quiet_every_days = 1
    assert not any(m.resting(f, m.store.firm("EVAM", f["id"]), now) for f in firms)


def test_quiet_firms_wait_for_the_weeks_last_nights_and_nothing_between_is_missed(tmp_path):
    """With quiet weekdays named, a quiet firm is checked once a week, on one of them, and
    the quiet book is split across them; clients are still checked every night."""
    m, firms, _ = book(tmp_path, n=200)
    m.bot_quiet_weekdays = (6, 0)                     # the Sunday and Monday runs
    # Day 0 is a Tuesday; the whole book was checked that night.
    start = datetime(2026, 12, 22, 0, 40, tzinfo=mon.desk_tz()).timestamp()
    last = {f["id"]: start for f in firms}
    by_day: dict[int, int] = {}
    for day in range(1, 15):
        now = start + day * DAY
        due = [f for f in firms if not m.resting(f, {"deep_ok_at": last[f["id"]]}, now)]
        wd = datetime.fromtimestamp(now, mon.desk_tz()).weekday()
        if day <= 7:
            by_day[wd] = len(due)
        for f in due:
            last[f["id"]] = now
        assert all(now - at <= 7 * DAY for at in last.values()), "never a week missed"
    assert {k for k, v in by_day.items() if v} == {6, 0}, by_day
    assert 70 <= by_day[6] <= 130 and by_day[6] + by_day[0] == 200, by_day
    # A client rests on no night.
    firms[0]["lifecycle"] = "Active"
    assert not m.resting(firms[0], {"deep_ok_at": start}, start + DAY)


def test_a_weekly_firm_whose_night_failed_is_due_at_once_over_the_whole_gap(tmp_path):
    m, firms, _ = book(tmp_path, n=1)
    m.bot_quiet_weekdays = (6,)
    now = datetime(2026, 12, 30, 0, 40, tzinfo=mon.desk_tz()).timestamp()   # a Wednesday
    st = {"deep_ok_at": now - 9 * DAY}                # its Sunday came and went unchecked
    assert not m.resting(firms[0], st, now)
    assert m.resting(firms[0], {"deep_ok_at": now - 3 * DAY}, now)   # not its night yet
    # The search reaches back to a day before its last check, past the daily seven.
    gap = {"deep_ok_at": time.time() - 9 * DAY}
    frm, _to = m.search_window(gap, m.catch_up_days(), 1)
    assert frm <= (datetime.now(mon.desk_tz()) - timedelta(days=10)).strftime("%Y-%m-%d")


def test_a_weekday_name_it_does_not_know_stops_pulse_at_start():
    from app.config import Settings
    assert Settings(bot_quiet_weekdays="Sun, monday").quiet_weekdays() == (6, 0)
    assert Settings(bot_quiet_weekdays="").quiet_weekdays() == ()
    with pytest.raises(ValueError, match="sundy"):
        Settings(bot_quiet_weekdays="sundy").quiet_weekdays()
