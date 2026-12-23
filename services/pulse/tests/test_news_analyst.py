"""The analyst: what leaves, what comes back, and what the monitor does with a reading.

The provider is a fake transport — no test calls a model. Firm names are made up.
Run standalone with PULSE_TESTS_NO_REGISTER=1.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.main import create_app
from app.news import analyst as ana
from app.news import mailer, official
from app.news import monitor as mon
from tests.test_news_monitor import IBBI_HTML, FakeSearch, _art

TODAY = datetime.now()
FIRM = {"id": "f1", "name": "Acme Solar", "legal_name": "Acme Solar Private Limited",
        "aliases": ["Acme Green"], "sector": "solar modules", "city": "Surat",
        "state": "Gujarat", "cin": "U00000GJ2015PTC000001", "website": "acmesolar.example",
        "people": [{"name": "Asha Rao", "role": "Director"},
                   {"name": "Vikram Lead", "role": "CFO", "source": "lead", "city": "Pune"}],
        # What the desk knows and the world does not.
        "group": "GRP-ACME", "exposure": "live", "remarks": "sanction pending 40 crore",
        "watch": True}


def verdict(**kw: Any) -> dict[str, Any]:
    """A complete verdict as the model returns one; the test names what differs."""
    base = {"identity": "confirmed", "identity_basis": "CIN and city match",
            "subject_entity": "Acme Solar Private Limited", "link": "self", "link_note": "",
            "role": "respondent", "event_type": "insolvency", "matter_id": "CP(IB)/12/2026",
            "stage": "filed, not admitted", "outcome": "pending", "bucket": "BAD",
            "reject_code": "", "what": "A section 9 petition was filed on 1 Dec 2026.",
            "meaning": "The firm is the respondent; not admitted.",
            "next": "Ask the firm for the petition copy.", "amount_as_published": "Rs 1.76 crore",
            "amount_inr_crore": 1.76, "amount_status": "stated", "india_perimeter": "n.a.",
            "event_date": TODAY.strftime("%Y-%m-%d"),
            "first_public_date": TODAY.strftime("%Y-%m-%d"),
            "evidence_url": "https://www.nclt.example/order/12", "read": "opened",
            "same_event": "", "novelty": "new", "what_new": "", "confidence": "high",
            "confidence_reason": "read the order"}
    return {**base, **kw}


class Provider:
    """The model's side of the wire: answers each call from a queue (or one answer for
    all), records what it was sent, and bills ``usd`` a call."""

    def __init__(self, answers: list[Any] | Any, *, usd: float = 0.05,
                 opened: tuple[str, ...] = ("https://nclt.example/x",)) -> None:
        self.answers, self.usd, self.opened = answers, usd, opened
        self.bodies: list[dict[str, Any]] = []
        self.headers: list[httpx.Headers] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        self.headers.append(request.headers)
        answer = self.answers.pop(0) if isinstance(self.answers, list) else self.answers
        if isinstance(answer, httpx.Response):
            return answer
        notes = [{"type": "url_citation", "url": u} for u in self.opened]
        return httpx.Response(200, json={
            "status": "completed",
            "usage": {"cost_in_usd_ticks": int(self.usd * ana.TICKS_PER_USD)},
            "output": [
                # The model speaks before it searches; that is not the answer.
                {"type": "message", "content": [{"type": "output_text", "text": '{"bucket":"VERIFY"}'}]},
                {"type": "web_search_call"},
                {"type": "message", "content": [{"type": "output_text",
                                                 "text": json.dumps(answer),
                                                 "annotations": notes}]}]})


def make(provider: Provider, **cfg: Any) -> ana.Analyst:
    return ana.Analyst(ana.AnalystConfig(api_key="xai-test", **cfg),
                       client=httpx.AsyncClient(transport=httpx.MockTransport(provider)))


def monitor(tmp_path, search, analyst: ana.Analyst | None, firms=None):
    filed: list[dict[str, Any]] = []

    async def firms_fn(tenant):
        return firms or [FIRM]

    async def file_fn(tenant, key, row):
        filed.append(row)

    m = mon.Monitor(mon.MonitorStore(str(tmp_path / "monitor.json")), search, firms_fn,
                    file_fn, mon.MonitorConfig(sebi=False, ibbi=False, nse=False,
                                                     ratings=False, nclt=False), ["EVAM"],
                    analyst=analyst)
    return m, filed


# --------------------------------------------------------------------------- #
# Only public facts leave
# --------------------------------------------------------------------------- #
def test_the_profile_is_public_identity_and_nothing_the_desk_alone_knows():
    p = ana.public_profile(FIRM)
    assert p["name"] == "Acme Solar" and p["city"] == "Surat" and p["country"] == "India"
    assert p["directors_and_promoters"] == [{"name": "Asha Rao", "role": "Director"}], \
        "a contact read off a lead is the desk's CRM, not a public director"
    assert not {"group", "exposure", "remarks", "watch", "id", "people"} & set(p)


@pytest.mark.asyncio
async def test_what_is_sent_names_no_lead_contact_no_relationship_and_no_remark():
    provider = Provider(verdict())
    a = make(provider)
    await a.read({}, FIRM, _art("Acme Solar faces insolvency plea"), [])
    sent = json.dumps(provider.bodies[0])
    for secret in ("Vikram Lead", "GRP-ACME", "sanction pending", "exposure", "live"):
        assert secret not in sent, secret
    assert "Asha Rao" in sent and "Acme Solar faces insolvency plea" in sent
    assert provider.bodies[0]["store"] is False, "not kept on the provider's side"
    assert provider.headers[0]["authorization"] == "Bearer xai-test"
    assert provider.bodies[0]["max_tool_calls"] == a.config.read_tool_calls


@pytest.mark.asyncio
async def test_the_name_a_story_was_found_under_leaves_only_when_it_is_public():
    provider = Provider(verdict())
    a = make(provider)
    await a.read({}, FIRM, _art("Asha Rao steps down", matched="Asha Rao"), [])
    await a.read({}, FIRM, _art("Pune CFO booked in cheating case", matched="Vikram Lead"), [])
    assert "found_under_the_name" in json.dumps(provider.bodies[0]), "a public director is named"
    assert "Vikram Lead" not in json.dumps(provider.bodies[1]), "a lead's contact never is"


@pytest.mark.asyncio
async def test_a_story_found_under_a_lead_contact_is_graded_by_the_rules_not_sent(tmp_path):
    story = _art("Vikram Lead of Pune booked in cheating case", matched="Vikram Lead",
                 about="CFO · Vikram Lead")
    provider = Provider(verdict())
    m, filed = monitor(tmp_path, FakeSearch(), make(provider))
    assert await m._file_all("EVAM", FIRM, [story]) == (1, 0)
    assert provider.bodies == [], "nothing about a lead's contact leaves"
    assert filed[0]["payload"]["analyst"] == {
        "read": "not_read", "why": "about a contact named on a lead, so it was not sent to the "
                                   "analyst"}


@pytest.mark.asyncio
async def test_a_parents_grave_event_is_the_groups_whatever_colour_the_model_gave_it():
    v = await make(Provider(verdict(bucket="UGLY", link="parent", subject_entity="Acme AG"))
                   ).read({}, FIRM, _art("Acme AG insolvent"), [])
    assert v["bucket"] == "GROUP" and v["read_as"] == "UGLY"
    own = await make(Provider(verdict(bucket="UGLY", link="promoter"))).read(
        {}, FIRM, _art("promoter arrested"), [])
    assert own["bucket"] == "UGLY", "a promoter's arrest is the firm's own risk (rule 5)"


# --------------------------------------------------------------------------- #
# The answer, the bill and the budget
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_the_last_message_is_the_answer_and_its_cost_is_added_up():
    ledger: dict[str, Any] = {}
    v = await make(Provider(verdict(), usd=0.07)).read(ledger, FIRM, _art("x"), [])
    assert v["bucket"] == "BAD", "the interim message said VERIFY; the final one decides"
    assert ledger["usd"] == pytest.approx(0.07) and ledger["calls"] == 1 and ledger["read"] == 1


@pytest.mark.asyncio
async def test_a_spent_budget_sends_nothing():
    provider = Provider(verdict())
    with pytest.raises(ana.BudgetSpentError, match="budget"):
        await make(provider, daily_usd=1.0).read({"usd": 1.0}, FIRM, _art("x"), [])
    assert provider.bodies == []


@pytest.mark.asyncio
async def test_a_refusal_is_an_error_the_desk_can_read_never_a_guessed_verdict():
    out_of_credit = httpx.Response(403, json={"code": "forbidden", "error": (
        "Your team 0000aaaa-1111-2222-3333-444455556666 has either used all available "
        "credits or reached its monthly spending limit.")})
    for answer, said in [
            (httpx.Response(429, json={"error": {"message": "rate limit"}}),
             r"rate-limited or out of credit \(HTTP 429\)"),
            (out_of_credit, r"out of credit or at its spending limit \(HTTP 403\)"),
            (httpx.Response(401, json={"error": "Incorrect API key xai-ab***yz"}),
             r"key was refused \(HTTP 401\)"),
            ({"bucket": "PURPLE"}, "no bucket")]:
        with pytest.raises(ana.AnalystError, match=said) as err:
            await make(Provider(answer)).read({}, FIRM, _art("x"), [])
        # Goes into Register rows and the e-mail: the provider's own text never does.
        assert "0000aaaa" not in str(err.value) and "xai-" not in str(err.value)


@pytest.mark.asyncio
async def test_an_answer_in_a_shape_nobody_expected_is_an_error_not_a_crash():
    for body in ([1, 2], {"output": "x"}, {"output": [None, {"type": "message",
                                                             "content": [7]}]},
                 {"usage": {"cost_in_usd_ticks": "lots"}, "output": []}):
        with pytest.raises(ana.AnalystError):
            await make(Provider(httpx.Response(200, json=body))).read({}, FIRM, _art("x"), [])


@pytest.mark.asyncio
async def test_an_answer_with_no_price_still_counts_against_the_budget():
    def unpriced(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "completed", "usage": {
            "input_tokens": 100_000, "output_tokens": 10_000, "num_server_side_tools_used": 4},
            "output": [{"type": "message", "content": [
                {"type": "output_text", "text": json.dumps(verdict())}]}]})
    ledger: dict[str, Any] = {}
    a = ana.Analyst(ana.AnalystConfig(api_key="k"),
                    client=httpx.AsyncClient(transport=httpx.MockTransport(unpriced)))
    await a.read(ledger, FIRM, _art("x"), [])
    assert ledger["usd"] == pytest.approx(0.2 + 0.06 + 0.02), "tokens and pages at list price"


@pytest.mark.asyncio
async def test_after_three_failures_in_a_row_the_analyst_pauses_and_sends_nothing():
    provider = Provider([httpx.Response(503, json={})] * 3 + [verdict()])
    a = make(provider)
    for _ in range(3):
        with pytest.raises(ana.AnalystError, match="service is down"):
            await a.read({}, FIRM, _art("x"), [])
    with pytest.raises(ana.AnalystError, match="paused"):
        await a.read({}, FIRM, _art("x"), [])
    assert len(provider.bodies) == 3, "a provider that hangs is not asked for every story"


@pytest.mark.asyncio
async def test_a_link_not_on_a_page_the_model_opened_is_dropped_and_said_to_be():
    opened = ("https://nsearchives.nseindia.example/a.pdf",)
    kept = await make(Provider(verdict(evidence_url="https://www.nseindia.example/b.pdf"),
                               opened=opened)).read({}, FIRM, _art("x"), [])
    assert kept["evidence_url"].endswith("b.pdf"), "another host of a site it opened"
    v = await make(Provider(verdict(evidence_url="https://invented.example/story"),
                            opened=opened)).read({}, FIRM, _art("x"), [])
    assert v["evidence_url"] == "" and "not on a page it opened" in v["evidence_note"]


# --------------------------------------------------------------------------- #
# The monitor with a reader
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_a_namesake_is_set_aside_with_its_reason_and_never_read_twice(tmp_path):
    story = _art("Acme Solar sued for patent infringement over power chips")
    provider = Provider(verdict(
        bucket="REJECT", reject_code="NAMESAKE", identity="namesake",
        identity_basis="Acme Solar Corp of Texas, a chip maker, not the Surat module firm"))
    m, filed = monitor(tmp_path, FakeSearch({"Acme Solar": [story]}), make(provider))
    assert await m.scan_firm("EVAM", "f1") == 0 and filed == []
    aside = m.status("EVAM", [FIRM])["analyst"]["set_aside_recent"]
    assert aside[0]["code"] == "NAMESAKE" and "chip maker" in aside[0]["why"]
    await m.scan_firm("EVAM", "f1")
    assert len(provider.bodies) == 1, "a story set aside is not read (or paid for) again"


@pytest.mark.asyncio
async def test_a_parents_event_is_filed_as_the_parents_and_the_rules_do_not_overrule_it(
        tmp_path):
    story = _art("Acme AG files for insolvency in Hamburg")
    provider = Provider(verdict(
        bucket="GROUP", subject_entity="Acme AG", link="parent", role="subject",
        link_note="German parent of the Indian company", stage="proceedings opened"))
    m, filed = monitor(tmp_path, FakeSearch({"Acme Solar": [story]}), make(provider))
    assert await m.scan_firm("EVAM", "f1") == 1
    row = filed[0]
    reading = row["payload"]["analyst"]
    assert (row["signal"], row["payload"]["severity"], row["payload"]["category"]) == (
        "AMBER", "BAD", "group"), "amber, not the red the word 'insolvency' earns by rule"
    assert reading["subject"] == "Acme AG" and reading["link"] == "parent"
    assert reading["tag"] == "NEW" and reading["event_key"].startswith("insolvency:")
    assert "evidence" not in row["payload"], "the reading replaces the headline's evidence"
    stored = {**row, "id": "r1", "intel_type": "News", "is_dismissed": False}
    assert mon.rejudge(stored, FIRM) is None, "the daily re-check leaves a reading alone"


@pytest.mark.asyncio
async def test_a_story_the_analyst_could_not_read_is_filed_by_the_rules_and_says_so(tmp_path):
    story = _art("Acme Solar promoter arrested in loan fraud case")
    m, filed = monitor(tmp_path, FakeSearch({"Acme Solar": [story]}),
                       make(Provider(httpx.Response(503, json={}))))
    assert await m.scan_firm("EVAM", "f1") == 1
    payload = filed[0]["payload"]
    assert payload["severity"] == "UGLY" and payload["analyst"]["read"] == "not_read"
    assert "HTTP 503" in payload["analyst"]["why"]
    assert m.status("EVAM", [FIRM])["analyst"]["today"]["not_read"] == 1
    assert "not read by the analyst" in mailer.analyst_block(mon.article_of(
        {**filed[0], "intel_type": "News"}))


@pytest.mark.asyncio
async def test_a_second_report_of_an_event_is_counted_not_filed_and_a_change_is_an_update(
        tmp_path):
    first = _art("NCLT hears insolvency plea against Acme Solar")
    again = _art("Insolvency petition against Acme Solar: what we know")
    moved = _art("NCLT dismisses insolvency plea against Acme Solar")
    search = FakeSearch({"Acme Solar": [first]})
    provider = Provider([verdict()])
    m, filed = monitor(tmp_path, search, make(provider))
    await m.scan_firm("EVAM", "f1")
    key = filed[0]["payload"]["analyst"]["event_key"]

    search.articles["Acme Solar"] = [first, again]
    provider.answers = [verdict(same_event=key, novelty="repeat")]
    assert await m.scan_firm("EVAM", "f1") == 0 and len(filed) == 1
    assert [e["key"] for e in provider_events(provider)] == [key], "the reader is shown the event"
    event = m.store.tenant("EVAM")["events"]["f1"][0]
    assert event["reports"] == 2 and len(event["urls"]) == 2

    search.articles["Acme Solar"] = [first, again, moved]
    provider.answers = [verdict(same_event=key, novelty="update", stage="dismissed",
                                outcome="favourable", bucket="WATCH",
                                what_new="The tribunal dismissed the petition.")]
    assert await m.scan_firm("EVAM", "f1") == 1
    reading = filed[1]["payload"]["analyst"]
    assert reading["tag"] == "UPDATE" and reading["what_new"].startswith("The tribunal")
    assert reading["event_key"] == key and event["stage"] == "dismissed"
    assert m.status("EVAM", [FIRM])["analyst"]["today"]["repeats"] == 1


def test_a_graver_story_is_never_swallowed_as_a_repeat_and_an_unkeyed_update_counts():
    events: list[dict[str, Any]] = []
    first = verdict(bucket="BAD")
    key, tag = ana.place_event(events, first, _art("petition filed"), TODAY)
    assert tag == "NEW"
    # The model matched the event and called it a repeat — but it is now an admission.
    graver = verdict(bucket="UGLY", same_event=key, novelty="repeat", stage="admitted (CIRP)",
                     what="The tribunal admitted the petition.")
    assert ana.place_event(events, graver, _art("admitted"), TODAY) == (key, "UPDATE")
    assert "now read as UGLY, was BAD" in graver["what_new"] and events[0]["bucket"] == "UGLY"
    # Same matter in the same words, no key cited, state changed: an update, not a repeat.
    moved = verdict(bucket="UGLY", same_event="", novelty="update", stage="liquidation ordered")
    assert ana.place_event(events, moved, _art("liquidation"), TODAY) == (key, "UPDATE")
    # A plain second copy is still a repeat.
    copy = verdict(bucket="UGLY", same_event=key, novelty="repeat",
                   stage="liquidation ordered")
    assert ana.place_event(events, copy, _art("copy"), TODAY) == (key, "REPEAT")
    assert events[0]["reports"] == 4 and len(events) == 1


def test_a_later_stage_or_a_turn_in_the_firms_favour_is_an_update_even_unannounced():
    events: list[dict[str, Any]] = []
    key, _ = ana.place_event(events, verdict(bucket="UGLY", stage="admitted (CIRP)"),
                             _art("a"), TODAY)
    # The model said "new" (the search desk always does) for the same matter, same grade.
    later = verdict(bucket="UGLY", stage="liquidation ordered", novelty="new")
    assert ana.place_event(events, later, _art("b"), TODAY) == (key, "UPDATE")
    assert "liquidation ordered" in later["what_new"]
    kind = verdict(bucket="WATCH", stage="dismissed", outcome="favourable", novelty="new")
    assert ana.place_event(events, kind, _art("c"), TODAY) == (key, "UPDATE")
    assert events[0]["stage"] == "dismissed", "the desk is not left believing it is live"
    # Citing an event of another kind is not the same event.
    other = verdict(event_type="governance", matter_id="CFO resignation", same_event=key,
                    novelty="repeat", bucket="BAD", stage="resigned")
    assert ana.place_event(events, other, _art("d"), TODAY)[1] == "NEW"


def provider_events(provider: Provider) -> list[dict[str, Any]]:
    """The events the reader was shown in its latest call."""
    user = provider.bodies[-1]["input"][1]["content"]
    shown = user.split("EVENTS ALREADY REPORTED TO THE DESK FOR THIS COMPANY\n")[1]
    return json.loads(shown.split("\n\nSTORY FOUND")[0])


@pytest.mark.asyncio
async def test_an_old_fact_never_sent_is_a_late_find(tmp_path):
    old = (TODAY - timedelta(days=9)).strftime("%Y-%m-%d")
    m, filed = monitor(tmp_path, FakeSearch({"Acme Solar": [_art("Acme Solar summoned by SEBI")]}),
                       make(Provider(verdict(event_date=old, first_public_date=old))))
    await m.scan_firm("EVAM", "f1")
    assert filed[0]["payload"]["analyst"]["tag"] == "LATE FIND"


@pytest.mark.asyncio
async def test_an_adverse_story_the_name_rules_refuse_still_gets_a_readers_decision(tmp_path):
    # Found under the short name with no sector word or city: the rules refuse it.
    firm = {**FIRM, "name": "Zentrix Energy", "legal_name": "Zentrix Energy Pvt Ltd",
            "aliases": [], "city": ""}
    story = _art("Zentrix director held in cheating case", matched="Zentrix")
    search = FakeSearch({"Zentrix Energy": [story]})
    m, filed = monitor(tmp_path, search, None, [firm])
    assert await m.scan_firm("EVAM", "f1") == 0, "rules alone: refused, as before"
    m, filed = monitor(tmp_path, search, make(Provider(verdict(bucket="UGLY"))), [firm])
    assert await m.scan_firm("EVAM", "f1") == 1 and filed[0]["payload"]["severity"] == "UGLY"
    # ... and when the reader cannot be asked, a refused story stays refused.
    m, filed = monitor(tmp_path / "b", search, make(Provider(httpx.Response(500, json={}))),
                       [firm])
    assert await m.scan_firm("EVAM", "f1") == 0 and filed == []


@pytest.mark.asyncio
async def test_a_refused_story_the_reader_could_not_confirm_is_not_filed_against_the_firm(
        tmp_path):
    firm = {**FIRM, "name": "Zentrix Energy", "legal_name": "Zentrix Energy Pvt Ltd",
            "aliases": [], "city": ""}
    story = _art("Zentrix director held in cheating case", matched="Zentrix")
    m, filed = monitor(tmp_path, FakeSearch({"Zentrix Energy": [story]}), make(Provider(
        verdict(bucket="VERIFY", identity="unconfirmed", read="headline_only"))), [firm])
    assert await m.scan_firm("EVAM", "f1") == 0 and filed == []
    aside = m.status("EVAM", [firm])["analyst"]["set_aside_recent"][0]
    assert aside["code"] == "UNCONFIRMED" and aside["rules"] == "UGLY"


def test_the_recheck_shields_only_a_reading_that_confirmed_who_the_story_is_about():
    row = {"id": "r", "intel_type": "News", "is_dismissed": False, "title": "Zentrix fraud",
           "payload": {"monitor": True, "severity": "BAD", "title": "Zentrix fraud",
                       "matched": "Zentrix", "analyst": {"bucket": "BAD"}}}
    firm = {**FIRM, "name": "Zentrix Energy", "legal_name": "Zentrix Energy Pvt Ltd",
            "aliases": [], "city": ""}
    assert "dismiss" in (mon.rejudge(row, firm) or {}), "unconfirmed: the name rules still judge"
    row["payload"]["analyst"]["identity"] = "confirmed"
    assert mon.rejudge(row, firm) is None


@pytest.mark.asyncio
async def test_a_failed_register_write_loses_nothing_and_is_not_paid_for_twice(tmp_path):
    story = _art("Acme Solar promoter arrested in loan fraud case")
    provider = Provider(verdict(bucket="UGLY", event_type="enforcement_criminal",
                                matter_id="FIR 12/2026"))
    m, filed = monitor(tmp_path, FakeSearch({"Acme Solar": [story]}), make(provider))
    real_file, fails = m.file, [1]

    async def flaky(tenant, key, row):
        if fails:
            fails.pop()
            raise RuntimeError("Register 503")
        await real_file(tenant, key, row)

    m.file = flaky
    assert await m.scan_firm("EVAM", "f1") == 0
    assert m.store.tenant("EVAM")["events"]["f1"] == [], "not the desk's until it is on file"
    assert await m.scan_firm("EVAM", "f1") == 1 and filed[0]["payload"]["severity"] == "UGLY"
    assert filed[0]["payload"]["analyst"]["tag"] == "NEW", "never set aside as its own repeat"
    assert len(provider.bodies) == 1, "the retry files the reading it already paid for"
    assert m.store.tenant("EVAM")["unfiled"] == {}


@pytest.mark.asyncio
async def test_an_unusable_answer_costs_its_story_a_reading_never_the_whole_pass(tmp_path):
    stories = [_art("Acme Solar fraud FIR"), _art("Acme Solar plant sealed")]
    m, filed = monitor(tmp_path, FakeSearch({"Acme Solar": stories}),
                       make(Provider(httpx.Response(200, json=[1, 2]))))
    run = await m.run("EVAM", full=True)
    assert run["done"] == 1 and len(filed) == 2
    assert all(r["payload"]["analyst"]["read"] == "not_read" for r in filed)


@pytest.mark.asyncio
async def test_with_the_key_taken_away_the_rules_decide_what_the_reader_set_aside(tmp_path):
    story = _art("Acme Solar sued over power chips")
    m, filed = monitor(tmp_path, FakeSearch({"Acme Solar": [story]}), make(Provider(
        verdict(bucket="REJECT", reject_code="NAMESAKE", identity="namesake"))))
    assert await m.scan_firm("EVAM", "f1") == 0
    m.analyst = None
    assert await m.scan_firm("EVAM", "f1") == 1, "no reader to answer for it: the rules file it"


@pytest.mark.asyncio
async def test_official_history_is_graded_by_the_rules_and_spends_nothing(tmp_path,
                                                                         monkeypatch):
    async def ibbi(client, pages):
        return official.parse_ibbi(IBBI_HTML), 1

    monkeypatch.setattr(official, "fetch_ibbi", ibbi)
    firm = {"id": "v", "name": "Vatika IT Parks", "legal_name": "Vatika IT Parks Pvt Ltd"}
    provider = Provider(verdict())
    m, filed = monitor(tmp_path, FakeSearch(), make(provider), [firm])
    m.config.ibbi = True
    await m.run_official("EVAM")
    assert filed and provider.bodies == []


@pytest.mark.asyncio
async def test_a_history_pass_is_graded_by_the_rules_and_spends_nothing(tmp_path):
    provider = Provider(verdict())
    m, filed = monitor(tmp_path, FakeSearch({"Acme Solar": [_art("Acme Solar fraud FIR")]}),
                       make(provider))
    await m.run("EVAM", full=True, history=True)
    assert len(filed) == 1 and provider.bodies == []
    assert "analyst" not in filed[0]["payload"]


# --------------------------------------------------------------------------- #
# The search desk
# --------------------------------------------------------------------------- #
def found(**kw: Any) -> dict[str, Any]:
    return {"headline": "CRISIL flags delays in debt servicing at Acme Solar",
            "url": "https://www.crisil.example/rationale/acme", "publisher": "CRISIL",
            "published": TODAY.strftime("%Y-%m-%d"), "language": "en",
            **verdict(bucket="UGLY", event_type="rating_action", matter_id="bank loan rating",
                      evidence_url=""), **kw}


@pytest.mark.asyncio
async def test_the_search_desk_files_what_it_read_and_holds_a_link_it_did_not_open(tmp_path):
    answer = {"items": [found(),
                        found(headline="Acme Solar unit sealed by pollution board",
                              url="https://unopened.example/story", matter_id="closure order"),
                        found(headline="Acme Solar Corp chip suit", bucket="REJECT",
                              reject_code="NAMESAKE")],
              "namesakes_seen": ["Acme Solar Corp (US chips)"],
              "searched": ["CRISIL, ICRA rationales", "Hindi press"]}
    answer["items"].append(found(headline="Acme Solar: click here",
                                 url="javascript:alert(document.cookie)"))
    provider = Provider(answer, opened=("https://crisil.example/x",))
    m, filed = monitor(tmp_path, FakeSearch(), make(provider, discover_desks=("news",)))
    assert await m.scan_firm("EVAM", "f1", deep=True) == 2
    body = provider.bodies[0]
    assert {t["type"] for t in body["tools"]} == {"web_search", "x_search"}
    by_title = {r["title"]: r for r in filed}
    read = by_title["CRISIL flags delays in debt servicing at Acme Solar"]
    assert read["payload"]["severity"] == "UGLY" and read["payload"]["via"] == "Analyst search"
    assert read["payload"]["analyst"]["evidence_url"] == read["url"]
    held = by_title["Acme Solar unit sealed by pollution board"]["payload"]["analyst"]
    assert held["bucket"] == "VERIFY" and "not among the pages it opened" in held["evidence_note"]
    deep = m.store.firm("EVAM", "f1")["deep"]
    assert deep["ok"] and deep["namesakes"] == ["Acme Solar Corp (US chips)"]
    assert deep["searched"] == ["news: CRISIL, ICRA rationales", "news: Hindi press"]
    assert deep["unlinked"] == 1, "a found item with no web link is counted, never filed"
    assert all(r["url"].startswith("https://") for r in filed)

    # The digest sends what was read and holds the unconfirmed item back, saying so.
    rows = [{**r, "intel_type": "News"} for r in filed]
    day = TODAY.strftime("%Y-%m-%d")
    pairs, coverage = mon.findings_digest(rows, [FIRM], m.store.tenant("EVAM"), day, day)
    assert [a["title"] for a in pairs[0][1]] == [read["title"]] and coverage["held"] == 1
    assert "held on the News Radar screen" in mailer._coverage_note(coverage, 1)


@pytest.mark.asyncio
async def test_the_search_desk_settles_who_the_firm_is_then_asks_the_rating_and_filing_sites(
        tmp_path):
    card = {"legal_name": "Acme Solar Private Limited", "cin": "U00000GJ2015PTC000001",
            "registered_office": "Surat", "listed_as": "", "website": "acmesolar.example",
            "business": "solar modules", "parent_or_group": "", "confidence": "high",
            "basis": "CIN on the registry page"}
    news = {"identity_card": card, "items": [found(
                headline="Acme Solar posts half-year loss", url="https://crisil.example/h1",
                bucket="WATCH", event_type="results", matter_id="H1 results")],
            "namesakes_seen": [], "searched": ["web"]}
    provider = Provider([news, {"items": [found()], "namesakes_seen": [], "searched": ["c"]},
                         httpx.Response(503, json={})],
                        opened=("https://crisil.example/x",))
    m, filed = monitor(tmp_path, FakeSearch(), make(provider))
    assert await m.scan_firm("EVAM", "f1", deep=True) == 2
    first, *sides = provider.bodies
    assert {t["type"] for t in first["tools"]} == {"web_search", "x_search"}
    assert "identity_card" in json.dumps(first["text"]["format"]["schema"])
    for body in sides:
        tool, = body["tools"]
        assert tool["type"] == "web_search" and tool["filters"]["allowed_domains"], \
            "the rating and filings desks search only their own sites, and not X"
        assert "Acme Solar Private Limited" in body["input"][1]["content"]
        assert "ALREADY FOUND BY THE NEWS DESK" in body["input"][1]["content"]
    deep = m.store.firm("EVAM", "f1")["deep"]
    failed = [d for d, v in deep["desks"].items() if not v["ok"]]
    assert len(failed) == 1 and "service is down" in deep["desks"][failed[0]]["note"]
    assert m.store.firm("EVAM", "f1")["card"]["cin"] == card["cin"]
    # Every later reading is told which company the desk worked out this is.
    provider.answers = [verdict()]
    await m._file_all("EVAM", FIRM, [_art("Acme Solar plant sealed")])
    assert "WHICH COMPANY THIS IS" in provider.bodies[-1]["input"][1]["content"]


@pytest.mark.asyncio
async def test_a_firms_first_search_sweeps_a_month_and_later_ones_run_from_the_last(tmp_path):
    card = {"legal_name": "Acme Solar Private Limited", "confidence": "high",
            "promoters_and_directors": ["Asha Rao", "Ravi Menon"]}
    provider = Provider({"identity_card": card, "items": [], "namesakes_seen": [],
                         "searched": ["web"]})
    m, _ = monitor(tmp_path, FakeSearch(), make(provider, discover_desks=("news",)))
    today = datetime.now(mon.desk_tz())

    def window() -> str:
        return provider.bodies[-1]["input"][1]["content"].split("WINDOW: ")[1][:24]

    await m.scan_firm("EVAM", "f1", deep=True)
    month = (today - timedelta(days=30)).strftime("%Y-%m-%d")
    assert window() == f"{month} to {today:%Y-%m-%d}", "the first search sweeps 30 days"
    st = m.store.firm("EVAM", "f1")
    assert st["deep"]["first_sweep"] and st["card"]["promoters_and_directors"][1] == "Ravi Menon"
    await m.scan_firm("EVAM", "f1", deep=True)
    assert window().startswith((today - timedelta(days=2)).strftime("%Y-%m-%d")), \
        "then a day or two, overlap included"
    assert "Ravi Menon" in provider.bodies[-1]["input"][1]["content"], \
        "the promoters it found are searched for on later nights"
    # Missed for five nights (a failed search does not move the mark): the gap is covered.
    st["deep_ok_at"] = (today - timedelta(days=5)).timestamp()
    provider.answers = [httpx.Response(503, json={}), provider.answers]
    await m.scan_firm("EVAM", "f1", deep=True)
    await m.scan_firm("EVAM", "f1", deep=True)
    assert window().startswith((today - timedelta(days=6)).strftime("%Y-%m-%d"))


@pytest.mark.asyncio
async def test_a_search_asked_for_from_the_screen_keeps_to_the_search_desks_share(tmp_path):
    provider = Provider({"items": [], "namesakes_seen": [], "searched": []})
    m, _ = monitor(tmp_path, FakeSearch(), make(provider, daily_usd=1.0))
    ana.today_ledger(m.store.tenant("EVAM"), datetime.now(mon.desk_tz()).strftime(
        "%Y-%m-%d"))["usd"] = 0.6
    await m.scan_firm("EVAM", "f1", deep=True)
    assert provider.bodies == [] and "share" in m.store.firm("EVAM", "f1")["deep"]["note"]


@pytest.mark.asyncio
async def test_the_nightly_search_takes_flagged_firms_first_and_stops_at_its_count(tmp_path):
    firms = [{**FIRM, "id": f"f{i}", "name": f"Acme{i} Solar",
              "legal_name": f"Acme{i} Solar Pvt Ltd", "aliases": []} for i in range(4)]
    provider = Provider({"items": [], "namesakes_seen": [], "searched": ["web"]}, usd=0.5)
    m, _ = monitor(tmp_path, FakeSearch(), make(provider, discover_per_night=2, daily_usd=10),
                   firms)
    m.store.firm("EVAM", "f3")["flagged_at"] = TODAY.timestamp()
    run = await m.run("EVAM")
    looked = {json.loads(b["input"][1]["content"].split("(public facts)\n")[1].split(
        "\n\n")[0])["name"] for b in provider.bodies}
    assert len(looked) == 2 and "Acme3 Solar" in looked, "the flagged firm is searched first"
    assert "the analyst searched 2 firms itself" in run["note"]
    asked = len(provider.bodies)
    await m.run("EVAM")
    assert len(provider.bodies) == asked, "the night's count is not spent twice"


@pytest.mark.asyncio
async def test_the_search_desk_leaves_the_reader_its_share_of_the_budget(tmp_path):
    firms = [{**FIRM, "id": f"f{i}", "name": f"Acme{i} Solar", "aliases": []} for i in range(6)]
    provider = Provider({"items": [], "namesakes_seen": [], "searched": []}, usd=0.25)
    m, _ = monitor(tmp_path, FakeSearch(), make(provider, discover_per_night=6, daily_usd=5),
                   firms)
    await m.run("EVAM")
    spent = m.status("EVAM", firms)["analyst"]["today"]["usd"]
    assert 3.0 <= spent <= 4.5, "stops near 60% of the day's budget (two firms run at once)"
    assert len(provider.bodies) < 6 * 3


# --------------------------------------------------------------------------- #
# The digest email
# --------------------------------------------------------------------------- #
def test_the_email_says_whose_event_it_is_what_stage_and_what_to_do():
    reading = ana.apply_verdict(
        _art("Norda Energy to buy solar parks of insolvent Acme AG"),
        {**verdict(bucket="POSITIVE", subject_entity="Acme AG", link="parent", role="subject",
                   stage="signed, subject to merger control", india_perimeter="undisclosed",
                   amount_as_published="", amount_status="not_stated"), "model": "m"},
        key="m_and_a:acme-ag-sale", tag="NEW")
    html = mailer.analyst_block({**reading, "reports": 9})
    for said in ("About <b>Acme AG</b>, its parent", "signed, subject to merger control",
                 "India perimeter undisclosed", "9 reports of this event", "<b>What:</b>",
                 "<b>Evam:</b>", "<b>Next:</b>", "the page the analyst read"):
        assert said in html, said
    assert reading["severity"] == "GOOD"
    watch = ana.apply_verdict(_art("x"), {**verdict(bucket="GROUP"), "model": "m"},
                              key="k", tag="NEW")
    assert mailer.chip_label(watch) == "GROUP" and mailer.chip_label(_art("x")) is None


@pytest.mark.asyncio
async def test_the_digest_lists_what_the_analyst_set_aside_that_the_rules_called_adverse(
        tmp_path):
    story = _art("Acme Solar promoter arrested", url="https://news.example/a")
    m, _ = monitor(tmp_path, FakeSearch({"Acme Solar": [story]}), make(Provider(
        verdict(bucket="REJECT", reject_code="NOT_ADVERSE", meaning="an old case, closed"))))
    await m.scan_firm("EVAM", "f1")
    day = TODAY.strftime("%Y-%m-%d")
    _, coverage = mon.findings_digest([], [FIRM], m.store.tenant("EVAM"), day, day)
    assert coverage["set_aside_count"] == 1
    note = mailer._coverage_note(coverage, 0)
    assert "set aside by the analyst" in note and "Acme Solar promoter arrested" in note
    assert "not adverse" in note and "an old case, closed" in note


def test_an_events_card_leads_with_its_latest_state_not_its_gravest():
    def read(title: str, when: str, bucket: str, tag: str) -> dict[str, Any]:
        return {**_art(title), "when": when,
                "analyst": {"bucket": bucket, "event_key": "insolvency:cp-12", "tag": tag}}

    groups = mailer.stories([read("Petition admitted", "20261201", "UGLY", "NEW"),
                             read("Admission stayed on appeal", "20261205", "WATCH", "UPDATE")])
    assert [a["title"] for a in groups[0]] == ["Admission stayed on appeal", "Petition admitted"]


def test_reports_of_one_event_are_one_item_whatever_their_headlines_say():
    def read(title: str, key: str) -> dict[str, Any]:
        return {**_art(title), "analyst": {"bucket": "BAD", "event_key": key}}

    groups = mailer.stories([
        read("Norda Energy übernimmt Solarparks", "sale"),
        read("Norda signs deal with administrator", "sale"),
        read("Solarparks: Gläubiger melden Forderungen an", "claims")], "Acme")
    assert [len(g) for g in groups] == [2, 1]


# --------------------------------------------------------------------------- #
# Settings and the route
# --------------------------------------------------------------------------- #
def test_no_key_is_off_and_a_quoted_key_is_read_without_its_quotes(monkeypatch):
    assert not Settings(grok_api_key="").analyst_config().enabled
    cfg = Settings(grok_api_key=' "xai-abc" ', analyst_daily_usd="7.5,").analyst_config()
    assert cfg.api_key == "xai-abc" and cfg.enabled and cfg.daily_usd == 7.5
    assert cfg.discover_per_night == 0, "the search desk is asked for, never on by default"
    assert cfg.discover_desks == ("news", "ratings", "filings")
    assert Settings(grok_api_key="k", analyst_discover_desks=" News, ratings ").analyst_config(
        ).discover_desks == ("news", "ratings")


def test_a_deep_scan_is_refused_plainly_when_no_analyst_is_set_up(monkeypatch, tmp_path):
    monkeypatch.setenv("PULSE_MONITOR_FILE", str(tmp_path / "monitor.json"))
    monkeypatch.setenv("PULSE_MONITOR_ENABLED", "false")
    monkeypatch.setenv("PULSE_SCHEDULE_FILE", str(tmp_path / "schedules.json"))
    get_settings.cache_clear()
    try:
        with TestClient(create_app()) as client:
            r = client.post("/v1/news/monitor/scan",
                            json={"scope": "firm", "entity_id": "f1", "deep": True})
            assert r.status_code == 400 and "not set up" in r.json()["message"]
            status = client.get("/v1/news/monitor").json()["analyst"]
            assert status["enabled"] is False and "headline rules only" in status["note"]
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_the_dollar_is_spent_on_adverse_stories_only(tmp_path):
    provider = Provider(verdict(bucket="BAD"))
    m, filed = monitor(tmp_path, FakeSearch(), make(provider))
    good = {**_art("Acme Solar commissions a 50 MW plant"), "severity": "GOOD"}
    bad = {**_art("Acme Solar defaults on a bank loan"), "severity": "BAD"}
    assert await m._file_all("EVAM", FIRM, [good, bad]) == (2, 0)
    assert len(provider.bodies) == 1, "positive news is never sent to the paid reader"
    by_title = {r["title"]: r["payload"] for r in filed}
    assert "analyst" not in by_title[good["title"]], "filed by the rules, not marked unread"
    assert by_title[bad["title"]]["analyst"]["bucket"] == "BAD"
    ledger = ana.today_ledger(m.store.tenant("EVAM"),
                              datetime.now(mon.desk_tz()).strftime("%Y-%m-%d"))
    assert ledger["not_sent"] == 1 and not ledger.get("not_read")
    provider.bodies.clear()
    m2, _ = monitor(tmp_path / "all", FakeSearch(), make(provider, adverse_only=False))
    await m2._file_all("EVAM", FIRM, [good])
    assert len(provider.bodies) == 1, "switched off, every story is read as before"
