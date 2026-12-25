"""Chitti's agent: Sarvam picks the reads, the Register answers as the caller, Sarvam writes.

Both sides are faked at the HTTP layer (httpx.MockTransport), so these tests drive the
real loop, the real SSE shape the ATLAS widget parses, and the real signed Register call."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from evam_backend_core.internal_token import verify_internal_context
from httpx import ASGITransport, AsyncClient

from app.agent.llm import SarvamChat
from app.agent.loop import Agent, complete_turn, stream_turn
from app.agent.tools import RegisterTools, compact, fit
from app.config import Settings
from app.identity import CallerIdentity

SECRET = "s" * 48
CALLER = CallerIdentity(tenant="EVAM", email="admin@evamfinance.com", user_id="u-1",
                        roles=("Admin",), matrix_version=3)

WORKLOAD = {
    "person": {"name": "Bhavana Rao", "role": "Deal Analyst"},
    "matched_names": ["Bhavana", "Bhavana Rao"],
    "summary": {"live": 2, "live_amount_cr": 52.0, "waiting_on_them": 1},
    "live": [
        {"kind": "Lending", "company": "Sunrise Agro", "stage": "Diligence", "days_in_stage": 41,
         "amount_cr": 12.0, "role": "Analyst", "pending_with": "Client", "bucket": "flight",
         "entity_id": "6f1c9b8e-0000-4000-8000-000000000001"},
        {"kind": "Platform deal", "company": "Zeon Solar", "stage": "IM Circulated",
         "days_in_stage": 9, "amount_cr": 40.0, "role": "RM", "bucket": "flight"}],
    "live_total": 2,
    "waiting_on_them": [{"what": "overdue lead follow-up", "company": "Kintech Synergy"}],
    "restricted": [],
}


def settings(**over: Any) -> Settings:
    base: dict[str, Any] = {"agent_enabled": True, "agent_api_key": "k" * 36,
                            "register_api_key": "svc-chitti", "internal_signing_secret": SECRET,
                            "register_base_url": "http://register", "agent_max_steps": 4}
    base.update(over)
    return Settings(**base)


def sse(*chunks: dict[str, Any]) -> bytes:
    return b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks) + b"data: [DONE]\n\n"


def tool_call_turn(name: str, args: dict[str, Any]) -> bytes:
    return sse({"choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [
        {"index": 0, "id": "call-1", "type": "function",
         "function": {"name": name, "arguments": json.dumps(args)[:10]}}]}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": json.dumps(args)[10:]}}]}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
         "usage": {"prompt_tokens": 400, "completion_tokens": 20, "total_tokens": 420}})


def text_turn(*pieces: str) -> bytes:
    return sse(*[{"choices": [{"index": 0, "delta": {"content": p}}]} for p in pieces],
               {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 900, "completion_tokens": 80, "total_tokens": 980,
                          "prompt_tokens_details": {"cached_tokens": 256}}})


class FakeSarvam:
    def __init__(self, *replies: bytes | int) -> None:
        self.replies = list(replies)
        self.bodies: list[dict[str, Any]] = []
        self.headers: list[httpx.Headers] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        self.headers.append(request.headers)
        reply = self.replies.pop(0)
        if isinstance(reply, int):
            return httpx.Response(reply, json={"error": {"message": "nope"}})
        return httpx.Response(200, content=reply, headers={"content-type": "text/event-stream"})


class FakeRegister:
    def __init__(self, body: Any = None, status: int = 200) -> None:
        self.body = WORKLOAD if body is None else body
        self.status = status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json=self.body)


def agent(sarvam: FakeSarvam, register: FakeRegister, **over: Any) -> Agent:
    s = settings(**over)
    return Agent(s, SarvamChat(base_url="https://sarvam.test/v1", api_key="k" * 36, model="sarvam-105b",
                               transport=httpx.MockTransport(sarvam)),
                 RegisterTools(s, transport=httpx.MockTransport(register)))


async def collect(a: Agent, question: str, history: list[dict[str, Any]] | None = None
                  ) -> tuple[str, list[dict[str, Any]]]:
    chunks = []
    async for raw in stream_turn(a, [*(history or []), {"role": "user", "content": question}], CALLER,
                                 request_id="req-1", completion_id="c-1", created=0,
                                 model="prism-chitti", timeout_s=30):
        if raw.startswith("data: {"):
            chunks.append(json.loads(raw[6:]))
    text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
    return text, chunks


async def test_person_question_reads_as_the_caller_and_streams_the_answer():
    sarvam = FakeSarvam(tool_call_turn("person_workload", {"person": "Bhavana"}),
                        text_turn("Bhavana Rao has **2 live lines** worth ₹52 Cr. ",
                                  "Sunrise Agro has sat 41 days in Diligence, pending with the client."))
    register = FakeRegister()
    text, chunks = await collect(agent(sarvam, register), "what is bhavana handling?")

    assert "Bhavana Rao has **2 live lines**" in text and "41 days in Diligence" in text
    progress = [c["event"]["data"]["description"] for c in chunks if "event" in c]
    assert "Looking at what Bhavana is handling…" in progress
    # The Register call: the exact path, the caller's identity re-bound to it.
    req = register.requests[0]
    assert req.url.path == "/v1/assistant/person" and req.url.params["q"] == "Bhavana"
    ctx = verify_internal_context(req.headers["X-Internal-Context"], verify_key=SECRET,
                                  algorithms=("HS256",))
    assert ctx.email == "admin@evamfinance.com" and ctx.path == "/v1/assistant/person"
    assert ctx.method == "GET" and req.headers["X-API-Key"] == "svc-chitti"
    # Sarvam got both auth headers, the tools, and a tool result without ids.
    assert sarvam.headers[0]["api-subscription-key"] == "k" * 36
    assert {t["function"]["name"] for t in sarvam.bodies[0]["tools"]} >= {
        "company_status", "person_workload", "portfolio", "search_notes"}
    tool_msg = sarvam.bodies[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and "6f1c9b8e" not in tool_msg["content"]
    assert "Sunrise Agro" in tool_msg["content"]
    meta = chunks[-1]["chitti"]
    assert meta["outcome"] == "ANSWERED"
    assert meta["evidence"][0]["label"].startswith("Register · Bhavana Rao")
    assert meta["tables"][0]["rows"][0]["values"][:3] == ["Sunrise Agro", "Lending", "Diligence"]
    assert meta["usage"]["cached_tokens"] == 256


async def test_exhausted_sarvam_credit_is_named_not_disguised():
    sarvam = FakeSarvam(402)
    text, chunks = await collect(agent(sarvam, FakeRegister()), "what's stuck?")
    assert "Sarvam credit is exhausted" in text
    assert chunks[-1]["chitti"]["outcome"] == "FAILED"


async def test_model_failure_after_the_reads_returns_the_facts_plainly():
    sarvam = FakeSarvam(tool_call_turn("person_workload", {"person": "Bhavana"}), 503, 503)
    text, chunks = await collect(agent(sarvam, FakeRegister()), "what is bhavana handling?")
    assert "The summary could not be written" in text
    assert "Sunrise Agro — Lending at Diligence, 41 days" in text
    assert chunks[-1]["chitti"]["outcome"] == "FACTS_ONLY"


async def test_a_preamble_before_tool_calls_is_never_shown():
    preamble = sse({"choices": [{"index": 0, "delta": {"content": "Let me check that."}}]})
    calls = tool_call_turn("portfolio", {})
    # One turn that says something and then asks for a tool.
    mixed = preamble.replace(b"data: [DONE]\n\n", b"") + calls
    sarvam = FakeSarvam(mixed, text_turn("Three lines are stuck."))
    text, _ = await collect(agent(sarvam, FakeRegister({"stuck": [], "live_lines": 3})), "what's stuck?")
    assert text == "Three lines are stuck."


async def test_a_refused_read_reaches_the_model_as_access_denied():
    sarvam = FakeSarvam(tool_call_turn("person_workload", {"person": "Bhavana"}),
                        text_turn("Your role can't look up colleagues."))
    register = FakeRegister({"detail": "Your role cannot look up colleagues."}, status=403)
    text, chunks = await collect(agent(sarvam, register), "what is bhavana handling?")
    tool_msg = json.loads(sarvam.bodies[1]["messages"][-1]["content"])
    assert tool_msg["error"] == "access_denied"
    assert "not read (access_denied)" in chunks[-1]["chitti"]["evidence"][0]["label"]


async def test_follow_up_reuses_the_read_for_the_same_caller():
    register = FakeRegister()
    a = agent(FakeSarvam(tool_call_turn("person_workload", {"person": "Bhavana"}), text_turn("Two lines."),
                         tool_call_turn("person_workload", {"person": "Bhavana"}), text_turn("One waits.")),
              register)
    await collect(a, "what is bhavana handling?")
    await collect(a, "and what is waiting on her?",
                  history=[{"role": "user", "content": "what is bhavana handling?"},
                           {"role": "assistant", "content": "Two lines."}])
    assert len(register.requests) == 1


class StrictSarvam(FakeSarvam):
    """Refuses, as Sarvam does (HTTP 400), tool messages in a call that declares no tools."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if not body.get("tools") and any(m["role"] == "tool" for m in body["messages"]):
            self.bodies.append(body)
            return httpx.Response(400, json={"error": {
                "message": "Tool messages found but no tools provided."}})
        return super().__call__(request)


