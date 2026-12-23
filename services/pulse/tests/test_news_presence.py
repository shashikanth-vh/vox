"""One firm's digital presence, researched only when a report asks for it. Nothing reaches
the internet: pages and the task's trigger are a fake transport, firm names are made up.
Run with PULSE_TESTS_NO_REGISTER=1."""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.news import bot, presence
from tests.test_news_bot import html, pages

KEY = "k" * 40
GIVEN = {"entity_id": "e1", "name": "Acme Solar", "legal_name": "Acme Solar Private Limited",
         "cin": "U00000GJ2015PTC000001", "city": "Surat", "state": "Gujarat",
         "people": [{"name": "Asha Rao", "role": "Director"}],
         "pan": "AAAPA0000A", "amount": "50 crore"}
PAGE = "https://acme.example/plants"
FACT = {"area": "business", "statement": "The website states a 50 MW plant at Surat.",
        "url": PAGE, "quote": "our 50 MW module plant at Surat", "publisher": "Acme Solar",
        "published": "2026-03", "tone": "positive"}
ALL = ([f"Acme Solar query {n}" for n in range(24)] + ["एक्मे सोलर", "એક્મે સોલાર"]
            + [f"https://acme.example/p{n}" for n in range(12)])
SEARCHED = {a: ALL[i::9] + [f"{a} query"] for i, a in enumerate(presence.AREAS)}


@pytest.fixture(autouse=True)
def public_hosts(monkeypatch):
    monkeypatch.setattr(bot, "_public_host", lambda host: host != "internal")


class Trigger:
    """The Claude task's trigger: what each run was told."""

    def __init__(self, fail: str = "") -> None:
        self.told: list[str] = []
        self.fail = fail

    async def __call__(self, text: str) -> None:
        if self.fail:
            raise RuntimeError(self.fail)
        self.told.append(text)


async def ask(p: presence.Presence, start: Any, given: dict[str, Any] = GIVEN,
              **kw: Any) -> dict[str, Any]:
    return await p.ask("EVAM", given, kw.pop("card", None),
                       **{"max_age_days": 14, "per_day": 20, "start": start, **kw})


def everywhere_else() -> list[dict[str, str]]:
    return [{"area": a, "what": "nothing found"} for a in presence.AREAS if a != "business"]


@pytest.mark.asyncio
async def test_one_request_starts_one_run_and_the_finished_dossier_is_reused(tmp_path):
    path = str(tmp_path / "presence.json")
    p, go = presence.Presence(path), Trigger()
    first = await ask(p, go)
    assert first["state"] == "queued" and first["started"] and first["id"] in go.told[0]
    assert (await ask(p, go))["id"] == first["id"] and len(go.told) == 1, "one run, shared"
    assert p.take("EVAM", first["id"])["request"] == first["id"]
    assert p.take("EVAM", "") is None, "handed to one run only"
    assert p.take("EVAM", first["id"])["request"] == first["id"], "its own run may ask again"
    client = pages({PAGE: html("Visit our 50 MW  module plant at Surat. Acme Solar")})
    out = await p.report("EVAM", {"request": first["id"], "facts": [FACT], "final": True,
                                  "absent": everywhere_else(), "searched": SEARCHED}, client)
    assert out["done"] and out["missing"] == []
    assert p.take("EVAM", first["id"]) is None, "finished"
    again = await ask(presence.Presence(path), go)      # kept over a restart
    assert again["state"] == "done" and len(go.told) == 1
    assert again["facts"][0]["state"] == "confirmed" and again["facts"][0]["published"] == "2026-03"
    assert (await ask(p, go, max_age_days=0))["id"] != first["id"], "too old: done again"


@pytest.mark.asyncio
async def test_only_the_public_identity_goes_out(tmp_path):
    p = presence.Presence(str(tmp_path / "p.json"))
    row = await ask(p, Trigger(), card={"legal_name": "Acme Solar Private Limited",
                                        "website": "acme.example", "at": 1})
    got = p.take("EVAM", row["id"])
    sent = json.dumps(got)
    assert "AAAPA0000A" not in sent and "50 crore" not in sent
    assert got["profile"]["directors_and_promoters"] == [{"name": "Asha Rao", "role": "Director"}]
    assert got["profile"]["website"] == "acme.example"
    assert got["languages"] == ["English", "Hindi", "Gujarati"]


