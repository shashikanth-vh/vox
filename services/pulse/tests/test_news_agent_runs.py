"""The search agents' runs: a run from the screen with a firm limit PULSE enforces, the
ledger of what each run did, and the button's guards. Claude's service reports no
tokens per run, so the ledger counts what PULSE sees. Nothing reaches the internet; the
trigger is a fake transport. Firm names are made up. Run with PULSE_TESTS_NO_REGISTER=1."""

from __future__ import annotations

import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.news import agentrun, bot
from tests.test_news_analyst import FIRM, found, monitor
from tests.test_news_bot import html, pages
from tests.test_news_monitor import FakeSearch

FIRE = "https://api.anthropic.com/v1/claude_code/routines/trig_0TEST/fire"
ASK = {"first_sweep_days": 30, "least_days": 2, "lease_s": 3600}


@pytest.mark.asyncio
async def test_a_run_gets_no_more_firms_than_its_limit_and_counts_what_it_did(tmp_path):
    firms = [{**FIRM, "id": f"f{i}", "name": f"Acme{i} Solar", "aliases": []} for i in range(4)]
    m, _ = monitor(tmp_path, FakeSearch(), None, firms)
    m.start_agent_run("EVAM", "claude", by="desk@example.com", cap=2)
    got = await m.bot_worklist("EVAM", 10, agent="claude", **ASK)
    assert len(got) == 2, "the run's limit, though the agent asked for ten"
    assert await m.bot_worklist("EVAM", 10, agent="claude", **ASK) == []
    client = pages({"https://news.example/a": html("Acme0 Solar Private Limited")})
    report = {"firm": got[0]["firm"], "items": [],
              "searched": ["Acme0 Solar NCLT", "Acme0 Solar rating",
                           "https://news.example/a"]}
    await m.bot_findings("EVAM", got[0]["firm"], report, client, source="Claude",
                         agent="claude")
    run = m.agent_runs("EVAM")[0]
    assert run["ended"] == "cap" and run["handed"] == 2 and run["by"] == "desk@example.com"
    assert (run["reported"], run["searches"], run["pages"]) == (1, 2, 1)
    assert run["minutes"] >= 0 and not run["running"]


@pytest.mark.asyncio
async def test_a_scheduled_run_opens_its_own_record_and_closes_when_quiet(tmp_path):
    m, _ = monitor(tmp_path, FakeSearch(), None)
    await m.bot_worklist("EVAM", 5, agent="claude", **ASK)
    run = m.agent_runs("EVAM")[0]
    assert run["by"] == "schedule" and run["running"] and run["cap"] == 0
    m.store.tenant("EVAM")["agent_runs"][-1]["last_at"] = time.time() - 2 * 3600
    assert m.agent_run("EVAM", "claude", open_one=False) is None
    assert m.agent_runs("EVAM")[0]["ended"] == "quiet"
    await m.bot_worklist("EVAM", 5, agent="grok", **ASK)
    assert [r["agent"] for r in m.agent_runs("EVAM")] == ["grok", "claude"], \
        "each agent keeps its own runs"


def test_the_trigger_token_goes_only_to_claudes_trigger():
    assert agentrun.ready(FIRE, "tok")[0]
    assert not agentrun.ready("", "tok")[0] and "Not set up" in agentrun.ready("", "")[1]
    for url in ("https://evil.example/v1/claude_code/routines/trig_x/fire",
                "https://api.anthropic.com/v1/messages"):
        assert not agentrun.ready(url, "tok")[0], url


@pytest.mark.asyncio
async def test_the_trigger_says_why_it_failed():
    seen: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.headers["authorization"] == "Bearer good":
            return httpx.Response(200, json={
                "type": "routine_fire", "claude_code_session_id": "session_1",
                "claude_code_session_url": "https://claude.ai/code/session_1"})
        return httpx.Response(401)

    client = httpx.AsyncClient(transport=httpx.MockTransport(serve))
    out = await agentrun.fire(client, FIRE, "good", 7)
    assert out["session_url"] == "https://claude.ai/code/session_1"
    assert "at most 7 firms" in seen[0].read().decode()
    assert seen[0].headers["anthropic-version"]
    with pytest.raises(agentrun.FireError, match="token is wrong"):
        await agentrun.fire(client, FIRE, "bad", 7)


