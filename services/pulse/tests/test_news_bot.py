"""The bridge to the outside search agent: its door, its worklist, and what PULSE does
with its report. No test reaches the internet — pages are served by a fake transport.
Firm names are made up. Run standalone with PULSE_TESTS_NO_REGISTER=1."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.news import bot, mailer
from app.news import mcp as newsmcp
from app.news import monitor as mon
from tests.test_news_analyst import FIRM, found, monitor
from tests.test_news_monitor import FakeSearch

KEY = "k" * 40
# The real test, before the fixture below makes every host public.
REAL_PUBLIC_HOST = bot._public_host
# A full sweep as PULSE counts one: the registry, the rating agencies, the tribunals, the
# Hindi and the state's language, the promoters, the business itself: eleven searches.
FULL_SEARCHED = [
    "Acme Solar Private Limited MCA CIN U00000GJ2015PTC000001",
    "\"Acme Solar Private Limited\" fraud OR default OR NCLT OR raid",
    "\"Acme Green\" Surat solar complaint",
    "एक्मे सोलर सूरत",
    "એક્મે સોલાર સુરત",
    "\"Asha Rao\" Acme Solar director",
    "site:crisilratings.com Acme Solar",
    "site:icra.in Acme Solar rating",
    "Acme Solar NCLT IBBI insolvency petition",
    "Acme Solar Surat plant project offtaker",
    "Acme Solar tender order customers",
    "https://www.crisil.example/rationale/acme",
    "https://www.mca.example/company/acme",
]


def pages(routes: dict[str, httpx.Response]) -> httpx.AsyncClient:
    """The web, as far as PULSE opens it."""
    def serve(request: httpx.Request) -> httpx.Response:
        return routes.get(str(request.url), httpx.Response(404))
    return httpx.AsyncClient(transport=httpx.MockTransport(serve))


@pytest.fixture(autouse=True)
def public_hosts(monkeypatch):
    """Every host is public in these tests, except the ones named private."""
    monkeypatch.setattr(bot, "_public_host",
                        lambda host: host not in ("169.254.169.254", "localhost", "internal"))


def html(text: str) -> httpx.Response:
    return httpx.Response(200, text=f"<html><body>{text}</body></html>",
                          headers={"content-type": "text/html"})


# --------------------------------------------------------------------------- #
# PULSE opens every link itself
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_a_link_is_confirmed_only_when_pulse_opens_it_and_it_names_the_firm():
    client = pages({
        "https://news.example/a": html("Acme Solar Private Limited was summoned"),
        "https://news.example/b": html("Another company entirely"),
        "https://news.example/moved": httpx.Response(
            301, headers={"location": "https://news.example/a"}),
        "https://news.example/meta": httpx.Response(
            302, headers={"location": "http://169.254.169.254/latest/meta-data"}),
        "https://www.bseindia.com/x.pdf": httpx.Response(
            200, content=b"%PDF-1.7 ...", headers={"content-type": "application/pdf"}),
        "https://blog.example/x.pdf": httpx.Response(
            200, content=b"%PDF-1.7 ...", headers={"content-type": "application/pdf"}),
    })
    assert await bot.check_link(client, "https://news.example/a", FIRM) == (True, "")
    assert await bot.check_link(client, "https://news.example/moved", FIRM) == (True, "")
    ok, why = await bot.check_link(client, "https://news.example/b", FIRM)
    assert not ok and "does not name the firm" in why
    ok, why = await bot.check_link(client, "https://news.example/meta", FIRM)
    assert not ok and "public web site" in why, "a redirect is checked again"
    for url, said in [("http://localhost:8000/admin", "public web site"),
                      ("javascript:alert(1)", "not a web link"),
                      ("https://news.example/missing", "HTTP 404")]:
        ok, why = await bot.check_link(client, url, FIRM)
        assert not ok and said in why, url
    assert (await bot.check_link(client, "https://www.bseindia.com/x.pdf", FIRM))[0], \
        "an official filing opens: it is the source itself"
    ok, why = await bot.check_link(client, "https://blog.example/x.pdf", FIRM)
    assert not ok and "cannot read" in why


@pytest.mark.asyncio
async def test_an_official_sites_document_is_read_and_a_scan_there_is_not_called_confirmed(
        monkeypatch):
    """A rationale about a namesake on icra.in is not the firm's record because the site is
    official; a scan there is taken on its address, and says it was not read."""
    pdf = {"content-type": "application/pdf"}
    client = pages({
        "https://www.icra.in/own.pdf": httpx.Response(200, content=b"%PDF-own", headers=pdf),
        "https://www.icra.in/other.pdf": httpx.Response(200, content=b"%PDF-other", headers=pdf),
        "https://nclt.gov.in/scan.pdf": httpx.Response(200, content=b"%PDF-scan", headers=pdf)})
    monkeypatch.setattr(bot, "_pdf_words", lambda data: {
        b"%PDF-own": "Rationale: Acme Solar Private Limited, rating reaffirmed",
        b"%PDF-other": "Rationale: Zenith Wires Private Limited, downgraded to D",
        b"%PDF-scan": ""}[data])
    assert await bot.check_link(client, "https://www.icra.in/own.pdf", FIRM) == (True, "")
    ok, why = await bot.check_link(client, "https://www.icra.in/other.pdf", FIRM)
    assert not ok and "does not name the firm" in why
    ok, why = await bot.check_link(client, "https://nclt.gov.in/scan.pdf", FIRM)
    assert ok and why.startswith(bot.NOT_READ)
    got = await bot.accept(client, {"items": [
        found(url="https://nclt.gov.in/scan.pdf", matter_id="scan", bucket="BAD")]},
        FIRM, source="Claude")
    (v,) = (a["verdict"] for a in got["items"])
    assert v["bucket"] == "BAD", "a scan on an official site is not held back"
    assert v["evidence_note"].startswith(bot.NOT_READ), "and it says it was not read"
    assert got["checks"] == {"opened": 1, "confirmed": 0, "not_read": 1}


def test_a_nat64_address_is_not_a_public_host(monkeypatch):
    """64:ff9b::a9fe:a9fe is 169.254.169.254 behind a NAT64 gateway."""
    for addr, public in (("64:ff9b::a9fe:a9fe", False), ("64:ff9b:1::a00:1", False),
                         ("2606:4700::1111", True), ("8.8.8.8", True), ("10.0.0.1", False)):
        monkeypatch.setattr(bot.socket, "getaddrinfo",
                            lambda host, port, a=addr: [(10, 1, 6, "", (a, 0, 0, 0))])
        assert REAL_PUBLIC_HOST("x.example") is public, addr


@pytest.mark.asyncio
async def test_a_page_that_drips_is_given_up_after_the_deadline(monkeypatch):
    """Each phase answers inside its own timeout; the whole fetch still has one."""
    import asyncio

    class Drip(httpx.AsyncByteStream):
        async def __aiter__(self):
            while True:
                await asyncio.sleep(0.05)
                yield b"a"

    client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, stream=Drip(), headers={"content-type": "text/html"})))
    monkeypatch.setattr(bot, "_FETCH_DEADLINE_S", 0.3)
    body, _, _, why = await bot.fetch_page(client, "https://slow.example/a")
    assert body is None and "did not open within" in why


CARD = {"legal_name": "Arun Green Private Limited (brand: Arungreen; formerly Old Sun Works "
                     "Limited, converted May 2025)",
        "parent_or_group": "Subsidiary of Borealis Holding ASA (Oslo)",
        "website": "https://www.hellovolt.in/about",
        "promoters_and_directors": ["Asha Rao"]}


@pytest.mark.parametrize(("page", "confirmed"), [
    ("Arungreen plans a wafer plant", True),              # the brand on its identity card
    ("Old Sun Works was fined", True),                   # its former name
    ("HelloVolt opens a hub", True),                     # the name its website carries
    ("Arun-Green wins an order", True),                  # a hyphen is not another company
    ("Arungreenfield plans a plant", False),              # inside another word
    ("In May 2025 a firm converted its plant", False)])  # the card's remarks are not names
@pytest.mark.asyncio
async def test_a_page_is_about_the_firm_under_any_name_its_card_gives(page, confirmed):
    client = pages({"https://news.example/a": html(page)})
    firm = {"id": "f9", "name": "Arun Green", "card": CARD}
    assert (await bot.check_link(client, "https://news.example/a", firm))[0] is confirmed


def test_an_unsettled_card_gives_no_names_and_a_verb_is_not_a_company():
    firm = {"name": "Acme Vayu", "card": {"legal_name": "UNCONFIRMED - best fit: Other Solar Ltd",
                                          "website": "othersolar.in"}}
    assert bot._names(firm) == ["Acme Vayu"]
    assert bot._prints("ReNew signs a PPA", "ReNew")
    assert not bot._prints("They renew the PPA", "ReNew")
    assert bot._prints("ZEVO adds chargers", "ZE VO")
    assert "Kailash" not in bot._names({"name": "Kailash Group", "card": {
        "legal_name": "Kailash Polytex Private Limited"}})


@pytest.mark.asyncio
async def test_a_linked_companys_page_is_confirmed_only_when_the_card_ties_it(tmp_path):
    """A page about the parent names the parent. It is the right page for a parent's story,
    never for one told as the firm's own, nor for a company only the agent says is linked."""
    page = {"https://n.example/p": html("Borealis Holding raises equity"),
            "https://n.example/s": html("Borealis Holding raises equity again"),
            "https://n.example/x": html("Stranger Corp is insolvent")}

    def item(url, link, subject, **kw):
        return found(url=url, headline=f"{subject} {link}", link=link, subject_entity=subject,
                     matter_id=url, **kw)
    got = await bot.accept(pages(page), {"firm": "f9", "items": [
        item("https://n.example/p", "parent", "Borealis Holding ASA", bucket="POSITIVE"),
        item("https://n.example/s", "self", "Arun Green", bucket="BAD"),
        item("https://n.example/x", "parent", "Stranger Corp", bucket="UGLY")]},
        {"id": "f9", "name": "Arun Green", "card": CARD}, source="Claude")
    parent, own, stranger = (a["verdict"] for a in got["items"])
    assert parent["bucket"] == "POSITIVE" and "names Borealis Holding" in parent["evidence_note"]
    assert own["bucket"] == "VERIFY" and stranger["bucket"] == "VERIFY"