@pytest.mark.asyncio
async def test_pulse_says_of_each_fact_what_it_could_confirm(tmp_path):
    p = presence.Presence(str(tmp_path / "p.json"))
    row = await ask(p, Trigger())
    p.take("EVAM", row["id"])
    client = pages({
        PAGE: html("our 50 MW module plant at Surat, Acme Solar"),
        "https://js.example/a": html("Acme Solar <script>render()</script>"),
        "https://dir.example/r": html("Asha Rao was appointed a director in 2019 of the firm")})
    facts = [FACT, {**FACT, "url": "https://js.example/a"},
             {**FACT, "area": "people", "url": "https://dir.example/r",
              "statement": "Asha Rao became a director in 2019.",
              "quote": "Asha Rao was appointed a director in 2019"},
             {**FACT, "url": "https://gone.example/x"},
             {**FACT, "url": "https://www.linkedin.com/company/acme"},
             {**FACT, "area": "market", "url": "https://dir.example/r", "statement": "Demand rose.",
              "quote": "appointed a director in 2019"},
             {**FACT, "quote": ""}, {**FACT, "area": "gossip"}, "not a fact"]
    out = await p.report("EVAM", {"request": row["id"], "facts": facts}, client)
    assert [f["state"] for f in out["facts"]] == [
        "confirmed", "seen", "seen", "held", "held", "confirmed"]
    assert "does not name the firm" in out["facts"][2]["why"]
    assert "HTTP 404" in out["facts"][3]["why"] and "sign-in" in out["facts"][4]["why"]
    assert len(out["refused"]) == 3 and not out["done"]
    again = await p.report("EVAM", {"request": row["id"], "facts": [FACT]}, client)
    assert again["kept"] == 0 and again["total"] == 6, "the same fact is kept once"


@pytest.mark.asyncio
async def test_confirmed_means_the_quote_carries_the_statement(tmp_path):
    p = presence.Presence(str(tmp_path / "p.json"))
    row = await ask(p, Trigger())
    p.take("EVAM", row["id"])
    page = "Acme Solar: our 50 MW module plant at Surat. Orders of Rs 1,20,000 from five buyers."
    client = pages({PAGE: html(page)})
    facts = [{**FACT, "statement": "The website states a 75 MW plant at Surat."},
             {**FACT, "statement": "Orders of Rs 120000 came from 5 buyers.",
              "quote": "Orders of Rs 1,20,000 from five buyers"},
             {**FACT, "area": "credit", "statement": "No rating by any agency was found."},
             {**FACT, "area": "legal", "statement": "The firm is not listed as a defaulter.",
              "quote": "our 50 MW module plant at Surat"}]
    out = await p.report("EVAM", {"request": row["id"], "facts": facts}, client)
    assert [f["state"] for f in out["facts"]] == ["seen", "confirmed"]
    assert "figure 75" in out["facts"][0]["why"]
    assert [r["fact"] for r in out["refused"]] == [2, 3]
    assert all("absent" in r["why"] for r in out["refused"])


@pytest.mark.asyncio
async def test_a_closed_page_keeps_its_headline(tmp_path):
    p = presence.Presence(str(tmp_path / "p.json"))
    row = await ask(p, Trigger())
    p.take("EVAM", row["id"])
    opened = html("<title>Acme Solar &amp; Sons | Plants</title> our 50 MW module plant at Surat")
    shut = {**FACT, "url": "https://shut.example/a"}
    final = {"request": row["id"], "final": True, "absent": everywhere_else(),
             "searched": SEARCHED}
    out = await p.report("EVAM", {**final, "facts": [FACT, shut]}, pages({PAGE: opened}))
    assert len(out["missing"]) == 1 and "1 fact(s) on pages PULSE could not" in out["missing"][0]
    again = {**shut, "headline": "Acme Solar opens plant"}
    out = await p.report("EVAM", {**final, "facts": [again]}, pages({}))
    assert out["done"] and out["missing"] == []
    facts = p.view(row["id"], "EVAM")["facts"]
    assert [f["headline"] for f in facts] == ["Acme Solar & Sons | Plants",
                                              "Acme Solar opens plant"]
    assert facts[1]["state"] == "held"
    assert "An adverse headline is never left out" in presence.instructions("https://x.example")


