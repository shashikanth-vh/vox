"""Two ways a Grok seat (a monthly plan, nothing billed per question) works the book:
the news desk as an MCP server a Grok Bot connector calls, and the Grok app's scheduled
task that e-mails its answer to a connected mailbox. No test reaches the internet.
Firm names are made up. Run standalone with PULSE_TESTS_NO_REGISTER=1."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.news import grokmail
from app.news import mcp as newsmcp
from tests.test_mailbox import D0, FakeGoogle, FakeRegister, _msg, _reader, _thread
from tests.test_news_analyst import FIRM, found, monitor
from tests.test_news_bot import FULL_SEARCHED, KEY, html, pages, public_hosts  # noqa: F401
from tests.test_news_monitor import FakeSearch

CRISIL = "https://www.crisil.example/rationale/acme"


class Web:
    """The app's search client, as far as the Bot routes use it: the pages PULSE opens."""

    def __init__(self, routes: dict[str, Any]) -> None:
        self.client = pages(routes)

    async def http(self):  # noqa: ANN201
        return self.client

    async def aclose(self) -> None:
        await self.client.aclose()


@pytest.fixture
def app_with(monkeypatch, tmp_path):
    """The real app, its monitor swapped for one over made-up firms."""
    monkeypatch.setenv("PULSE_MONITOR_FILE", str(tmp_path / "monitor.json"))
    monkeypatch.setenv("PULSE_MONITOR_ENABLED", "false")
    monkeypatch.setenv("PULSE_SCHEDULE_FILE", str(tmp_path / "schedules.json"))
    monkeypatch.setenv("PULSE_BOT_KEY", KEY)
    get_settings.cache_clear()
    m, filed = monitor(tmp_path, FakeSearch(), None)
    web = Web({CRISIL: html("CRISIL: Acme Solar Private Limited — delays in debt servicing")})
    with TestClient(create_app()) as client:
        client.app.state.monitor = m
        client.app.state.search = web
        yield client, m, filed
    get_settings.cache_clear()


def rpc(client, method: str, params: dict[str, Any] | None = None, *, mid: int | None = 1,
        key: str | None = KEY, agent: str | None = None):
    body: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if mid is not None:
        body["id"] = mid
    headers = {"X-Bot-Key": key} if key else {}
    if agent:
        headers["X-Bot-Agent"] = agent
    return client.post("/v1/news/bot/mcp", json=body, headers=headers)


# --------------------------------------------------------------------------- #
# The desk as an MCP server
# --------------------------------------------------------------------------- #
def test_the_connector_handshakes_and_lists_the_three_tools(app_with):
    client, _, _ = app_with
    hello = rpc(client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "grok-bot", "version": "1"}})
    assert hello.status_code == 200
    result = hello.json()["result"]
    assert result["protocolVersion"] == "2025-06-18" and result["capabilities"]["tools"]
    unknown = rpc(client, "initialize", {"protocolVersion": "1999-01-01"}).json()["result"]
    assert unknown["protocolVersion"] in newsmcp.VERSIONS, "a version the server speaks"
    assert rpc(client, "notifications/initialized", mid=None).status_code == 202
    tools = rpc(client, "tools/list").json()["result"]["tools"]
    assert [t["name"] for t in tools] == ["get_sweep_instructions", "get_next_firms",
                                          "file_findings", "file_findings_batch",
                                          "get_stories_to_read", "file_readings"]
    said = rpc(client, "tools/call", {"name": "get_sweep_instructions"}).json()["result"]
    assert "IDENTITY" in said["structuredContent"]["instructions"], "the analyst's own rules"
    assert "Never search the web for their names" in said["structuredContent"]["instructions"]
    assert rpc(client, "ping").json()["result"] == {}
    assert rpc(client, "resources/list").json()["error"]["code"] == -32601
    assert client.get("/v1/news/bot/mcp", headers={"X-Bot-Key": KEY}).status_code == 405


def test_the_connector_door_checks_the_key(app_with):
    client, _, _ = app_with
    for key in (None, "wrong", KEY[:-1]):
        assert rpc(client, "tools/list", key=key).status_code == 401
    assert client.post("/v1/news/bot/mcp", content=b"{not json",
                       headers={"X-Bot-Key": KEY}).json()["error"]["code"] == -32700