@pytest.mark.asyncio
async def test_a_document_is_read_for_the_firms_name(monkeypatch):
    pdf = {"content-type": "application/pdf"}
    client = pages({"https://blog.example/a.pdf": httpx.Response(200, content=b"%PDF-a", headers=pdf),
                    "https://blog.example/b.pdf": httpx.Response(200, content=b"%PDF-b", headers=pdf)})
    monkeypatch.setattr(bot, "_pdf_words", lambda data: {
        b"%PDF-a": "Order in the matter of Acme Solar Private Limited",
        b"%PDF-b": "Order in another matter"}[data])
    assert await bot.check_link(client, "https://blog.example/a.pdf", FIRM) == (True, "")
    ok, why = await bot.check_link(client, "https://blog.example/b.pdf", FIRM)
    assert not ok and "does not name the firm" in why


def test_a_broken_document_is_not_read_and_never_an_error():
    assert bot._pdf_words(b"%PDF-1.7 ...") == ""


# --------------------------------------------------------------------------- #
# The worklist
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_the_worklist_gives_public_facts_a_window_and_never_the_same_firm_twice(
        tmp_path):
    firms = [{**FIRM, "id": f"f{i}", "name": f"Acme{i} Solar", "aliases": []} for i in range(3)]
    m, _ = monitor(tmp_path, FakeSearch(), None, firms)
    m.store.firm("EVAM", "f2")["flagged_at"] = datetime.now().timestamp()
    first = await m.bot_worklist("EVAM", 2, first_sweep_days=30, least_days=2, lease_s=3600)
    assert [f["firm"] for f in first] == ["f2", "f0"], "the flagged firm first"
    entry = first[0]
    assert entry["first_sweep"] and entry["profile"]["name"] == "Acme2 Solar"
    month = (datetime.now(mon.desk_tz()) - timedelta(days=30)).strftime("%Y-%m-%d")
    assert entry["window"]["from"] == month
    for secret in ("Vikram Lead", "GRP-ACME", "sanction pending", "exposure"):
        assert secret not in str(entry), secret
    second = await m.bot_worklist("EVAM", 5, first_sweep_days=30, least_days=2, lease_s=3600)
    assert [f["firm"] for f in second] == ["f1"], "a firm handed out is not handed again"
    assert await m.bot_worklist("EVAM", 5, first_sweep_days=30, least_days=2,
                                lease_s=3600) == []