def _app(monkeypatch, tmp_path, *, fire: bool):
    monkeypatch.setenv("PULSE_MONITOR_FILE", str(tmp_path / "monitor.json"))
    monkeypatch.setenv("PULSE_MONITOR_ENABLED", "false")
    monkeypatch.setenv("PULSE_SCHEDULE_FILE", str(tmp_path / "schedules.json"))
    monkeypatch.setenv("PULSE_CLAUDE_RUN_FIRMS", "40")
    if fire:
        monkeypatch.setenv("PULSE_CLAUDE_FIRE_URL", FIRE)
        monkeypatch.setenv("PULSE_CLAUDE_FIRE_TOKEN", "t" * 30)
    get_settings.cache_clear()
    return create_app()


ADMIN = {"X-Tenant-Id": "EVAM", "X-User-Email": "desk@example.com", "X-User-Roles": "Admin"}


def test_the_button_is_for_admins_says_when_it_is_not_set_up_and_never_doubles(
        monkeypatch, tmp_path):
    try:
        with TestClient(_app(monkeypatch, tmp_path, fire=False)) as client:
            status = client.get("/v1/news/agents", headers=ADMIN).json()
            assert not status["claude"]["can_start"] and "Not set up" in status["claude"]["why"]
            assert "does not report tokens" in status["tokens"]
            r = client.post("/v1/news/agents/claude/run", json={}, headers=ADMIN)
            assert r.status_code == 503
        fired: list[int] = []

        async def fake_fire(client, url, token, cap):
            fired.append(cap)
            return {"session_id": "s1", "session_url": "https://claude.ai/code/s1"}

        monkeypatch.setattr(agentrun, "fire", fake_fire)
        with TestClient(_app(monkeypatch, tmp_path, fire=True)) as client:
            viewer = {**ADMIN, "X-User-Roles": "Analyst"}
            assert client.post("/v1/news/agents/claude/run", json={},
                               headers=viewer).status_code == 403
            r = client.post("/v1/news/agents/claude/run", json={"firms": 500}, headers=ADMIN)
            assert r.status_code == 202 and fired == [40], "never above the server's limit"
            again = client.post("/v1/news/agents/claude/run", json={}, headers=ADMIN)
            assert again.status_code == 409 and fired == [40], "one run at a time"
            runs = client.get("/v1/news/agents", headers=ADMIN).json()["runs"]
            assert runs[0]["session_url"] == "https://claude.ai/code/s1"
            assert runs[0]["cap"] == 40 and runs[0]["by"] == "desk@example.com"
    finally:
        get_settings.cache_clear()


# --------------------------------------------------------------------------- #
# Depth: measured and told, never a gate
# --------------------------------------------------------------------------- #
def test_a_full_sweep_must_go_beyond_the_name_search():
    from tests.test_news_bot import FULL_SEARCHED
    assert bot.grade(FULL_SEARCHED, ["Asha Rao"])["ok"]
    thin = bot.grade(["Acme Solar fraud OR default", "Acme Solar Surat"], ["Asha Rao"])
    assert not thin["ok"] and (thin["searches"], thin["pages"]) == (2, 0)
    said = " ".join(thin["missing"])
    assert "pages" not in said, "titles and snippets are enough: opening is not required"
    for part in ("at least 10 searches", "company registry",
                 "rating agencies", "NCLT, IBBI", "Hindi", "promoters and directors"):
        assert part in said, part


@pytest.mark.asyncio
async def test_a_thin_report_is_filed_and_counted_and_the_agent_is_told_what_it_skipped(
        tmp_path):
    m, filed = monitor(tmp_path, FakeSearch(), None)
    await m.bot_worklist("EVAM", 5, agent="claude", **ASK)
    client = pages({"https://www.crisil.example/rationale/acme": html(
        "CRISIL: Acme Solar Private Limited — delays in debt servicing")})
    out = await m.bot_findings("EVAM", "f1", {"firm": "f1", "items": [found()],
                                              "searched": ["Acme Solar default"]},
                               client, source="Claude", agent="claude")
    assert out["filed"] == 1, "every story goes to the Register, however thin the search"
    assert out["depth"] == "full" and not out["depth_ok"] and "Filed." in out["message"]
    assert m.store.firm("EVAM", "f1")["deep_ok_at"], "searched today: not offered again"
    assert m.agent_runs("EVAM")[0]["shallow"] == 1
    assert m.bot_night("EVAM")["shallow"] == 1


@pytest.mark.asyncio
async def test_a_settled_firm_is_not_measured_against_the_full_method(tmp_path):
    m, _ = monitor(tmp_path, FakeSearch(), None)
    st = m.store.firm("EVAM", "f1")
    st["card"] = {"legal_name": "Acme Solar Private Limited", "confidence": "high"}
    st["deep_ok_at"] = time.time() - 86400
    out = await m.bot_findings("EVAM", "f1", {"firm": "f1", "items": [],
                                              "searched": ["Acme Solar default",
                                                           "एक्मे सोलर धोखाधड़ी", "એક્મે સોલાર સુરત",
                                                           "\"Asha Rao\" fraud"]},
                               pages({}), source="Claude", agent="claude")
    assert out["depth"] == "daily" and out["depth_ok"], "four searches, not the full ten"