async def test_history_keeps_the_conversation_and_the_last_step_may_not_call_tools():
    sarvam = StrictSarvam(*[tool_call_turn("find", {"query": "zeon"})] * 3, text_turn("Done."))
    a = agent(sarvam, FakeRegister({"companies": []}), agent_max_steps=4)
    text, _ = await collect(a, "and zeon?", history=[{"role": "user", "content": "hi"},
                                                     {"role": "assistant", "content": "Hello"}])
    assert text == "Done."
    assert [m["role"] for m in sarvam.bodies[0]["messages"]] == ["system", "user", "assistant", "user"]
    # Tools stay declared (or Sarvam refuses the tool messages) but cannot be called.
    assert sarvam.bodies[-1]["tools"] and sarvam.bodies[-1]["tool_choice"] == "none"
    assert sarvam.bodies[0]["tool_choice"] == "auto"


async def test_tool_calls_on_the_last_step_fall_back_to_the_facts():
    sarvam = FakeSarvam(*[tool_call_turn("person_workload", {"person": "bhavana"})] * 2)
    a = agent(sarvam, FakeRegister(), agent_max_steps=2)
    text, _ = await collect(a, "what is bhavana handling?")
    assert "kept asking for more reads" in text
    assert "Sunrise Agro" in text  # the facts already read are still shown