# --------------------------------------------------------------------------- #
# The report
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_the_report_is_filed_as_the_analysts_and_an_unconfirmed_link_is_held(tmp_path):
    m, filed = monitor(tmp_path, FakeSearch(), None)      # no API key: the Bot still works
    await m.bot_worklist("EVAM", 5, first_sweep_days=30, least_days=2, lease_s=3600)
    client = pages({"https://www.crisil.example/rationale/acme": html(
        "CRISIL: Acme Solar Private Limited — delays in debt servicing"),
        "https://other.example/s": html("an unrelated page")})
    report = {"firm": "f1",
              "identity_card": {"legal_name": "Acme Solar Private Limited",
                                "cin": "U00000GJ2015PTC000001", "confidence": "high",
                                "promoters_and_directors": ["Asha Rao"]},
              "items": [found(),
                        found(headline="Acme Solar plant sealed", url="https://other.example/s",
                              matter_id="closure"),
                        found(headline="Acme Solar Corp chip suit", bucket="REJECT",
                              reject_code="NAMESAKE", url="https://chips.example/x")],
              "namesakes_seen": ["Acme Solar Corp (US chips)"], "searched": FULL_SEARCHED}
    out = await m.bot_findings("EVAM", "f1", report, client)
    assert out["filed"] == 2 and out["held"] == 1
    by_title = {r["title"]: r for r in filed}
    read = by_title["CRISIL flags delays in debt servicing at Acme Solar"]["payload"]
    assert read["severity"] == "UGLY" and read["via"] == "Grok Bot search"
    assert read["analyst"]["model"] == "Grok Bot"
    held = by_title["Acme Solar plant sealed"]["payload"]["analyst"]
    assert held["bucket"] == "VERIFY" and "does not name the firm" in held["evidence_note"]
    st = m.store.firm("EVAM", "f1")
    assert st["card"]["promoters_and_directors"] == ["Asha Rao"] and st["deep_ok_at"]
    assert st["deep"]["via"] == "Grok Bot" and "bot_handed_at" not in st
    # Reported today: not due again until tomorrow, and from then a day or two back.
    assert await m.bot_worklist("EVAM", 5, first_sweep_days=30, least_days=2,
                                lease_s=0) == []
    assert await m.bot_findings("EVAM", "nobody", report, client) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("claimed", "severity", "category"), [
    ("POSITIVE", "GOOD", "unconfirmed"), ("SCREENED", "GOOD", "unconfirmed"),
    ("UGLY", "BAD", "verify"), ("BAD", "BAD", "verify"), ("WATCH", "BAD", "verify")])