def test_a_bot_run_through_the_connector_files_like_the_analyst(app_with):
    client, m, filed = app_with
    got = rpc(client, "tools/call", {"name": "get_next_firms", "arguments": {"limit": 3}})
    firms = got.json()["result"]["structuredContent"]["firms"]
    assert [f["firm"] for f in firms] == ["f1"]
    assert "sanction pending" not in str(firms) and "Vikram Lead" not in str(firms)
    report = {"firm": "f1", "items": [found()], "searched": FULL_SEARCHED,
              "identity_card": {"legal_name": "Acme Solar Private Limited",
                                "confidence": "high"}}
    out = rpc(client, "tools/call", {"name": "file_findings", "arguments": report}).json()
    data = out["result"]["structuredContent"]
    assert not out["result"]["isError"] and data["filed"] == 1 and data["held"] == 0
    assert filed[0]["payload"]["severity"] == "UGLY"
    assert m.store.firm("EVAM", "f1")["deep_ok_at"]
    again = rpc(client, "tools/call", {"name": "get_next_firms", "arguments": {}}).json()
    assert again["result"]["structuredContent"] == {
        "firms": [], "done": True,
        "reason": "Every firm due today has been searched. Stop now."}
    wrong = rpc(client, "tools/call", {"name": "file_findings",
                                       "arguments": {"firm": "nobody", "items": []}}).json()
    assert wrong["result"]["isError"] and "get_next_firms" in str(wrong["result"])


# --------------------------------------------------------------------------- #
# The Grok app's e-mailed sweep
# --------------------------------------------------------------------------- #
FIRMS = [{**FIRM, "id": f"f{i}", "name": f"Acme{i} Solar"} for i in range(3)]


def test_the_task_prompt_names_firms_by_code_and_public_facts_only():
    text, parts = grokmail.task_prompt(FIRMS, part=1, size=2, days=30)
    assert parts == 2 and "part 1 of 2" in text and "the last 30 days" in text
    ref = grokmail.ref_of("f0")
    assert ref in text or grokmail.ref_of("f1") in text
    for secret in ("Vikram Lead", "GRP-ACME", "sanction pending", "exposure", "f0 |"):
        assert secret not in text, secret
    assert "Asha Rao" in text, "the promoters are searched by name"
    again, _ = grokmail.task_prompt(list(reversed(FIRMS)), part=1, size=2, days=2)
    assert [ln[:7] for ln in again.splitlines() if ln.startswith("P")][:2] == \
        [ln[:7] for ln in text.splitlines() if ln.startswith("P")][:2], "same firms each day"


def test_the_answer_block_survives_mail_wrapping_and_counts_what_it_cannot_read():
    ref = grokmail.ref_of("f1")
    text = (f"Summary for today.\n\n{grokmail.BEGIN}\n"
            f'{{"ref": "{ref}", "headline": "Acme Solar rating cut",\n'
            f' "url": "{CRISIL}"}}\n'
            '{"ref": "P00000Z", "headline": "bad code"}\n'
            "this is prose, not a finding\n"
            f'{{"ref": "{grokmail.ref_of("f2")}", "nothing": true}}\n'
            f'{{"ref": "{ref}", "headline": "never closed"\n'
            f'{{"ref": "{ref}", "headline": "Acme Solar second"}}\n'
            f"{grokmail.END}\n")
    block = grokmail.read_block(text)
    assert [e["headline"] for e in block["events"]] == ["Acme Solar rating cut",
                                                        "Acme Solar second"]
    assert block["nothing"] == [grokmail.ref_of("f2")]
    assert block["broken"] == 3 and not block["truncated"]
    assert grokmail.read_block("an ordinary e-mail") is None
    cut = grokmail.read_block(f"{grokmail.BEGIN}\n{{\"ref\": \"{ref}\", \"nothing\": true}}")
    assert cut["truncated"] and cut["nothing"] == [ref]


@pytest.mark.asyncio
async def test_a_sweep_email_is_filed_once_and_a_firm_it_skips_stays_unsearched(tmp_path):
    m, filed = monitor(tmp_path, FakeSearch(), None, FIRMS)
    client = pages({CRISIL: html("CRISIL: Acme1 Solar — delays in debt servicing")})
    item = found(headline="CRISIL flags delays at Acme1 Solar")
    text = "\n".join([grokmail.BEGIN,
                      json.dumps({"ref": grokmail.ref_of("f1"), **item}),
                      json.dumps({"ref": grokmail.ref_of("f2"), "nothing": True}),
                      json.dumps({"ref": "PABCDEF", "nothing": True}),
                      grokmail.END])
    out = await m.grok_mail("EVAM", "<s1@x.ai>", "tasks@x.ai", text, client)
    assert out["filed"] == 1 and out["firms"] == 2 and out["unknown_codes"] == 1
    assert filed[0]["payload"]["via"] == "Grok task search"
    f2 = m.store.firm("EVAM", "f2")
    assert f2["deep_ok_at"], "searched, nothing found"
    assert not f2["deep"]["depth_ok"], "recorded as short of the full method, not held back"
    assert not m.store.firm("EVAM", "f0").get("deep_ok_at"), "not in the answer: not searched"
    assert await m.grok_mail("EVAM", "<s1@x.ai>", "tasks@x.ai", text, client) == {
        "already": True}
    assert len(filed) == 1
    status = m.status("EVAM")["grok_mail"]
    assert status["emails"] == 1 and status["last"]["filed"] == 1 and "seen" not in status
    assert await m.grok_mail("EVAM", "<o@x.ai>", "a@x.ai", "no block here", client) is None


