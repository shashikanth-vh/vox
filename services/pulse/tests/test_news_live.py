"""The live channel: publishers' feeds and sector searches read all day, each new story
that names a watched firm filed at once — with when it was seen and published — and
turned into a lead the search agents take further. Plus the agents' natural sources:
a LinkedIn or X post is never opened by PULSE and is held for a person, on the agent's
verbatim quote. Nothing reaches the internet; feeds are a fake transport. Firm names are
made up. Run with PULSE_TESTS_NO_REGISTER=1."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from email.utils import format_datetime
from typing import Any
from xml.etree import ElementTree  # noqa: S405 - only the exception class

import httpx
import pytest

from app.news import bot, live
from tests.test_news_analyst import FIRM, found, monitor
from tests.test_news_bot import pages
from tests.test_news_monitor import FakeSearch

ASK = {"first_sweep_days": 30, "least_days": 2, "lease_s": 3600}


def rss(*items: tuple[str, str, float | None], desc: str = "") -> str:
    """An RSS body: (title, link, published epoch or None)."""
    out = []
    for title, link, pub in items:
        date = (f"<pubDate>{format_datetime(datetime.fromtimestamp(pub, UTC))}"
                f"</pubDate>" if pub else "")
        out.append(f"<item><title>{title}</title><link>{link}</link>{date}"
                   f"<description>{desc}</description></item>")
    return f"<rss><channel>{''.join(out)}</channel></rss>"


def atom(title: str, link: str, updated: str) -> str:
    return ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>' + title
            + f'</title><link href="{link}"/><updated>{updated}</updated></entry></feed>')


class LiveSearch(FakeSearch):
    """The monitor's search, with the gate the channel's sector queries go through."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        super().__init__()
        self.client = client
        self.gated: list[str] = []

    async def http(self) -> Any:
        return self.client

    async def _gated(self, name, gated, max_wait, call, retries=0):
        self.gated.append(name)
        return await call()


def web(routes: dict[str, str]) -> httpx.AsyncClient:
    def serve(request: httpx.Request) -> httpx.Response:
        for prefix, body in routes.items():
            if str(request.url).startswith(prefix):
                return httpx.Response(200, text=body)
        return httpx.Response(404)
    return httpx.AsyncClient(transport=httpx.MockTransport(serve))


def channel(tmp_path, routes: dict[str, str], feeds: tuple[live.Feed, ...], *,
            google: int = 0, firms=None):
    client = web(routes)
    m, filed = monitor(tmp_path, LiveSearch(client), None, firms)
    cfg = live.LiveConfig(google_per_cycle=google, official_every_s=10**9)
    ch = live.LiveChannel(m, cfg, client=client)
    # Only the feeds this test names; the official read is pushed out of the way.
    ch.config.feeds = lambda: feeds  # type: ignore[method-assign]
    m.store.tenant("EVAM")["official"] = {"SEBI": {"at": time.time(), "ok": True}}
    return ch, m, filed


FEED = live.Feed("Test Business", "https://feeds.example/biz")


def nse_item(link: str, subject: str) -> str:
    """An exchange announcement: the company in the title, the subject below it."""
    return (f"<item><title>Acme Solar Limited</title><link>{link}</link>"
            f"<description>{subject}</description></item>")


# --------------------------------------------------------------------------- parsing
def test_rss_and_atom_read_into_one_shape_with_the_publish_time():
    now = time.time()
    items = live.parse_feed(rss(("Acme Solar wins order - ET", "https://et.example/a", now)),
                            "ET")
    assert items[0]["title"] == "Acme Solar wins order - ET"
    assert abs(items[0]["published"] - now) < 2 and len(items[0]["when"]) == 8
    a = live.parse_feed(atom("Acme Solar NCLT", "https://x.example/b",
                             "2026-12-18T04:00:00Z"), "X")
    assert a[0]["url"] == "https://x.example/b" and a[0]["published"] == datetime(
        2026, 12, 18, 4, tzinfo=UTC).timestamp()
    assert live.parse_feed(rss(("No date", "https://n.example/c", None)), "N")[0][
        "published"] is None


def test_a_feed_that_is_not_xml_raises_for_the_caller_to_name():
    # defusedxml raises the standard library's ParseError for malformed XML.
    with pytest.raises(ElementTree.ParseError):
        live.parse_feed("<html>captcha", "X")


def test_extra_feeds_come_from_name_and_url_pairs():
    got = live.parse_extra_feeds("Local Daily|https://local.example/rss, junk, |ftp://x")
    assert got == (live.Feed("Local Daily", "https://local.example/rss"),)