async def test_good_news_with_an_unconfirmed_link_is_never_filed_as_bad(
        tmp_path, claimed, severity, category):
    m, filed = monitor(tmp_path, FakeSearch(), None)
    client = pages({"https://other.example/s": html("an unrelated page")})
    out = await m.bot_findings("EVAM", "f1", {
        "firm": "f1", "searched": FULL_SEARCHED,
        "items": [found(headline="Acme Solar wins Rs 76 crore order", bucket=claimed,
                        url="https://other.example/s")]}, client, source="Claude")
    p = filed[0]["payload"]
    assert out["held"] == 1 and p["analyst"]["bucket"] == "VERIFY"
    assert p["analyst"]["claimed"] == claimed
    assert (p["severity"], p["category"]) == (severity, category)
    assert p["analyst"]["evidence_note"].startswith("Claude's link could not be confirmed")


@pytest.mark.asyncio
async def test_a_firm_with_settled_identity_is_searched_at_the_daily_depth(tmp_path):
    m, _ = monitor(tmp_path, FakeSearch(), None)
    first = await m.bot_worklist("EVAM", 5, first_sweep_days=30, least_days=2, lease_s=0)
    assert first[0]["depth"] == "full" and first[0]["first_sweep"]
    st = m.store.firm("EVAM", "f1")
    st["card"] = {"legal_name": "Acme Solar Private Limited", "cin": "U00000GJ2015PTC000001",
                  "confidence": "high"}
    st["deep_ok_at"] = (datetime.now() - timedelta(days=1)).timestamp()
    daily = await m.bot_worklist("EVAM", 5, first_sweep_days=30, least_days=2, lease_s=0)
    assert daily[0]["depth"] == "daily" and not daily[0]["first_sweep"]
    assert daily[0]["profile"]["resolved_earlier"]["cin"] == "U00000GJ2015PTC000001"
    assert "do NOT repeat what\n  PULSE does itself" in newsmcp.instructions()


@pytest.mark.asyncio
async def test_the_nightly_allowance_stops_the_worklist_and_says_so(tmp_path):
    firms = [{**FIRM, "id": f"f{i}", "name": f"Acme{i} Solar", "aliases": []} for i in range(3)]
    m, _ = monitor(tmp_path, FakeSearch(), None, firms)
    ask: dict[str, Any] = {"first_sweep_days": 30, "least_days": 2, "lease_s": 3600,
                           "per_night": 2}
    assert len(await m.bot_worklist("EVAM", 5, **ask)) == 2, "never more than the allowance"
    assert await m.bot_worklist("EVAM", 5, **ask) == [], "the third firm waits for tomorrow"
    night = m.bot_night("EVAM")
    assert night["handed"] == 2 and night["capped"] == 2
    assert len(await m.bot_worklist("EVAM", 5, **{**ask, "per_night": 0})) == 1, \
        "no cap: the rest of the book"