@pytest.mark.asyncio
async def test_the_mail_reader_hands_a_sweep_to_the_desk_and_refuses_a_stranger(tmp_path):
    body = f"Daily sweep\n{grokmail.BEGIN}\n{grokmail.END}\n"
    google = FakeGoogle("madhu@evamfinance.com", {
        "t1": _thread("t1", _msg("t1-a", "Grok <noreply@mail.x.ai>", "madhu@evamfinance.com",
                                 D0, "PRISM news sweep", body)),
        "t2": _thread("t2", _msg("t2-a", "Someone <a@spoof.example>", "madhu@evamfinance.com",
                                 D0 + timedelta(hours=1), "PRISM news sweep", body)),
        "t3": _thread("t3", _msg("t3-a", "Madhu <madhu@evamfinance.com>", "x@evamfinance.com",
                                 D0, "Fwd: sweep", "see below\n\n> " + body)),
    })
    register = FakeRegister([])
    handed: list[tuple[str, str, str]] = []

    async def news(tenant: str, message_id: str, sender: str, text: str):
        handed.append((tenant, message_id, sender))
        return {"filed": 0}

    reader = _reader(tmp_path, google, register)
    reader._news = news
    stats: dict[str, Any] = {"seen": 0, "filed": 0, "queued": 0, "skipped": {}, "errors": 0,
                             "news_sweeps": 0, "documents": {}}
    for tid in ("t1", "t2", "t3"):
        await reader._one_thread("EVAM", "madhu@evamfinance.com", "acc", tid, [], stats)
    assert [h[2] for h in handed] == ["noreply@mail.x.ai", "madhu@evamfinance.com"], \
        "x.ai's subdomain, and a forward from the desk (the sweep sits in the quoted part)"
    assert stats["news_sweeps"] == 2
    assert stats["skipped"] == {"news sweep from an unexpected sender": 1}
    assert register.filed == [] and stats["queued"] == 0, "never filed as a conversation"


def test_the_task_prompt_route_is_for_admins(app_with):
    client, _, _ = app_with
    asked = client.get("/v1/news/grok-task?days=30",
                       headers={"X-User-Email": "a@evamfinance.com", "X-User-Roles": "Admin"})
    assert asked.status_code == 200 and asked.headers["X-Parts"] == "1"
    assert grokmail.BEGIN in asked.text and "the last 30 days" in asked.text
    denied = client.get("/v1/news/grok-task",
                        headers={"X-User-Email": "r@evamfinance.com", "X-User-Roles": "RM"})
    assert denied.status_code == 403


def test_several_firms_are_filed_in_one_call(app_with):
    client, m, filed = app_with
    rpc(client, "tools/call", {"name": "get_next_firms", "arguments": {"limit": 10}})
    reports = [{"firm": "f1", "items": [found()], "searched": FULL_SEARCHED},
               {"firm": "nobody", "items": []}]
    out = rpc(client, "tools/call", {"name": "file_findings_batch",
                                     "arguments": {"reports": reports}}).json()["result"]
    data = out["structuredContent"]
    assert [(r["firm"], r["ok"]) for r in data["results"]] == [("f1", True), ("nobody", False)]
    assert data["filed"] == 1 and len(filed) == 1, "a wrong firm never stops the others"
    assert m.store.firm("EVAM", "f1")["deep_ok_at"]
    many = {"reports": [{"firm": "f1", "items": []}] * (newsmcp.BATCH_MAX + 1)}
    over = rpc(client, "tools/call", {"name": "file_findings_batch", "arguments": many})
    assert over.json()["result"]["isError"] and len(filed) == 1


def test_claudes_finds_carry_claudes_name(app_with):
    client, m, filed = app_with
    rpc(client, "tools/call", {"name": "get_next_firms", "arguments": {}}, agent="claude")
    report = {"firm": "f1", "items": [found()], "searched": ["web"]}
    rpc(client, "tools/call", {"name": "file_findings_batch",
                               "arguments": {"reports": [report]}}, agent="claude")
    assert filed[0]["payload"]["via"] == "Claude search"
    assert filed[0]["payload"]["analyst"]["model"] == "Claude"
    assert m.bot_night("EVAM")["by"] == {"Claude": 1}
    from app.news import mailer
    assert ">CLAUDE</span>" in mailer.bot_badge({"via": "Claude search"})


@pytest.mark.asyncio
async def test_an_emailed_answer_is_taken_whole_however_many_stories_a_firm_has(tmp_path):
    m, _ = monitor(tmp_path, FakeSearch(), None)
    ref = grokmail.ref_of("f1")
    lines = [json.dumps({"ref": ref, **found(headline=f"Event {n}", matter_id=f"m{n}",
                                             url=f"https://n.example/{n}")}) for n in range(18)]
    text = "\n".join([grokmail.BEGIN, *lines, grokmail.END])
    out = await m.grok_mail("EVAM", "<big@x.ai>", "tasks@x.ai", text, pages({}))
    assert out["events"] == 18 and out["found"] == 18 and out["filed"] == 18
