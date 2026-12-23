"""The search agents as readers: the stories PULSE filed unread are handed out, read,
and the verdict applied to the Register row — re-graded with the reading kept, or set
aside (a namesake, a repeat) and dismissed with the reason, never deleted. Every firm
here is made up; nothing reaches the internet. Run with PULSE_TESTS_NO_REGISTER=1."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.news import bot, reading
from app.news import mcp as newsmcp
from app.news import monitor as mon
from tests.test_news_analyst import FIRM, verdict
from tests.test_news_bot import html, pages, public_hosts  # noqa: F401 - autouse

KEY = "k" * 40
TODAY = datetime.now()


def day(ago: int = 0) -> str:
    return (TODAY - timedelta(days=ago)).strftime("%Y%m%d")


def row(rid: str, title: str, severity: str = "GOOD", ago: int = 0, **payload: Any) -> dict:
    return {"id": rid, "entity_id": FIRM["id"], "intel_type": "News", "title": title,
            "url": f"https://news.example/{rid}", "summary": f"{title}.", "row_version": 2,
            "signal": mon.SIGNAL_OF[severity],
            "payload": {"monitor": True, "severity": severity, "when": day(ago),
                        "publisher": "Example Times", **payload}}


def desk(tmp_path, rows: list[dict], *, fail: set[str] | None = None):
    updates: list[tuple[dict, dict]] = []

    async def read(tenant: str) -> list[dict]:
        return rows

    async def write(tenant: str, r: dict, data: dict) -> None:
        if r["id"] in (fail or set()):
            raise RuntimeError("version conflict")
        updates.append((r, data))

    async def firms(tenant: str) -> list[dict]:
        return [FIRM]

    m = mon.Monitor(mon.MonitorStore(str(tmp_path / "monitor.json")), None, firms, None,
                    mon.MonitorConfig(sebi=False, ibbi=False, nse=False, ratings=False,
                                      nclt=False), ["EVAM"],
                    rows=read, update=write)
    return m, updates


def said(story: str, **kw: Any) -> dict[str, Any]:
    return {"story": story, **verdict(**kw)}


NO_WEB = pages({})


# --------------------------------------------------------------------------- #
# The queue
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_only_unread_stories_are_handed_out_adverse_first_and_once(tmp_path):
    rows = [row("old-win", "Acme Solar wins 20 MW order", ago=1),
            row("new-win", "Acme Solar opens Surat plant"),
            row("bad", "Acme Solar lender moves NCLT", "BAD", ago=2),
            row("too-old", "Acme Solar order", ago=20),
            row("read", "Acme Solar CRISIL action", "BAD", analyst={"bucket": "BAD"}),
            row("not-read", "Acme Solar fined", "BAD", ago=1,
                analyst={"read": "not_read", "why": "the analyst is out of credit"}),
            row("person", "Asha Rao honoured", about="Director · Asha Rao"),
            {**row("gone", "Acme Solar namesake"), "is_dismissed": True},
            {**row("record", "SEBI order"), "intel_type": "Regulatory"}]
    m, _ = desk(tmp_path, rows)
    got = await m.reading_queue("evam", "claude", 10)
    assert [s["story"] for s in got] == ["not-read", "bad", "new-win", "old-win"], \
        "unread and in the window; adverse first, newest first within each"
    first = got[0]
    assert first["profile"]["name"] == "Acme Solar" and "remarks" not in first["profile"], \
        "public facts only: the desk's own record never goes out"
    assert first["radar_grade"] == "BAD" and first["url"].endswith("/not-read")
    assert await m.reading_queue("evam", "grok", 10) == [], "leased: one reader a story"
    lease = m.store.tenant("EVAM")["reading"]["leased"]
    for v in lease.values():
        v["at"] = time.time() - reading.READ_LEASE_S - 1
    assert len(await m.reading_queue("evam", "grok", 10)) == 4, "an unanswered lease lapses"
    assert len(await m.reading_queue("evam", "claude", 10, days=30)) == 1, "a wider window"
    assert m.agent_runs("EVAM")[0]["to_read"] >= 4


# --------------------------------------------------------------------------- #
# The readings
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_a_namesake_is_set_aside_and_a_misgraded_win_regraded(tmp_path):
    rows = [row("chip", "Acme Solar Corp shares jump on chip demand"),
            row("margin", "Acme Solar Q2 results: revenue growth and profit pressure")]
    m, updates = desk(tmp_path, rows)
    await m.reading_queue("EVAM", "claude", 10)
    out = await m.file_readings("EVAM", "claude", [
        said("chip", bucket="REJECT", reject_code="NAMESAKE", identity="namesake",
             identity_basis="a US chip maker, not the Surat module maker"),
        said("margin", bucket="WATCH", event_type="results", matter_id="Q2 FY27",
             what="Margins fell; payables tripled", stage="reported", role="subject")],
        NO_WEB)
    assert out["read"] == 2 and out["set_aside"] == 1 and out["regraded"] == 1
    (r1, d1), (r2, d2) = updates
    assert r1["row_version"] == 2, "written at the version read"
    assert d1["is_dismissed"] is True and d1["payload"]["dismissed_by"] == "reader"
    assert d1["payload"]["set_aside"].startswith("NAMESAKE: a US chip maker")
    assert d2["signal"] == "AMBER" and d2["payload"]["severity"] == "BAD"
    assert d2["payload"]["category"] == "watch"
    assert d2["payload"]["analyst"]["bucket"] == "WATCH"
    assert d2["payload"]["analyst"]["model"] == "Claude (agent)"
    assert d2["payload"]["read_by"] == "claude" and d2["payload"]["publisher"] == "Example Times"
    assert m.store.firm("EVAM", FIRM["id"]).get("flagged_at"), "read as adverse: searched first"
    run = m.agent_runs("EVAM")[0]
    assert (run["read"], run["regraded"], run["set_aside"]) == (2, 1, 1)
    # Read now: not handed out again, and a second answer for it is refused.
    rows[1]["payload"] = d2["payload"]
    assert await m.reading_queue("EVAM", "grok", 10) == []
    again = await m.file_readings("EVAM", "grok", [said("chip", bucket="BAD")], NO_WEB)
    assert again["results"][0] == {"story": "chip", "ok": False, "error": "already read"}


@pytest.mark.asyncio
async def test_a_second_report_of_an_event_is_set_aside_as_a_repeat(tmp_path):
    rows = [row("a", "Lender drags Acme Solar to NCLT", "UGLY"),
            row("b", "Acme Solar faces insolvency plea", "UGLY")]
    m, updates = desk(tmp_path, rows)
    await m.reading_queue("EVAM", "claude", 10)
    out = await m.file_readings("EVAM", "claude", [said("a"), said("b")], NO_WEB)
    assert [r["outcome"] for r in out["results"]] == ["re-graded UGLY → BAD",
                                                      "set aside: REPEAT"]
    assert "REPEAT" in updates[1][1]["payload"]["set_aside"]
    assert len(m.store.tenant("EVAM")["events"][FIRM["id"]]) == 1


@pytest.mark.asyncio
async def test_only_the_reader_a_story_was_handed_to_may_answer_for_it(tmp_path):
    """A key that can report is not a licence to dismiss any unread story on the desk."""
    rows = [row("a", "Acme Solar unit sealed", "BAD"), row("b", "Acme Solar fined", "BAD")]
    m, updates = desk(tmp_path, rows)
    out = await m.file_readings("EVAM", "grok", [said("a", bucket="REJECT",
                                                      reject_code="NAMESAKE")], NO_WEB)
    assert out["results"][0] == {"story": "a", "ok": False, "error":
                                 "not handed to you — ask for the reading queue first"}
    await m.reading_queue("EVAM", "claude", 10)
    out = await m.file_readings("EVAM", "grok", [said("b", bucket="REJECT",
                                                      reject_code="NAMESAKE")], NO_WEB)
    assert out["refused"] == 1 and "leased to another reader" in out["results"][0]["error"]
    assert updates == [], "nothing dismissed"


@pytest.mark.asyncio
async def test_a_rules_adverse_story_a_reader_set_aside_reaches_the_digests_check_list(tmp_path):
    """The digest's "set aside, check them" list is built from what was judged: a story the
    rules had as UGLY that an agent dismissed must be on it, or no person sees a wrong call."""
    rows = [row("chip", "Acme Solar promoter arrested", "UGLY")]
    m, _ = desk(tmp_path, rows)
    await m.reading_queue("EVAM", "claude", 10)
    await m.file_readings("EVAM", "claude", [
        said("chip", bucket="REJECT", reject_code="NAMESAKE", identity="namesake",
             identity_basis="a namesake in another state")], NO_WEB)
    today = datetime.now(mon.desk_tz()).strftime("%Y-%m-%d")
    _, coverage = mon.findings_digest([], [FIRM], m.store.tenant("EVAM"), today, today)
    assert coverage["set_aside_count"] == 1
    (aside,) = coverage["set_aside"]
    assert aside["code"] == "NAMESAKE" and aside["title"] == "Acme Solar promoter arrested"
    assert "a namesake in another state" in aside["why"]


@pytest.mark.asyncio
async def test_a_reading_the_register_refused_is_offered_again_and_leaves_no_event(tmp_path):
    rows = [row("a", "Lender drags Acme Solar to NCLT", "UGLY")]
    m, updates = desk(tmp_path, rows, fail={"a"})
    await m.reading_queue("EVAM", "claude", 10)
    out = await m.file_readings("EVAM", "claude", [said("a")], NO_WEB)
    assert out["failed"] == 1 and not out["results"][0]["ok"] and updates == []
    assert m.store.tenant("EVAM")["events"][FIRM["id"]] == [], "no event the desk was not told"
    assert [s["story"] for s in await m.reading_queue("EVAM", "claude", 10)] == ["a"]


@pytest.mark.asyncio
async def test_a_bad_answer_is_refused_by_name_and_another_link_kept_only_if_it_opens(tmp_path):
    rows = [row("a", "Acme Solar fined by pollution board", "BAD"),
            row("b", "Acme Solar unit sealed", "BAD")]
    m, updates = desk(tmp_path, rows)
    await m.reading_queue("EVAM", "claude", 10)
    client = pages({"https://board.example/order": html("Acme Solar Private Limited")})
    out = await m.file_readings("EVAM", "claude", [
        {"story": "a", "bucket": "MAYBE"},
        said("b", evidence_url="https://board.example/order"),
        said("zzz"),
    ], client)
    errors = {r["story"]: r.get("error") for r in out["results"] if not r["ok"]}
    assert errors == {"a": "the analyst's verdict had no bucket",
                      "zzz": "not a story from the reading queue"}
    assert updates[0][1]["payload"]["analyst"]["evidence_url"] == "https://board.example/order"
    await m.file_readings("EVAM", "claude", [
        said("a", evidence_url="https://elsewhere.example/x", event_type="environmental",
             matter_id="pollution board fine")], NO_WEB)
    reading_a = updates[1][1]["payload"]["analyst"]
    assert "evidence_url" not in reading_a and "not on a page" in reading_a["evidence_note"]


# --------------------------------------------------------------------------- #
# The agents are told, and the doors
# --------------------------------------------------------------------------- #
def test_both_instructions_and_the_connector_carry_the_reading_queue():
    http = bot.instructions("https://edge/pulse/v1/news/bot", "claude")
    assert "https://edge/pulse/v1/news/bot/reading" in http and "/readings" in http
    assert "desk's reader" in http, "Claude reads first"
    tools = {t["name"] for t in newsmcp.TOOLS}
    assert {"get_stories_to_read", "file_readings"} <= tools
    assert "get_stories_to_read" in newsmcp.instructions("grok")


def test_the_reading_routes_sit_behind_the_bots_door(monkeypatch, tmp_path):
    monkeypatch.setenv("PULSE_MONITOR_FILE", str(tmp_path / "monitor.json"))
    monkeypatch.setenv("PULSE_MONITOR_ENABLED", "false")
    monkeypatch.setenv("PULSE_SCHEDULE_FILE", str(tmp_path / "schedules.json"))
    monkeypatch.setenv("PULSE_BOT_KEY", KEY)
    get_settings.cache_clear()
    seen: list[tuple[str, Any]] = []

    async def queue(tenant, agent, limit, *, days=7):
        seen.append((agent, limit))
        return []

    async def filed(tenant, agent, readings, client):
        seen.append((agent, len(readings)))
        return {"applied": len(readings), "read": len(readings), "results": []}

    try:
        app = create_app()
        with TestClient(app) as client:
            app.state.monitor.reading_queue = queue
            app.state.monitor.file_readings = filed
            assert client.get("/v1/news/bot/reading").status_code == 401
            got = client.get("/v1/news/bot/reading?limit=99",
                             headers={"X-Bot-Key": KEY, "X-Bot-Agent": "claude"})
            assert got.json()["done"] is True and seen[-1] == ("claude", 99)
            bad = client.post("/v1/news/bot/readings", json={"readings": []},
                              headers={"X-Bot-Key": KEY})
            assert bad.status_code == 400
            ok = client.post("/v1/news/bot/readings", json={"readings": [{"story": "a"}]},
                             headers={"X-Bot-Key": KEY, "X-Bot-Agent": "claude"})
            assert ok.json()["ok"] and seen[-1] == ("claude", 1)
            mcp = client.post("/v1/news/bot/mcp", headers={"X-Bot-Key": KEY}, json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "get_stories_to_read", "arguments": {"limit": 3}}})
            assert mcp.json()["result"]["structuredContent"]["done"] is True
    finally:
        get_settings.cache_clear()



@pytest.mark.asyncio
async def test_a_guess_that_a_story_is_not_ours_keeps_it_on_screen(tmp_path):
    rows = [row("maybe", "Acme Green unveils new range")]
    m, updates = desk(tmp_path, rows)
    await m.reading_queue("EVAM", "claude", 10)
    out = await m.file_readings("EVAM", "claude", [
        said("maybe", bucket="REJECT", reject_code="NAMESAKE", identity="unconfirmed",
             identity_basis="could be another Acme", confidence="low",
             read="headline_only")], NO_WEB)
    (_, data), = updates
    assert out["set_aside"] == 0 and "is_dismissed" not in data
    assert data["payload"]["analyst"]["bucket"] == "SCREENED"
    assert data["payload"]["analyst"]["meaning"].startswith("possibly not about the firm")


@pytest.mark.asyncio
async def test_a_set_aside_row_keeps_the_reading_behind_it(tmp_path):
    rows = [row("chip", "Acme Solar Corp chip rally")]
    m, updates = desk(tmp_path, rows)
    await m.reading_queue("EVAM", "claude", 10)
    await m.file_readings("EVAM", "claude", [
        said("chip", bucket="REJECT", reject_code="NAMESAKE", identity="namesake",
             identity_basis="a US chip maker", read="headline_only")], NO_WEB)
    kept = updates[0][1]["payload"]["reading"]
    assert kept["read"] == "headline_only" and kept["model"] == "Claude (agent)"