# --------------------------------------------------------------------------- matching
def test_the_matcher_uses_the_monitors_name_rules():
    m = live.Matcher([FIRM, {**FIRM, "id": "f2", "name": "Clear Beam Power",
                             "legal_name": "", "aliases": []}])
    hit = m.firms_in({"title": "NCLT admits plea against Acme Solar", "snippet": ""})
    assert [f["id"] for f, _ in hit] == ["f1"]
    assert m.firms_in({"title": "acme solar flare seen by telescope", "snippet": ""}) == [], \
        "the words in lower case are not the firm's name"
    assert m.firms_in({"title": "Markets close higher", "snippet": ""}) == []


def test_an_exchange_announcement_is_graded_on_its_description_too():
    v = live.severity_of({"title": "Acme Solar Limited",
                          "snippet": "Intimation of default in payment of interest"},
                         "filings")
    assert v["severity"] in ("UGLY", "BAD")


# --------------------------------------------------------------------------- the cycle
@pytest.mark.asyncio
async def test_a_new_story_naming_a_firm_is_filed_at_once_with_when_it_was_seen(tmp_path):
    pub = time.time() - 40 * 60
    body = rss(("NCLT admits insolvency plea against Acme Solar", "https://et.example/1", pub),
               ("Markets close higher", "https://et.example/2", pub))
    ch, m, filed = channel(tmp_path, {FEED.url: body}, (FEED,))
    out = await ch.cycle("EVAM")
    assert (out["new"], out["matched"], out["filed"]) == (2, 1, 1)
    row = filed[0]
    assert row["entity_id"] == "f1" and row["signal"] in ("RED", "AMBER")
    p = row["payload"]
    assert p["via"] == "Live: Test Business" and p["seen_at"] >= pub
    assert p["published_at"].startswith(datetime.fromtimestamp(pub, UTC)
                                        .strftime("%Y-%m-%dT%H"))
    st = ch.status("EVAM")
    assert st["recent"][0]["lag_minutes"] in range(39, 42)
    assert st["feeds"][0]["ok"] and st["feeds"][0]["matched"] == 1
    # The next cycle has seen it: nothing filed twice.
    again = await ch.cycle("EVAM")
    assert (again["new"], again["filed"]) == (0, 0) and len(filed) == 1


@pytest.mark.asyncio
async def test_an_adverse_live_story_becomes_a_lead_handed_first_at_the_lead_depth(tmp_path):
    firms = [FIRM, {**FIRM, "id": "f2", "name": "Clear Beam Power", "legal_name": "",
                    "aliases": [], "cin": ""}]
    body = rss(("Police raid Acme Solar office over GST fraud", "https://et.example/r",
                time.time()))
    ch, m, _ = channel(tmp_path, {FEED.url: body}, (FEED,), firms=firms)
    await ch.cycle("EVAM")
    got = await m.bot_worklist("EVAM", 1, agent="claude", **ASK)
    assert got[0]["firm"] == "f1" and got[0]["depth"] == "lead"
    assert got[0]["leads"][0]["url"] == "https://et.example/r"
    assert got[0]["leads"][0]["found_by"] == "Live: Test Business"
    report = {"firm": "f1", "items": [], "searched": ["Acme Solar GST raid order"]}
    out = await m.bot_findings("EVAM", "f1", report, pages({}), source="Claude",
                               agent="claude")
    assert out["depth_ok"]
    assert not m.store.firm("EVAM", "f1").get("leads"), "a lead is taken once"
    assert m.agent_runs("EVAM")[0]["leads"] == 1


@pytest.mark.asyncio
async def test_an_old_story_is_seen_but_not_filed_and_a_failed_feed_is_named(tmp_path):
    old = time.time() - 10 * 86400
    body = rss(("Acme Solar defaults on loan", "https://et.example/old", old))
    broken = live.Feed("Broken", "https://broken.example/rss")
    ch, m, filed = channel(tmp_path, {FEED.url: body}, (FEED, broken))
    out = await ch.cycle("EVAM")
    assert (out["new"], out["old"], out["filed"]) == (1, 1, 0) and filed == []
    feeds = {f["name"]: f for f in ch.status("EVAM")["feeds"]}
    assert not feeds["Broken"]["ok"] and feeds["Broken"]["error"] == "HTTP 404"
    assert out["feeds_ok"] == 1


@pytest.mark.asyncio
async def test_exchange_filings_are_filed_only_when_adverse(tmp_path):
    nse = live.Feed("NSE announcements", "https://nse.example/rss", "filings")
    body = ("<rss><channel>"
            + nse_item("https://nse.example/1", "Board meeting intimation")
            + nse_item("https://nse.example/2", "Default in payment of interest on loans")
            + "</channel></rss>")
    ch, m, filed = channel(tmp_path, {nse.url: body}, (nse,))
    await ch.cycle("EVAM")
    assert [r["url"] for r in filed] == ["https://nse.example/2"]