async def test_non_streamed_turn_returns_the_whole_answer():
    sarvam = FakeSarvam(text_turn("Hello — ask me about any company or colleague."))
    content, meta = await complete_turn(agent(sarvam, FakeRegister()),
                                        [{"role": "user", "content": "hi"}], CALLER,
                                        request_id="r", timeout_s=10)
    assert content.startswith("Hello") and meta["outcome"] == "ANSWERED"


def test_compaction_drops_ids_and_empties_and_says_what_it_clipped():
    out = compact({"entity_id": "x", "name": "A", "empty": [], "rows": list(range(50))}, list_cap=5)
    assert out == {"name": "A", "rows": [0, 1, 2, 3, 4, "… 45 more not shown"]}
    assert len(fit({"rows": ["y" * 500] * 400}, 3000)) <= 3100


def test_agent_settings_refuse_to_start_without_their_keys():
    with pytest.raises(ValueError, match="CHITTI_AGENT_API_KEY"):
        Settings(agent_enabled=True, register_api_key="x", internal_signing_secret=SECRET)


async def test_chat_route_is_served_by_the_agent_when_enabled(monkeypatch):
    from app.config import get_settings
    from app.main import create_app

    for k, v in {"CHITTI_AGENT_ENABLED": "true", "CHITTI_AGENT_API_KEY": "k" * 36,
                 "CHITTI_REGISTER_API_KEY": "svc", "CHITTI_INTERNAL_SIGNING_SECRET": SECRET,
                 "CHITTI_REQUIRE_DELEGATION": "false", "CHITTI_DEBUG_USER_EMAIL": "dev@evamfinance.com",
                 "CHITTI_DEBUG_USER_ROLES": "Admin"}.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    app = create_app()
    sarvam = FakeSarvam(text_turn("Hello."))
    async with app.router.lifespan_context(app):
        app.state.agent = agent(sarvam, FakeRegister())
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/v1/chat/completions", headers={"Authorization": "Bearer test-client-key"},
                             json={"model": "prism-chitti", "stream": True,
                                   "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert '"content":"Hello."' in r.text and r.text.rstrip().endswith("data: [DONE]")


async def test_fallback_says_nothing_matched_instead_of_inventing_zeros():
    sarvam = FakeSarvam(tool_call_turn("person_workload", {"person": "Bhavna"}), 503, 503)
    text, chunks = await collect(agent(sarvam, FakeRegister({"found": False, "query": "Bhavna"})),
                                 "what is bhavna handling?")
    assert "Nothing in PRISM matches “Bhavna”" in text
    assert "0 live line" not in text and "None" not in text


async def test_fallback_names_hidden_sections_and_notes():
    body = dict(WORKLOAD, restricted=["lending"], notes=["lines are matched by name only"])
    sarvam = FakeSarvam(tool_call_turn("person_workload", {"person": "Bhavana"}), 402)
    text, _ = await collect(agent(sarvam, FakeRegister(body)), "what is bhavana handling?")
    assert "Hidden from your role: lending" in text and "matched by name only" in text


async def test_malformed_tool_arguments_are_not_run_as_an_empty_read():
    broken = sse({"choices": [{"index": 0, "delta": {"tool_calls": [
        {"index": 0, "id": "call-1", "type": "function",
         "function": {"name": "portfolio", "arguments": '{"owner": "Bhav'}}]}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
    register = FakeRegister()
    sarvam = FakeSarvam(broken, text_turn("Could you say that again?"))
    await collect(agent(sarvam, register), "what is stuck with bhavana?")
    assert register.requests == []
    assert json.loads(sarvam.bodies[1]["messages"][-1]["content"])["error"] == "bad_arguments"


async def test_an_answer_cut_at_the_length_limit_is_not_reported_complete():
    cut = sse({"choices": [{"index": 0, "delta": {"content": "Bhavana has 26 lines: Sunrise"}}]},
              {"choices": [{"index": 0, "delta": {}, "finish_reason": "length"}]})
    text, chunks = await collect(agent(FakeSarvam(cut), FakeRegister()), "what is bhavana handling?")
    assert chunks[-1]["chitti"]["outcome"] == "PARTIAL"
    assert "cut short" in text


def test_reply_language_is_decided_from_the_question_not_left_to_the_model():
    from app.agent.loop import reply_language

    assert reply_language("What is on my plate this week?") == "English"
    # A name is not a language.
    assert reply_language("What's happening with Bhavna?") == "English"
    assert reply_language("Shubh ke paas kya kya chal raha hai?").startswith("Hinglish")
    assert reply_language("भावना के पास क्या है?").startswith("Hindi")
    assert reply_language("பவானா என்ன செய்கிறார்?").startswith("Tamil")


async def test_the_system_prompt_states_the_reply_language():
    sarvam = FakeSarvam(text_turn("You have nothing pending."))
    a = agent(sarvam, FakeRegister())
    await collect(a, "What is on my plate this week?",
                  history=[{"role": "user", "content": "Shubh ke paas kya chal raha hai?"},
                           {"role": "assistant", "content": "Shubh ke paas 3 lines hain."}])
    # The latest question decides, not an earlier one in the conversation.
    assert sarvam.bodies[0]["messages"][0]["content"].endswith("Reply language for this turn: English.")


async def test_the_prompt_head_is_the_same_for_every_asker_so_sarvam_can_cache_it():
    from app.agent.loop import SYSTEM_PROMPT

    # Only the closing lines change per turn: date, asker, language.
    head = SYSTEM_PROMPT.split("Today is {today}")[0]
    assert "{" not in head.replace("{{", "") and len(head) > 0.9 * len(SYSTEM_PROMPT)
    sarvam = FakeSarvam(text_turn("You have nothing pending."))
    await collect(agent(sarvam, FakeRegister()), "What is on my plate this week?")
    assert sarvam.bodies[0]["messages"][0]["content"].startswith(head)


async def test_a_turn_reports_its_rupee_cost_and_reasoning_tokens():
    reasoning_turn = sse({"choices": [{"index": 0, "delta": {"content": "Nothing pending."}}]},
                         {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                          "usage": {"prompt_tokens": 2000, "completion_tokens": 1000,
                                    "total_tokens": 3000,
                                    "prompt_tokens_details": {"cached_tokens": 1000},
                                    "completion_tokens_details": {"reasoning_tokens": 700}}})
    sarvam = FakeSarvam(tool_call_turn("person_workload", {"person": "me"}), reasoning_turn)
    _, chunks = await collect(agent(sarvam, FakeRegister()), "What is on my plate?")
    usage = chunks[-1]["chitti"]["usage"]
    # sarvam-105b, ₹ per 1M: 10 in, 0.25 cached in, 25 out (reasoning billed as output).
    want = (400 * 10 + 20 * 25 + 1000 * 10 + 1000 * 0.25 + 1000 * 25) / 1e6
    assert abs(usage["inr"] - want) < 1e-3 and usage["reasoning_tokens"] == 700


async def test_a_model_off_the_price_list_is_unpriced_not_free():
    sarvam = FakeSarvam(text_turn("ok"))
    s = settings()
    a = Agent(s, SarvamChat(base_url="https://sarvam.test/v1", api_key="k" * 36, model="new-model-x",
                            transport=httpx.MockTransport(sarvam)),
              RegisterTools(s, transport=httpx.MockTransport(FakeRegister())))
    _, chunks = await collect(a, "hi")
    assert chunks[-1]["chitti"]["usage"]["inr"] is None


async def test_reasoning_none_is_sent_as_null_which_sarvam_accepts():
    sarvam = FakeSarvam(text_turn("ok"))
    s = settings()
    a = Agent(s, SarvamChat(base_url="https://sarvam.test/v1", api_key="k" * 36, model="sarvam-105b",
                            reasoning_effort="none", transport=httpx.MockTransport(sarvam)),
              RegisterTools(s, transport=httpx.MockTransport(FakeRegister())))
    await collect(a, "hi")
    assert "reasoning_effort" in sarvam.bodies[0] and sarvam.bodies[0]["reasoning_effort"] is None