def test_a_thin_report_through_the_route_is_answered_not_a_server_error(
        monkeypatch, tmp_path):
    """The answer's 'message' must not reach the log as a field: logging reserves it."""
    import logging

    import tests.test_news_bot as tb
    monkeypatch.setenv("PULSE_BOT_KEY", tb.KEY)
    try:
        with TestClient(_app(monkeypatch, tmp_path, fire=False)) as client:
            async def watched(tenant):
                return [FIRM]
            client.app.state.monitor.watched = watched
            logging.getLogger("pulse").setLevel(logging.INFO)   # as the service runs
            r = client.post("/v1/news/bot/findings", headers={"X-Bot-Key": tb.KEY,
                            "X-Bot-Agent": "claude"},
                            json={"firm": "f1", "items": [], "searched": ["Acme Solar"]})
            assert r.status_code == 200 and r.json()["depth_ok"] is False
            assert "Filed." in r.json()["message"]
    finally:
        get_settings.cache_clear()


# --------------------------------------------------------------------------- #
# A sweep: every firm again, at full depth, over a set window
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_a_sweep_hands_every_firm_once_at_full_depth_over_its_window(tmp_path):
    firms = [{**FIRM, "id": f"f{i}", "name": f"Acme{i} Solar", "aliases": []} for i in range(3)]
    m, _ = monitor(tmp_path, FakeSearch(), None, firms)
    # f0 was searched today and its identity is settled: normally not due till tomorrow,
    # and then only at the daily depth over a day or two.
    st = m.store.firm("EVAM", "f0")
    st["card"] = {"legal_name": "Acme0 Solar Private Limited", "confidence": "high"}
    st["deep_ok_at"] = time.time()
    assert [g["firm"] for g in await m.bot_worklist("EVAM", 10, agent="claude", **ASK)] \
        == ["f1", "f2"]
    for f in ("f1", "f2"):
        m.store.firm("EVAM", f).pop("bot_handed_at")
    sweep = await m.start_sweep("EVAM", "claude", 30, by="desk@example.com")
    assert sweep["total"] == 3
    got = await m.bot_worklist("EVAM", 10, agent="claude", **ASK)
    assert sorted(g["firm"] for g in got) == ["f0", "f1", "f2"]
    assert all(g["depth"] == "full" for g in got), "the settled firm too"
    span = {g["window"]["from"] for g in got}
    assert len(span) == 1 and (time.time() - time.mktime(time.strptime(span.pop(),
                                                                       "%Y-%m-%d"))) > 29 * 86400
    out = await m.bot_findings("EVAM", "f0", {"firm": "f0", "items": [],
                                              "searched": ["Acme0 Solar"]},
                               pages({}), source="Claude", agent="claude")
    assert out["depth"] == "full" and out["depth_ok"] is False, "measured as full"
    assert m.sweeps("EVAM")["claude"]["covered"] == 1
    # The other two are out on their lease: not handed twice, and the sweep waits for them.
    assert await m.bot_worklist("EVAM", 10, agent="claude", **ASK) == []
    assert m.sweeps("EVAM")["claude"]["open"]
    for f in ("f1", "f2"):
        await m.bot_findings("EVAM", f, {"firm": f, "items": [], "searched": ["x"]},
                             pages({}), source="Claude", agent="claude")
    assert await m.bot_worklist("EVAM", 10, agent="claude", **ASK) == []
    done = m.sweeps("EVAM")["claude"]
    assert not done["open"] and done["covered"] == 3
    # Ended: back to the ordinary nightly rule (all three searched today).
    assert await m.bot_worklist("EVAM", 10, agent="claude", **ASK) == []


@pytest.mark.asyncio
async def test_a_sweep_is_the_agents_own_and_its_window_is_bounded(tmp_path):
    m, _ = monitor(tmp_path, FakeSearch(), None)
    sweep = await m.start_sweep("EVAM", "claude", 400, by="ops")
    assert sweep["days"] == 90
    st = m.store.firm("EVAM", "f1")
    st["card"] = {"legal_name": "Acme Solar Private Limited"}
    st["deep_ok_at"] = time.time()
    assert await m.bot_worklist("EVAM", 5, agent="grok", **ASK) == [], \
        "Grok is not working Claude's sweep"
    assert [g["firm"] for g in await m.bot_worklist("EVAM", 5, agent="claude", **ASK)] == ["f1"]