@pytest.mark.asyncio
async def test_sector_searches_go_through_the_google_gate_in_turn(tmp_path):
    body = rss(("Solar firm Acme Solar faces NCLT plea", "https://gn.example/1", time.time()))
    ch, m, filed = channel(tmp_path, {"https://news.google.com/": body}, (), google=3)
    out = await ch.cycle("EVAM")
    assert m.search.gated == ["Google News"] * 3 and out["searches"] == 3
    assert len(filed) == 1 and filed[0]["payload"]["via"] == "Live: Google News (sector)"
    await ch.cycle("EVAM")
    assert ch.state("EVAM")["query_at"] == 6 % len(live.SECTOR_QUERIES)


# --------------------------------------------------------------------------- natural sources
@pytest.mark.asyncio
async def test_a_linkedin_post_is_settled_by_the_agents_with_no_person_in_the_loop(tmp_path):
    m, filed = monitor(tmp_path, FakeSearch(), None)
    opened: list[str] = []

    def serve(request: httpx.Request) -> httpx.Response:
        opened.append(str(request.url))
        return httpx.Response(200, text="<html>Sign in</html>")

    client = httpx.AsyncClient(transport=httpx.MockTransport(serve))
    post = found(headline="Employees say Acme Solar has not paid salaries since August",
                 url="https://www.linkedin.com/posts/someone_acme-activity-1",
                 publisher="LinkedIn", bucket="UGLY", matter_id="salaries",
                 quote="Acme Solar Private Limited has not paid our salaries since August")
    bare = found(headline="Acme Solar plant shut", url="https://x.com/someone/status/1",
                 publisher="X", bucket="BAD", matter_id="plant shut")
    report = {"firm": "f1", "items": [post, bare], "searched": ["site:linkedin.com Acme"]}
    await m.bot_findings("EVAM", "f1", report, client, source="Claude", agent="claude")
    assert opened == [], "PULSE never opens LinkedIn or X"
    assert [r["url"] for r in filed] == [
        "https://www.linkedin.com/posts/someone_acme-activity-1"], \
        "a post without a quote naming the firm is not filed"
    row = filed[0]
    reading = row["payload"]["analyst"]
    assert row["payload"]["channel"] == "LinkedIn" and "not paid our salaries" in row["summary"]
    assert reading["bucket"] == "BAD" and reading["capped_from"] == "UGLY", \
        "a red resting on one post is amber until a second source says it"
    run = m.agent_runs("EVAM")[0]
    assert (run["social"], run["social_refused"]) == (1, 1)
    # The OTHER agent is handed the post to corroborate; the finder is not.
    assert await m.bot_worklist("EVAM", 5, agent="claude", **ASK) == [] or all(
        e["depth"] != "lead" for e in await m.bot_worklist("EVAM", 5, agent="claude", **ASK))
    grok = await m.bot_worklist("EVAM", 5, agent="grok", **ASK)
    assert grok[0]["depth"] == "lead" and grok[0]["leads"][0]["url"].startswith(
        "https://www.linkedin.com/")


def test_each_agent_is_given_its_focus_and_the_natural_sources():
    claude = bot.instructions("https://p.example/bot", "claude")
    grok = bot.instructions("https://p.example/bot", "grok")
    assert "site:linkedin.com/posts" in claude and "NEVER sign in" in claude
    assert "YOUR FOCUS (Claude)" in claude and "YOUR FOCUS (Grok)" in grok
    assert '"lead"' in claude and "PRIMARY record" in claude
    assert bot.social_of("https://in.linkedin.com/posts/x") == "LinkedIn"
    assert bot.social_of("https://twitter.com/a/status/1") == "X"
    assert bot.social_of("https://economictimes.example/a") == ""


def test_the_status_route_answers_the_channel(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.config import get_settings
    from app.main import create_app

    monkeypatch.setenv("PULSE_MONITOR_FILE", str(tmp_path / "m.json"))
    monkeypatch.setenv("PULSE_LIVE_ENABLED", "false")
    get_settings.cache_clear()
    try:
        with TestClient(create_app()) as c:
            r = c.get("/v1/news/live", headers={"X-Tenant-Id": "EVAM"})
            assert r.status_code == 200, r.text
            j = r.json()
            assert j["enabled"] is False and j["feeds_total"] >= 40
            assert j["queries_total"] == len(live.SECTOR_QUERIES)
    finally:
        get_settings.cache_clear()