@pytest.mark.asyncio
async def test_the_digest_marks_the_bots_finds_and_says_what_it_added(tmp_path):
    m, filed = monitor(tmp_path, FakeSearch(), None)
    day = datetime.now(mon.desk_tz()).strftime("%Y-%m-%d")
    # The Bot is set up but has not run: the email says the digest is PULSE's own only.
    _, quiet = mon.findings_digest([], [FIRM], m.store.tenant("EVAM"), day, day, bot_on=True)
    assert quiet["bot"]["ran"] is False
    assert "No search agent ran" in mailer._coverage_note(quiet, 0)
    _, off = mon.findings_digest([], [FIRM], m.store.tenant("EVAM"), day, day)
    assert off["bot"] is None and "search agent" not in mailer._coverage_note(off, 0).lower()

    await m.bot_worklist("EVAM", 5, first_sweep_days=30, least_days=2, lease_s=3600)
    client = pages({"https://www.crisil.example/rationale/acme": html(
        "CRISIL: Acme Solar Private Limited — delays in debt servicing")})
    out = await m.bot_findings("EVAM", "f1", {"firm": "f1", "items": [found()]}, client)
    assert out["filed"] == 1
    again = await m.bot_findings("EVAM", "f1", {"firm": "f1", "items": [found()]}, client)
    assert again["already_on_file"] == 1
    rows = [{**r, "intel_type": "News"} for r in filed]
    pairs, coverage = mon.findings_digest(rows, [FIRM], m.store.tenant("EVAM"), day, day,
                                          bot_on=True)
    bot_cov = coverage["bot"]
    # One firm reported twice is one firm swept (PULSE asks for a short report again).
    assert bot_cov["ran"] and bot_cov["reported"] == 1 and bot_cov["filed"] == 1
    assert bot_cov["already_on_file"] == 1 and coverage["bot_stories"] == 1
    page = mailer.digest_page(pairs, day, day, coverage=coverage)
    assert ">GROK BOT</span>" in page and ">SEARCH AGENTS</span>" in page, \
        "the find's own tag on its headline, the agents' line under the masthead"
    assert "searched 1 firm" in page and "(Grok Bot 1)" in page
    assert "1 found by the search agents" in page
    assert "1 more they found was already on file" in page
    assert "not swept" not in page, "the whole book (one firm) was swept"
    two = [FIRM, {**FIRM, "id": "f2", "name": "Norda Power"}]
    m.store.tenant("EVAM")["bot_night"]["reported"] = 1
    _, short = mon.findings_digest(rows, two, m.store.tenant("EVAM"), day, day, bot_on=True)
    note = mailer._coverage_note(short, 1)
    assert "swept 1 of 2 firms" in note and "1 was not swept" in note


@pytest.mark.asyncio
async def test_a_story_already_on_file_is_answered_as_known_not_as_held(tmp_path):
    m, filed = monitor(tmp_path, FakeSearch(), None)
    url = "https://news.example/parent"
    # The page names only the group, not the firm: the Bot's link cannot be confirmed.
    client = pages({url: html("Acme Group AG insolvency opened in Hamburg")})
    item = found(headline="Acme Group AG insolvency opened", url=url, bucket="GROUP",
                 event_type="insolvency", matter_id="parent insolvency")
    first = await m.bot_findings("EVAM", "f1", {"firm": "f1", "items": [item]}, client)
    assert first["filed"] == 1 and first["held"] == 1 and first["already_on_file"] == 0
    again = await m.bot_findings("EVAM", "f1", {"firm": "f1", "items": [item]}, client)
    assert again == {**again, "filed": 0, "held": 0, "already_on_file": 1}, \
        "a repeat is known, not a second story waiting for a person"
    assert len(filed) == 1
    assert m.store.firm("EVAM", "f1")["deep"]["already_on_file"] == 1


@pytest.mark.asyncio
async def test_a_later_report_of_a_known_matter_is_an_update_not_a_second_row(tmp_path):
    m, filed = monitor(tmp_path, FakeSearch(), None)
    url = "https://news.example/sale"
    client = pages({url: html("Acme Solar Private Limited stake sale"),
                    url + "-2": html("Acme Solar Private Limited stake sale extended")})
    item = found(headline="Acme Solar to sell 26% stake", url=url, bucket="WATCH",
                 event_type="m_and_a", matter_id="stake sale to Norda", stage="proposed")
    await m.bot_findings("EVAM", "f1", {"firm": "f1", "items": [item]}, client)
    later = found(headline="Acme Solar stake sale extended to 49%", url=url + "-2",
                  bucket="WATCH", event_type="m_and_a", matter_id="stake sale to Norda",
                  stage="extended to 49%, signed")
    await m.bot_findings("EVAM", "f1", {"firm": "f1", "items": [later]}, client)
    assert [r["payload"]["analyst"]["tag"] for r in filed] == ["NEW", "UPDATE"]
    assert "extended to 49%" in filed[1]["payload"]["analyst"]["what_new"]
    assert len(m.store.tenant("EVAM")["events"]["f1"]) == 1, "one matter, built on"