def test_a_word_is_not_a_figure_and_the_same_claim_twice_is_one_fact():
    firm, page = {"name": "Acme Solar"}, "Acme Solar office: 2 Ring Road, Surat"
    one = {**FACT, "statement": "The page gives one address, 2 Ring Road.", "quote": page}
    assert presence.judge(page, one, firm) == ("confirmed", "")
    said = {**FACT, "statement": "Founder Asha Rao is quoted saying sales rose 200 percent from "
                                 "FY 21-22."}
    again = {**said, "url": "https://www.acme.example/plants/", "quote": "up by 200%, FY 21-22",
             "statement": "Asha Rao is quoted in Example Times saying sales increased 200 percent "
                          "from FY 21-22."}
    assert presence._same_fact(said, again)
    other = {**again, "statement": "Exports reached 200 buyers in FY 21-22."}
    assert not presence._same_fact(said, other), "the same figures, another claim"
    joined = {**FACT, "statement": "The Check lists Asha Rao as appointed a director of Acme Solar "
                                   "Private Limited on 20 Aug 2023."}
    made = {**FACT, "statement": "Company-data site The Check lists a separate company, Acme Solar "
                                 "Private Limited, incorporated on 20 August 2023."}
    assert not presence._same_fact(joined, made), "two facts that share a date"
    assert "do not belong in a statement" in presence.instructions("https://x.example")


def test_a_denial_the_page_prints_is_a_fact():
    for said, quote in (("No penalty was levied.", "SEBI levied no penalty on the firm"),
                        ("She is no longer a director.", "ceased to be a director in May"),
                        ("Plot No. 5 is the registered office.", "registered office: Plot 5"),
                        ("No case was found.", "कंपनी पर कोई मामला नहीं")):
        assert not presence._only_absent(said, quote), said


@pytest.mark.asyncio
async def test_one_fact_reported_under_two_areas_is_kept_once(tmp_path):
    p = presence.Presence(str(tmp_path / "p.json"))
    row = await ask(p, Trigger())
    p.take("EVAM", row["id"])
    facts = [FACT, {**FACT, "area": "identity", "statement": "The website states a 50 MW "
                                                             "module plant at Surat."},
             {**FACT, "url": "https://second.example/a"},
             {**FACT, "statement": "The website states a 60 MW plant at Surat."}]
    out = await p.report("EVAM", {"request": row["id"], "facts": facts}, pages({}))
    assert out["kept"] == 3, "a second source and another figure are not duplicates"
    assert out["refused"] == [{"fact": 1, "why": "already reported under business"}]


@pytest.mark.asyncio
async def test_each_area_needs_its_own_searches(tmp_path):
    p = presence.Presence(str(tmp_path / "p.json"))
    row = await ask(p, Trigger())
    p.take("EVAM", row["id"])
    lopsided = {**SEARCHED, "legal": [], "business": [*SEARCHED["business"], *SEARCHED["legal"]]}
    final = {"request": row["id"], "facts": [{**FACT, "headline": "Our plants"}],
             "final": True, "absent": everywhere_else()}
    out = await p.report("EVAM", {**final, "searched": lopsided}, pages({}))
    assert not out["done"] and len(out["missing"]) == 1
    assert out["missing"][0].startswith("Courts, regulators") and '"legal"' in out["missing"][0]
    out = await p.report("EVAM", {**final, "searched": {"legal": ["a b", "c d", "e f"]}}, pages({}))
    assert out["done"] and out["missing"] == []


def test_the_method_forbids_ways_round_a_refusal():
    told = presence.instructions("https://pulse.example/v1/news/bot")
    assert "browser's User-Agent" in told and "At least 3 searches for EACH area" in told


@pytest.mark.asyncio
async def test_a_thin_dossier_is_sent_back_then_taken_and_named_incomplete(tmp_path):
    p, go = presence.Presence(str(tmp_path / "p.json")), Trigger()
    row = await ask(p, go)
    p.take("EVAM", row["id"])
    thin = {"request": row["id"], "final": True, "searched": ["Acme Solar"]}
    for _ in range(presence.MAX_SHORT):
        out = await p.report("EVAM", thin, pages({}))
        assert not out["done"] and any("25 searches" in m for m in out["missing"])
        assert any("Gujarati" in m for m in out["missing"])
        assert any(m.startswith("Ratings, funding") for m in out["missing"])
    assert (await p.report("EVAM", thin, pages({})))["done"]
    view = p.view(row["id"], "EVAM")
    assert view["state"] == "done" and view["short"]
    assert (await ask(p, go))["id"] == row["id"], "it serves a redraft the same day"
    p._rows[row["id"]]["finished"] -= 2 * 86400
    assert (await ask(p, go))["id"] != row["id"], "and is done again after that"