def test_the_operator_command_opens_a_sweep_the_next_worklist_completes(tmp_path):
    from app.news import monitor as mon
    from app.news import sweep_cli
    path = str(tmp_path / "monitor.json")
    mon.MonitorStore(path).save()
    assert sweep_cli.main(["--file", path, "--days", "30", "--tenant", "evam"]) == 0
    sw = mon.MonitorStore(path).tenant("EVAM")["sweeps"]["claude"]
    assert sw["days"] == 30 and sw["total"] == 0 and sw["by"] == "operator"
    assert sweep_cli.main(["--file", str(tmp_path / "none.json")]) == 1


def test_only_admins_open_a_sweep_and_the_status_shows_it(monkeypatch, tmp_path):
    try:
        with TestClient(_app(monkeypatch, tmp_path, fire=False)) as client:
            async def watched(tenant):
                return [FIRM]
            client.app.state.monitor.watched = watched
            viewer = {**ADMIN, "X-User-Roles": "Analyst"}
            assert client.post("/v1/news/agents/claude/sweep", json={"days": 30},
                               headers=viewer).status_code == 403
            assert client.post("/v1/news/agents/gemini/sweep", json={},
                               headers=ADMIN).status_code == 404
            r = client.post("/v1/news/agents/claude/sweep", json={"days": 30}, headers=ADMIN)
            assert r.status_code == 201 and r.json()["sweep"]["total"] == 1
            sw = client.get("/v1/news/agents", headers=ADMIN).json()["sweeps"]["claude"]
            assert sw["open"] and sw["covered"] == 0 and sw["by"] == "desk@example.com"
    finally:
        get_settings.cache_clear()


# --------------------------------------------------------------------------- #
# Daily only: the whole book every day, the last day's news
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_daily_only_gives_every_firm_the_short_search_over_the_last_day(tmp_path):
    from datetime import datetime, timedelta

    from app.news.monitor import desk_tz
    firms = [{**FIRM, "id": f"f{i}", "name": f"Acme{i} Solar", "aliases": []} for i in range(3)]
    m, _ = monitor(tmp_path, FakeSearch(), None, firms)
    m.bot_daily_only = True
    now = datetime.now(desk_tz())
    m.store.firm("EVAM", "f0")["deep_ok_at"] = (now - timedelta(days=1)).timestamp()
    m.store.firm("EVAM", "f1")["deep_ok_at"] = (now - timedelta(days=4)).timestamp()
    got = {g["firm"]: g for g in await m.bot_worklist("EVAM", 25, agent="claude", **ASK)}
    assert {g["depth"] for g in got.values()} == {"daily"}, "no settled identity needed"

    def back(f):
        return (now.date() - datetime.strptime(got[f]["window"]["from"], "%Y-%m-%d").date()).days
    assert back("f0") <= 2, "searched yesterday: the last day, with the usual overlap"
    assert back("f1") == 5, "missed nights are caught up"
    assert back("f2") == 7, "never searched: a week, not a month"
    out = await m.bot_findings("EVAM", "f2", {"firm": "f2", "items": [],
                                              "searched": ["Acme2 Solar news default",
                                                           "एक्मे सोलर धोखाधड़ी", "એક્મે સોલાર સુરત",
                                                           "\"Asha Rao\" fraud"]},
                               pages({}), source="Claude", agent="claude")
    assert out["depth"] == "daily" and out["depth_ok"], "not called thin for four searches"
    await m.start_sweep("EVAM", "claude", 30, by="ops")
    m.store.firm("EVAM", "f2").pop("bot_handed_at", None)
    swept = await m.bot_worklist("EVAM", 25, agent="claude", **ASK)
    f2 = next(g for g in swept if g["firm"] == "f2")
    assert f2["depth"] == "daily" and f2["first_sweep"], "the backlog, at the short depth"
    assert (now.date() - datetime.strptime(f2["window"]["from"], "%Y-%m-%d").date()).days >= 29
    out = await m.bot_findings("EVAM", "f2", {"firm": "f2", "items": [], "searched": ["a", "b"]},
                               pages({}), source="Claude", agent="claude")
    assert out["depth_ok"] and m.sweeps("EVAM")["claude"]["covered"] == 1


def test_the_setting_reaches_the_monitor(monkeypatch, tmp_path):
    monkeypatch.setenv("PULSE_BOT_DAILY_ONLY", "true")
    try:
        with TestClient(_app(monkeypatch, tmp_path, fire=False)) as client:
            assert client.app.state.monitor.bot_daily_only is True
    finally:
        get_settings.cache_clear()