# --------------------------------------------------------------------------- #
# The door
# --------------------------------------------------------------------------- #
def test_the_door_is_shut_without_a_key_and_checks_the_key_it_has(monkeypatch, tmp_path):
    monkeypatch.setenv("PULSE_MONITOR_FILE", str(tmp_path / "monitor.json"))
    monkeypatch.setenv("PULSE_MONITOR_ENABLED", "false")
    monkeypatch.setenv("PULSE_SCHEDULE_FILE", str(tmp_path / "schedules.json"))
    get_settings.cache_clear()
    try:
        with TestClient(create_app()) as client:
            assert client.get("/v1/news/bot/worklist",
                              headers={"X-Bot-Key": KEY}).status_code == 404, "off: not there"
        monkeypatch.setenv("PULSE_BOT_KEY", KEY)
        monkeypatch.setenv("PULSE_BOT_BASE_URL", "https://prism.example/pulse/v1/news/bot")
        get_settings.cache_clear()
        with TestClient(create_app()) as client:
            for key in (None, "wrong", KEY[:-1]):
                headers = {"X-Bot-Key": key} if key else {}
                assert client.get("/v1/news/bot/worklist", headers=headers).status_code == 401
            for key in ("Bearer wrong", "Bearer"):
                assert client.get("/v1/news/bot/worklist",
                                  headers={"X-Bot-Key": key}).status_code == 401
            # A proxy that injects the key with a Bearer prefix still gets in.
            assert client.get("/v1/news/bot/skill",
                              headers={"X-Bot-Key": f"Bearer {KEY}"}).status_code == 200
            skill = client.get("/v1/news/bot/skill", headers={"X-Bot-Key": KEY})
            assert skill.status_code == 200
            assert "https://prism.example/pulse/v1/news/bot/worklist" in skill.text
            assert "IDENTITY" in skill.text, "the analyst's own rules, served from the code"
            assert client.get("/v1/news/bot/sweep").status_code == 401
            ask = {"X-Bot-Key": KEY, "X-Bot-Agent": "claude"}
            assert client.get("/v1/news/bot/sweep", headers=ask).json()["open"] is False, \
                "no sweep: a scheduled batch stops at once"
            mon = client.app.state.monitor  # type: ignore[attr-defined]
            from app.news.monitor import open_sweep
            open_sweep(mon.store, "EVAM", "claude", 30, by="ops", total=4, deep=True)
            got = client.get("/v1/news/bot/sweep", headers=ask).json()
            assert got["open"] and got["deep"] and got["left"] == 4
            assert client.get("/v1/news/bot/sweep", headers={
                "X-Bot-Key": KEY, "X-Bot-Agent": "grok"}).json()["open"] is False, \
                "Claude's sweep, not Grok's"
    finally:
        get_settings.cache_clear()


def test_a_short_key_leaves_the_door_shut(monkeypatch, tmp_path):
    monkeypatch.setenv("PULSE_MONITOR_FILE", str(tmp_path / "monitor.json"))
    monkeypatch.setenv("PULSE_MONITOR_ENABLED", "false")
    monkeypatch.setenv("PULSE_SCHEDULE_FILE", str(tmp_path / "schedules.json"))
    monkeypatch.setenv("PULSE_BOT_KEY", "short")
    get_settings.cache_clear()
    try:
        with TestClient(create_app()) as client:
            assert client.get("/v1/news/bot/skill",
                              headers={"X-Bot-Key": "short"}).status_code == 404
    finally:
        get_settings.cache_clear()



def test_both_routes_give_the_same_depths_and_ask_for_the_real_queries():
    for text in (bot.instructions("https://edge/pulse/v1/news/bot"), newsmcp.instructions()):
        assert bot.DEPTHS in text
        assert "EXACT queries you ran" in text and "word for word" in text
    assert "X-Bot-Agent" in bot.instructions("https://edge/pulse/v1/news/bot")


# --------------------------------------------------------------------------- #
# Hindi AND the state's own language                                           #
# --------------------------------------------------------------------------- #
HINDI = "एक्मे सोलर धोखाधड़ी"


@pytest.mark.parametrize("firm, card, language", [
    ({}, {"registered_office": "12 Ring Road, Surat, Gujarat 395002"}, "Gujarati"),
    # An address ends with its state: a Bangalore Road in Chennai is in Tamil Nadu.
    ({}, {"registered_office": "4 Bangalore Road, Chennai, Tamil Nadu"}, "Tamil"),
    ({}, {"legal_name": "Acme Solar Pvt Ltd", "cin": "U40300TG2022PTC174308"}, "Telugu"),
    # The CIN's state first; branches and older addresses are noted after the office.
    ({}, {"registered_office": "Somajiguda, Hyderabad. Corporate office: Mumbai",
          "cin": "U40108TG2022PTC160879"}, "Telugu"),
    ({}, {"registered_office": "Ettumanoor, Kerala (branch in Bangalore); Pune"}, "Malayalam"),
    ({"state": "Gujarat"}, {"registered_office": "Pune, Maharashtra"}, "Marathi"),
    ({"state": "KA"}, None, "Kannada"),
    ({"state": "", "city": "Kolkata"}, None, "Bengali"),
    ({"state": "RJ"}, None, "Hindi"),
    ({"cin": "77777", "state": "", "city": ""}, None, ""),
    # Another company's card settles nothing: the desk's own record stands.
    ({"state": "Karnataka"}, {"legal_name": "Not confirmed. Closest match: ACME LLP",
                              "registered_office": "Jaipur, Rajasthan"}, "Kannada"),
])
def test_the_state_language_comes_from_where_the_firm_is(firm, card, language):
    assert bot.state_language(firm, card) == language
    assert bot.state_language({**firm, "card": card}) == language


