"""What PULSE marks done is done: a story the Register did not take is not called filed,
nothing is cut or passed over in silence, and the desk's day is the desk's.

Every firm and person here is made up. Run standalone with PULSE_TESTS_NO_REGISTER=1."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app.news import analyst as ana
from app.news import live, nclt, official, ratings
from app.news import monitor as mon
from app.news.presence import Presence
from tests.test_news_analyst import FIRM, Provider, found, make, verdict
from tests.test_news_analyst import _art as story
from tests.test_news_bot import html, pages, public_hosts  # noqa: F401 - autouse
from tests.test_news_live import FEED, channel, rss
from tests.test_news_monitor import FakeSearch
from tests.test_news_ratings_nclt import (
    CAUSE_LIST,
    CRISIL_JSON,
    ICRA_PAGE,
    INDEX_HTML,
    LISTING,
    QUORIN,
    VELSTRA,
)

ASK = {"first_sweep_days": 30, "least_days": 2, "lease_s": 3600}
CRISIL_URL = "https://www.crisil.example/rationale/acme"
WEB = {CRISIL_URL: html("CRISIL: Acme Solar Private Limited — delays in debt servicing")}


def desk(tmp_path, firms=None, *, search=None, analyst=None, ratings_on=False, nclt_on=False):
    """A monitor whose Register can be taken down: ``reg["down"] = True``."""
    reg = {"down": False}
    filed: list[dict[str, Any]] = []

    async def firms_fn(tenant):
        return firms or [FIRM]

    async def file_fn(tenant, key, row):
        if reg["down"]:
            raise httpx.ReadTimeout("the Register timed out")
        filed.append(row)

    cfg = mon.MonitorConfig(sebi=False, ibbi=False, nse=False, ratings=ratings_on,
                            nclt=nclt_on)
    m = mon.Monitor(mon.MonitorStore(str(tmp_path / "monitor.json")), search or FakeSearch(),
                    firms_fn, file_fn, cfg, ["EVAM"], analyst=analyst)
    return m, filed, reg


# --------------------------------------------------------------------------- #
# A failed Register write is not a filing
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_an_agents_report_the_register_did_not_take_moves_no_marker(tmp_path):
    m, filed, reg = desk(tmp_path)
    st = m.store.firm("EVAM", "f1")
    st["leads"] = [{"title": "Acme Solar plant sealed", "url": "https://n.example/1",
                    "severity": "BAD", "at": time.time()}]
    await m.start_sweep("EVAM", "claude", 30, by="test")
    assert [e["firm"] for e in await m.bot_worklist("EVAM", 5, **ASK, agent="claude")] == ["f1"]
    client = pages(WEB)
    reg["down"] = True
    out = await m.bot_findings("EVAM", "f1", {"items": [found()]}, client, agent="claude")
    assert out["filed"] == 0 and out["not_filed"] == 1
    assert out["message"].startswith("Not filed") and "report this firm again" in out["message"]
    assert not st.get("deep_ok_at"), "the firm's window does not move"
    assert len(st["leads"]) == 1, "its lead is not counted as handed"
    assert "f1" not in m.sweep_of("EVAM", "claude")["done"], "the sweep still owes it"
    assert m.bot_night("EVAM")["reported"] == 0 and m.bot_night("EVAM")["not_filed"] == 1
    reg["down"] = False
    again = await m.bot_findings("EVAM", "f1", {"items": [found()]}, client, agent="claude")
    assert again["filed"] == 1 and "not_filed" not in again and len(filed) == 1
    assert st.get("deep_ok_at") and st["leads"] == []
    assert m.store.tenant("EVAM")["sweeps"]["claude"]["done"] == ["f1"]
    assert m.bot_night("EVAM")["reported"] == 1


@pytest.mark.asyncio
async def test_a_search_whose_stories_were_not_filed_is_not_a_search_done(tmp_path):
    search = FakeSearch({"Acme Solar": [story("Acme Solar promoter arrested in loan fraud")]})
    m, filed, reg = desk(tmp_path, search=search)
    reg["down"] = True
    await m.run("EVAM", full=True)
    st = m.store.firm("EVAM", "f1")
    assert not st.get("last_ok") and "could not be filed" in st["down"]["Register"]
    reg["down"] = False
    run = await m.run("EVAM")
    assert run["total"] == 1 and len(filed) == 1 and st.get("last_ok") and st["down"] == {}


@pytest.mark.asyncio
async def test_a_live_story_the_register_refused_is_offered_again(tmp_path):
    body = rss(("NCLT admits insolvency plea against Acme Solar", "https://et.example/1",
                time.time() - 600))
    ch, m, filed = channel(tmp_path, {FEED.url: body}, (FEED,))
    works = m.file

    async def down(tenant, key, row):
        raise httpx.ReadTimeout("the Register timed out")

    m.file = down
    out = await ch.cycle("EVAM")
    assert (out["filed"], out["not_filed"]) == (0, 1)
    m.file = works
    again = await ch.cycle("EVAM")
    assert again["filed"] == 1 and len(filed) == 1, "not 'seen' until it was on file"


@pytest.mark.asyncio
async def test_an_official_source_is_not_read_past_what_could_not_be_filed(tmp_path,
                                                                            monkeypatch):
    async def icra(client, after):
        return [ratings.parse_icra(150, ICRA_PAGE, "20261218")], 150, []

    async def nothing(client, *a):
        return []

    async def index(client, pages=2):
        return nclt.index_rows(INDEX_HTML)

    async def one_list(client, url):
        if "Chennai" in url:
            raise ValueError("not a PDF")
        return CAUSE_LIST

    async def no_wait(_s: float) -> None:
        return None

    monkeypatch.setattr(ratings, "fetch_icra", icra)
    monkeypatch.setattr(ratings, "fetch_crisil", nothing)
    monkeypatch.setattr(ratings, "fetch_care", nothing)
    monkeypatch.setattr(nclt, "fetch_index", index)
    monkeypatch.setattr(nclt, "fetch_list", one_list)
    monkeypatch.setattr(mon.asyncio, "sleep", no_wait)
    m, filed, reg = desk(tmp_path, [VELSTRA, QUORIN], ratings_on=True, nclt_on=True)
    t = m.store.tenant("EVAM")
    reg["down"] = True
    await m._official("EVAM", [VELSTRA, QUORIN], history=True)
    assert not t.get("icra_last"), "ICRA's walk resumes before the rationale not filed"
    assert LISTING["url"] not in t.get("nclt_read", {}), "the list is read again"
    assert t["official"]["ICRA"]["not_filed"] == 1
    assert "could not be filed in the Register" in t["official"]["NCLT"]["detail"]
    reg["down"] = False
    n = await m._official("EVAM", [VELSTRA, QUORIN], history=True)
    assert n == len(filed) >= 2 and t["icra_last"] == 150 and LISTING["url"] in t["nclt_read"]


# --------------------------------------------------------------------------- #
# The book is matched once, off the event loop
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_the_book_is_matched_in_a_thread_with_the_same_hits_as_firm_by_firm(tmp_path,
                                                                                  monkeypatch):
    person = {"id": "p", "name": "Orvane Works", "people": [{"name": "Ravi Kumar",
                                                             "role": "Director"}]}
    firms = [VELSTRA, QUORIN, person, {"id": "c", "name": "Corvane Agro LLP"}]
    records = [*ratings.parse_crisil(CRISIL_JSON),
               {"title": "Order in the matter of Ravi Kumar", "source": "SEBI",
                "url": "https://sebi.example/1", "when": "20261218", "snippet": ""},
               {"title": "Order against Quorin Solar Ltd", "source": "SEBI",
                "url": "https://sebi.example/2", "when": "20261218", "snippet": ""}]
    lists = [(LISTING, CAUSE_LIST)]
    expected = [(f, official.match_official(records, f)
                 + official.with_evidence(nclt.records_for(CAUSE_LIST, f, LISTING)))
                for f in firms]
    assert mon.match_book(records, lists, firms) == expected
    assert sum(len(h) for _, h in expected) >= 5, "every kind of match is in the comparison"

    threaded: list[Any] = []
    real = asyncio.to_thread

    async def watch(fn, *a, **kw):
        threaded.append(fn)
        return await real(fn, *a, **kw)

    monkeypatch.setattr(mon.asyncio, "to_thread", watch)
    m, _, _ = desk(tmp_path, firms)
    await m._official("EVAM", firms, history=True)
    assert mon.match_book in threaded


# --------------------------------------------------------------------------- #
# The agents' reports: leads, identity cards, what is cut
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_a_lead_filed_after_the_hand_out_waits_for_the_next_agent(tmp_path):
    m, _, _ = desk(tmp_path)
    await m.bot_worklist("EVAM", 5, **ASK, agent="claude")
    st = m.store.firm("EVAM", "f1")
    late = {"title": "Acme Solar unit sealed", "url": "https://n.example/2", "severity": "BAD",
            "found_by": "Live: Test Business", "at": time.time()}
    st["leads"] = [late]                       # the live channel, while the agent searched
    out = await m.bot_findings("EVAM", "f1", {"items": []}, pages({}), agent="claude")
    assert st["leads"] == [late], "no agent saw it: it is not taken"
    assert out["depth"] != "lead" and m.bot_night("EVAM")["leads"] == 0


@pytest.mark.asyncio
async def test_a_less_certain_identity_card_does_not_replace_a_settled_one(tmp_path):
    m, _, _ = desk(tmp_path)
    st = m.store.firm("EVAM", "f1")
    st["card"] = {"legal_name": "Acme Solar Private Limited", "confidence": "high"}
    guess = {"legal_name": "Acme Solar Energy LLP (brand: Sunacme)", "confidence": "low"}
    out = await m.bot_findings("EVAM", "f1", {"items": [], "identity_card": guess}, pages({}))
    assert st["card"]["legal_name"] == "Acme Solar Private Limited"
    assert st["card_candidate"]["legal_name"].startswith("Acme Solar Energy LLP")
    assert "kept as a candidate" in out["identity_card"]
    sure = {"legal_name": "Acme Solar Private Limited (brand: Acme Green)", "confidence": "high"}
    await m.bot_findings("EVAM", "f1", {"items": [], "identity_card": sure}, pages({}))
    assert st["card"]["legal_name"].endswith("(brand: Acme Green)")
    assert "card_candidate" not in st


def test_an_agents_free_text_is_bounded_and_the_cut_is_said():
    v = ana.clean_verdict(verdict(what="w" * 5000, meaning="short"), set())
    assert len(v["what"]) == ana.TEXT_MAX and v["meaning"] == "short"
    assert v["cut"] == {"what": 5000}
    assert ana.cut_note(v) == "what cut to 2,000 of 5,000 characters"


@pytest.mark.asyncio
async def test_a_report_is_told_what_pulse_cut_from_it(tmp_path):
    m, _, _ = desk(tmp_path)
    searched = [f"query {i}" for i in range(1003)] + ["x" * 500]
    out = await m.bot_findings("EVAM", "f1", {"items": [found(what="w" * 2500)],
                                              "searched": searched}, pages(WEB))
    assert out["cut"] and "what cut to 2,000 of 2,500 characters" in out["cut"][0]
    assert out["searched_cut"].startswith("4 entries past the first 1000 not kept")


# --------------------------------------------------------------------------- #
# The store
# --------------------------------------------------------------------------- #
def test_polling_the_agent_runs_writes_nothing_unless_a_run_was_closed(tmp_path, monkeypatch):
    m, _, _ = desk(tmp_path)
    m.start_agent_run("EVAM", "claude", by="test")
    saves: list[int] = []
    monkeypatch.setattr(m.store, "save", lambda: saves.append(1))
    m.agent_runs("EVAM")
    m.agent_runs("EVAM")
    assert saves == [], "a poll changes nothing"
    m.store.tenant("EVAM")["agent_runs"][-1]["last_at"] = time.time() - 2 * m.RUN_IDLE_S
    assert m.agent_runs("EVAM")[0]["ended"] == "quiet" and saves == [1]


def test_the_store_is_on_disk_before_it_replaces_the_old_file(tmp_path, monkeypatch):
    synced: list[int] = []
    real = mon.os.fsync
    monkeypatch.setattr(mon.os, "fsync", lambda fd: (synced.append(fd), real(fd)))
    store = mon.MonitorStore(str(tmp_path / "monitor.json"))
    store.tenant("EVAM")["next_batch"] = 1.0
    store.save()
    assert synced and mon.MonitorStore(str(tmp_path / "monitor.json")).tenant("EVAM")[
        "next_batch"] == 1.0


# --------------------------------------------------------------------------- #
# The analyst's last error says when, and clears
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_the_analysts_error_is_timed_and_cleared_by_the_next_answer(tmp_path):
    provider = Provider([httpx.Response(400, json={"error": "bad request"}), verdict()])
    m, _, _ = desk(tmp_path, analyst=make(provider))
    await m._file_all("EVAM", FIRM, [story("Acme Solar defaults on a bank loan", "BAD")])
    today = m.status("EVAM")["analyst"]["today"]
    assert today["last_error"] and datetime.fromisoformat(today["last_error_at"])
    assert m.status("EVAM")["analyst"]["error_now"] is True
    await m._file_all("EVAM", FIRM, [story("Acme Solar plant sealed by the board", "BAD")])
    status = m.status("EVAM")["analyst"]
    assert status["today"]["last_error"], "the failure stays on the record"
    assert datetime.fromisoformat(status["today"]["last_ok_at"]) >= datetime.fromisoformat(
        status["today"]["last_error_at"])
    assert status["error_now"] is False, "a call went through since: not current"


# --------------------------------------------------------------------------- #
# The desk's day
# --------------------------------------------------------------------------- #
def _at(instant: datetime) -> type[datetime]:
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)
    return Fixed


def test_a_live_story_is_dated_on_the_desks_day():
    late = datetime(2026, 12, 17, 20, 0, tzinfo=UTC).timestamp()     # 01:30 IST, the 18th
    (item,) = live.parse_feed(rss(("Acme Solar wins order", "https://et.example/a", late)), "ET")
    assert item["when"] == "20261218"


@pytest.mark.asyncio
async def test_the_live_day_rolls_at_the_desks_midnight(tmp_path, monkeypatch):
    ch, _, _ = channel(tmp_path, {FEED.url: rss()}, (FEED,))
    # 20:00 UTC on the 21st is 01:30 on the 22nd at the desk.
    monkeypatch.setattr(live, "datetime", _at(datetime(2026, 12, 21, 20, 0, tzinfo=UTC)))
    await ch.cycle("EVAM")
    assert ch.state("EVAM")["day"]["date"] == "2026-12-22"


@pytest.fixture
def server_on_utc(monkeypatch):
    """The container's clock: UTC, as in production."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_the_research_cap_counts_the_desks_day(tmp_path, server_on_utc):
    p = Presence(str(tmp_path / "presence.json"))
    midnight = datetime.now(mon.desk_tz()).replace(hour=0, minute=0, second=0, microsecond=0)
    for rid, at in (("today", midnight + timedelta(minutes=1)),
                    ("yesterday", midnight - timedelta(minutes=1))):
        p._rows[rid] = {"id": rid, "tenant": "EVAM", "started": True,
                        "created": at.timestamp()}
    assert p.started_today("EVAM") == 1


@pytest.mark.asyncio
async def test_an_icra_rationale_is_dated_on_the_desks_day(monkeypatch):
    def serve(request: httpx.Request) -> httpx.Response:
        if str(request.url) == ratings.ICRA_LIST:
            return httpx.Response(200, text='<a href="/Rationale/ShowRationaleReport?Id=7">')
        return httpx.Response(200, text=ICRA_PAGE)

    monkeypatch.setattr(ratings, "datetime", _at(datetime(2026, 12, 21, 20, 0, tzinfo=UTC)))
    recs, _, _ = await ratings.fetch_icra(httpx.AsyncClient(transport=httpx.MockTransport(serve)),
                                          6, spacing_s=0)
    assert recs[0]["when"] == "20261222"