@pytest.mark.asyncio
async def test_a_run_that_stops_leaves_what_it_found_and_says_so(tmp_path):
    p = presence.Presence(str(tmp_path / "p.json"))
    row = await ask(p, Trigger())
    p.take("EVAM", row["id"])
    await p.report("EVAM", {"request": row["id"], "facts": [FACT]}, pages({}))
    p._rows[row["id"]]["touched"] = time.time() - presence.LEASE_S - 1
    view = p.view(row["id"], "EVAM")
    assert view["state"] == "done" and len(view["facts"]) == 1
    assert "stopped before it finished" in view["short"][0]
    assert await p.report("EVAM", {"request": row["id"]}, pages({})) is None
    assert p.view(row["id"], "OTHER") is None, "another tenant's request is not shown"


@pytest.mark.asyncio
async def test_a_run_that_will_not_start_says_why_and_is_tried_again(tmp_path):
    p = presence.Presence(str(tmp_path / "p.json"))
    row = await ask(p, Trigger("Claude did not start the run (HTTP 429)"))
    assert row["state"] == "queued" and not row["started"] and "429" in row["why"]
    go = Trigger()
    again = await ask(p, go)
    assert again["id"] == row["id"] and again["started"] and len(go.told) == 1
    other = await ask(p, go, {**GIVEN, "entity_id": "e2"}, per_day=1)
    assert not other["started"] and "today's limit of 1" in other["why"]


@pytest.fixture()
def door(monkeypatch, tmp_path):
    def build(**env: str) -> TestClient:
        base = {"PULSE_BOT_KEY": KEY, "PULSE_API_KEY": "", "PULSE_SCHEDULER_ENABLED": "false",
                "PULSE_MONITOR_FILE": str(tmp_path / "m.json"),
                "PULSE_PRESENCE_FILE": str(tmp_path / "p.json"),
                "PULSE_SCHEDULE_FILE": str(tmp_path / "s.json"),
                "PULSE_MONITOR_ENABLED": "false",
                "PULSE_BOT_BASE_URL": "https://prism.example/pulse/v1/news/bot",
                "PULSE_CLAUDE_RESEARCH_FIRE_URL":
                    "https://api.anthropic.com/v1/claude_code/routines/trig_0R/fire",
                "PULSE_CLAUDE_RESEARCH_FIRE_TOKEN": "tok"}
        for k, v in {**base, **env}.items():
            monkeypatch.setenv(k, v)
        get_settings.cache_clear()
        return TestClient(create_app())
    yield build
    get_settings.cache_clear()


def test_the_routes_start_the_research_task_and_take_its_report(door):
    fired: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.anthropic.com":
            fired.append(request)
            return httpx.Response(200, json={"claude_code_session_id": "s"})
        return html("our 50 MW module plant at Surat, Acme Solar")

    h = {"X-Bot-Key": KEY}
    with door() as c:
        async def http() -> httpx.AsyncClient:
            return httpx.AsyncClient(transport=httpx.MockTransport(serve))
        c.app.state.search.http = http
        row = c.post("/v1/research/requests", json=GIVEN, headers={"X-Tenant": "EVAM"}).json()
        assert row["started"], row
        assert fired[0].headers["authorization"] == "Bearer tok"
        assert row["id"] in json.loads(fired[0].content)["text"]
        skill = c.get("/v1/news/bot/research/skill", headers=h).text
        assert "https://prism.example/pulse/v1/news/bot/research/next" in skill
        assert all(f"- {a}:" in skill for a in presence.AREAS)
        assert c.get("/v1/news/bot/research/next").status_code == 401
        got = c.get("/v1/news/bot/research/next", params={"request": row["id"]}, headers=h).json()
        assert got["request"] == row["id"] and got["done"] is False
        out = c.post("/v1/news/bot/research/findings", headers=h,
                     json={"request": row["id"], "facts": [FACT]}).json()
        assert out["ok"] and out["facts"][0]["state"] == "confirmed"
        view = c.get(f"/v1/research/requests/{row['id']}", headers={"X-Tenant": "EVAM"}).json()
        assert view["state"] == "working" and len(view["facts"]) == 1


def test_a_signed_in_person_cannot_start_research_and_without_a_door_it_is_off(door):
    with door() as c:
        r = c.post("/v1/research/requests", json=GIVEN,
                   headers={"X-Tenant": "EVAM", "X-User-Email": "rm@example.com"})
        assert r.status_code == 403
    with door(PULSE_BOT_KEY="") as c:
        r = c.post("/v1/research/requests", json=GIVEN, headers={"X-Tenant": "EVAM"})
        assert r.status_code == 503 and "PULSE_BOT_KEY" in r.json()["message"]