@pytest.mark.parametrize("language, local", [
    ("Kannada", "ಆಕ್ಮೆ ಸೋಲಾರ್ ವಂಚನೆ"), ("Gujarati", "એક્મે સોલાર છેતરપિંડી"),
    ("Tamil", "அக்மி சோலார் மோசடி"), ("Marathi", "एक्मे सोलर कंपनी फसवणूक बातम्या"),
    ("Marathi", "एक्मे बॅटरी एन्व्हायरो पुणे")])
def test_a_check_needs_hindi_and_the_states_own_language(language, local):
    english = [s for s in FULL_SEARCHED if s.isascii()] + ["Acme Solar layoffs"]
    (only,) = bot.grade([*english, HINDI], [], language=language)["missing"]
    assert language in only, "Hindi alone no longer passes for the state's language"
    (only,) = bot.grade([*english, local], [], language=language)["missing"]
    assert "Hindi" in only, "nor the state's language for Hindi"
    assert bot.grade([*english, HINDI, local], [], language=language)["ok"]


def test_a_hindi_state_needs_hindi_and_an_unknown_state_any_indian_language():
    english = [s for s in FULL_SEARCHED if s.isascii()] + ["Acme Solar layoffs"]
    assert bot.grade([*english, HINDI], [], language="Hindi")["ok"]
    assert bot.grade([*english, "ब्लूव्हीलज़ धोखाधड़ी"], [], language="Hindi")["ok"], \
        "a brand spelt the Marathi way is still a Hindi search outside Maharashtra"
    assert not bot.grade([*english, "ಆಕ್ಮೆ ಸೋಲಾರ್"], [], language="Hindi")["ok"]
    assert bot.grade([*english, "ಆಕ್ಮೆ ಸೋಲಾರ್"], [])["ok"]
    assert bot.grade(english, [])["missing"] == ["a search in Hindi or the state's own language"]


@pytest.mark.asyncio
async def test_the_agent_is_told_the_language_and_sent_back_for_it(tmp_path):
    m, _ = monitor(tmp_path, FakeSearch(), None)
    (entry,) = await m.bot_worklist("EVAM", 1, first_sweep_days=30, least_days=2, lease_s=60)
    assert entry["languages"][:2] == ["English", "Hindi"]
    out = await m.bot_findings("EVAM", entry["firm"], {
        "items": [], "searched": FULL_SEARCHED,
        "identity_card": {"legal_name": "Acme Solar Private Limited",
                          "registered_office": "1 MG Road, Bengaluru, Karnataka"}}, pages({}))
    assert out["depth_ok"] is False
    assert out["missing"] == ["a search in Kannada, the state's own language, in its script"]


@pytest.mark.asyncio
async def test_a_daily_check_searches_every_promoter_by_name_or_is_sent_back(tmp_path):
    m, _ = monitor(tmp_path, FakeSearch(), None)
    st = m.store.firm("EVAM", "f1")
    st["card"] = {"legal_name": "Acme Solar Private Limited", "confidence": "high",
                  "promoters_and_directors": ["Asha Rao", "Vikram Mohan Shah (MD)"]}
    st["deep_ok_at"] = (datetime.now() - timedelta(days=1)).timestamp()
    (entry,) = await m.bot_worklist("EVAM", 1, first_sweep_days=30, least_days=2, lease_s=0)
    assert entry["depth"] == "daily"
    assert entry["profile"]["resolved_earlier"]["promoters_and_directors"] == [
        "Asha Rao", "Vikram Mohan Shah (MD)"], "the agent is given the names to search"
    ran = ["Acme Solar Surat fraud", HINDI, "એક્મે સોલાર સુરત",
           "site:linkedin.com/posts Acme Solar"]
    short = await m.bot_findings("EVAM", "f1", {"items": [], "searched": [
        *ran, '"Asha Rao" Acme Solar fraud OR arrested']}, pages({}))
    assert short["depth"] == "daily" and short["depth_ok"] is False
    assert short["missing"] == ["a search under each promoter and director by name, with "
                                "adverse words (several names in one query is fine): "
                                "Vikram Mohan Shah"]
    assert "Short of the daily check" in short["message"]
    assert m.bot_night("EVAM")["shallow"] == 1, "a short daily check is counted, not hidden"
    # One query naming them all is enough, and a middle name left out is the same person.
    whole = await m.bot_findings("EVAM", "f1", {"items": [], "searched": [
        *ran, '"Asha Rao" OR "Vikram Shah" fraud OR arrested OR FIR']}, pages({}))
    assert whole["depth_ok"] is True and "missing" not in whole
    # Without the Indian-language search a daily check is short too.
    english = await m.bot_findings("EVAM", "f1", {"items": [], "searched": [
        "Acme Solar fraud", '"Asha Rao" OR "Vikram Shah" fraud']}, pages({}))
    assert english["depth_ok"] is False and "Hindi" in english["missing"][0]
    assert "EVERY promoter and director the entry names" in newsmcp.instructions()


def test_a_daily_grade_asks_for_no_number_of_searches_and_no_page():
    ok = bot.grade_daily([HINDI], [], language="")
    assert ok == {"ok": True, "searches": 1, "pages": 0, "missing": []}
    # A page opened is not a search under the name, and a one-word name is still asked.
    got = bot.grade_daily([HINDI, "https://news.example/asha-rao"], ["Asha Rao", "Sonia"])
    assert got["ok"] is False and got["missing"][0].endswith(": Asha Rao; Sonia")


@pytest.mark.asyncio
async def test_stories_from_another_report_are_filed_without_counting_as_a_search(tmp_path):
    m, filed = monitor(tmp_path, FakeSearch(), None)
    st = m.store.firm("EVAM", "f1")
    st.update(deep={"searched": ["the firm's own search"]}, deep_ok_at=1.0, bot_deep=True,
              leads=[{"title": "a lead"}])
    before = {k: st[k] for k in ("deep", "deep_ok_at", "bot_deep", "leads")}
    client = pages({"https://www.crisil.example/rationale/acme": html(
        "CRISIL: Acme Solar Private Limited — delays in debt servicing")})
    report = {"items": [found()], "only_file": True}
    out = await m.bot_findings("EVAM", "f1", report, client, agent="grok", only_file=True)
    assert out["filed"] == 1 and out["held"] == 0
    assert filed[0]["payload"]["via"] == "Grok Bot search"
    assert {k: m.store.firm("EVAM", "f1")[k] for k in before} == before
    assert m.bot_night("EVAM")["reported"] == 0
    again = await m.bot_findings("EVAM", "f1", report, client, agent="grok", only_file=True)
    assert again["filed"] == 0 and again["already_on_file"] == 1


@pytest.mark.asyncio
async def test_stories_beyond_one_report_are_counted_never_dropped_in_silence(tmp_path):
    m, _ = monitor(tmp_path, FakeSearch(), None)
    items = [found(headline=f"Event {n}", matter_id=f"m{n}", url=f"https://n.example/{n}")
             for n in range(bot.MAX_ITEMS + 3)]
    out = await m.bot_findings("EVAM", "f1", {"items": items, "searched": []}, pages({}))
    assert out["found"] == bot.MAX_ITEMS and out["items_not_taken"] == 3
    out = await m.bot_findings("EVAM", "f1", {"items": items[-3:]}, pages({}), only_file=True)
    assert out["filed"] == 3 and "items_not_taken" not in out


@pytest.mark.asyncio
async def test_the_agent_is_told_what_pulse_read_itself_and_only_what_really_ran(tmp_path):
    m, _ = monitor(tmp_path, FakeSearch(), None)
    now = time.time()
    m.store.tenant("EVAM")["official"] = {
        "SEBI": {"ok": True, "at": now - 600}, "NCLT": {"ok": False, "at": now - 600},
        "CARE": {"ok": True, "at": now - 3 * 86400}}
    m.store.firm("EVAM", "f1")["last_ok"] = now - 3600
    ask = {"first_sweep_days": 30, "least_days": 2, "lease_s": 0}
    entry = next(e for e in await m.bot_worklist("EVAM", 9, **ask) if e["firm"] == "f1")
    assert entry["pulse_covers"] == {"name_search": True, "official": ["SEBI"]}
    m.store.firm("EVAM", "f1")["last_ok"] = now - 2 * 86400
    entry = next(e for e in await m.bot_worklist("EVAM", 9, **ask) if e["firm"] == "f1")
    assert entry["pulse_covers"]["name_search"] is False, "a late search is not claimed"


@pytest.mark.asyncio
async def test_every_lead_a_firm_has_is_handed_over(tmp_path):
    m, _ = monitor(tmp_path, FakeSearch(), None)
    m.store.firm("EVAM", "f1")["leads"] = [{"title": f"Lead {n}", "url": f"https://n.example/{n}"}
                                           for n in range(9)]
    (entry,) = [e for e in await m.bot_worklist("EVAM", 9, first_sweep_days=30, least_days=2,
                                                lease_s=0) if e["firm"] == "f1"]
    assert len(entry["leads"]) == 9


@pytest.mark.asyncio
async def test_a_long_search_list_keeps_the_pages_at_its_end_and_a_short_named_card(tmp_path):
    m, _ = monitor(tmp_path, FakeSearch(), None)
    m.store.firm("EVAM", "f1")["bot_deep"] = True
    queries = [f"query {n}" for n in range(70)]
    opened = [f"https://p.example/{n}" for n in range(8)]
    await m.bot_findings("EVAM", "f1", {
        "items": [], "searched": [*queries, *opened],
        "card": {"legal_name": "Acme Solar Private Limited", "confidence": "high"}}, pages({}))
    st = m.store.firm("EVAM", "f1")
    assert st["deep"]["searched"][-8:] == opened
    assert not any("pages opened" in x for x in st["deep"]["missing"])
    assert st["card"]["legal_name"] == "Acme Solar Private Limited"
