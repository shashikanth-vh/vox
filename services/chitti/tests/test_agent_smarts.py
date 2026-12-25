"""What code decides so a model with reasoning off still answers right: the read a result
calls for, labelled counts, "not recorded" for an empty holder, reasoning only on hard
turns, unsupported claims named under the answer, and who a conversation is about.

Each case comes from the desk test run with reasoning off on cipher-test (24 Dec 2026):
"What's happening with Bhavna?" answered from the name lookup alone, and an invented
"ball with Disbursement" where the Register held no pending-with."""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.agent.ground import unsupported
from app.agent.shape import follow_ups, hard_question, headline, mark_missing, shape
from tests.test_agent import (
    CALLER,
    WORKLOAD,
    FakeSarvam,
    agent,
    collect,
    text_turn,
    tool_call_turn,
)

PERSON = {**WORKLOAD,
          "person": {"name": "Bhavana Rao", "email": "bhavana@example.test", "role": "Deal Analyst"},
          "summary": {"live": 9, "done": 1, "product_lines": 2, "waiting_on_them": 1, "live_amount_cr": 52.0,
                      "by_kind": {"Lending": 1, "Platform deal": 1, "Deal": 1, "Lead": 6}}}
LOOKS_LIKE_PERSON = {"found": False, "query": "Bhavna",
                     "looks_like_person": {"name": "Bhavana Rao", "email": "bhavana@example.test",
                                           "hint": "This reads as a colleague's name."},
                     "candidates": [{"name": "Kaveri Infra (Bhavnagar)", "score": 0.4}]}


class RoutedRegister:
    """Answers each assistant path with its own body."""

    def __init__(self, bodies: dict[str, Any]) -> None:
        self.bodies = bodies
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200, json=self.bodies[request.url.path])


# ---- shaping ------------------------------------------------------------------------
def test_person_headline_labels_every_count():
    head = headline("person_workload", PERSON)
    assert head is not None
    # Amounts per product are added in code, never left to the model to sum.
    assert head.startswith("Bhavana Rao: 2 product lines "
                           "(Lending 1 worth ₹12 Cr, Platform deal 1 worth ₹40 Cr)")
    assert "Separately 1 deals in the funnel and 6 leads" in head and "₹52 Cr live" in head


def test_portfolio_headline_says_what_live_lines_count():
    head = headline("portfolio", {"live_lines": 166, "stuck_total": 135, "filters": {"stuck_days": 45},
                                  "early_warnings": {"open": 3}, "overdue_lead_followups_total": 12})
    assert head is not None
    assert head.startswith("166 live product lines on the desk (Lending, Platform deals, AM")
    assert "leads are not counted" in head


def test_an_empty_holder_reads_not_recorded_only_on_a_line():
    out = mark_missing({"live": [{"stage": "Sanctioned", "pending_with": None, "company": "Wevois"}],
                        "person": {"name": "X", "rm": None}})
    assert out["live"][0]["pending_with"] == "not recorded"
    assert out["person"]["rm"] is None  # not a line: left for compact() to drop
    shaped = shape("person_workload", PERSON)
    assert next(iter(shaped)) == "headline"


# ---- reads code runs itself -----------------------------------------------------------
def test_a_name_that_is_a_colleague_leads_to_their_workload():
    assert follow_ups("company_status", {"company": "Bhavna"}, True, LOOKS_LIKE_PERSON) == [
        ("person_workload", {"person": "bhavana@example.test"})]
    assert follow_ups("find", {"query": "Bhavna"}, True, {
        "companies": [], "people": [], "likely_person": {"name": "Bhavana Rao"}}) == [
        ("person_workload", {"person": "Bhavana Rao"})]


def test_a_lookup_reads_a_company_only_when_it_clearly_leads():
    one = {"companies": [{"name": "Zeon Electric", "score": 0.95}, {"name": "Zeon Solar", "score": 0.5}],
           "people": []}
    assert follow_ups("find", {"query": "Zeon"}, True, one) == [
        ("company_status", {"company": "Zeon Electric"})]
    close = {"companies": [{"name": "Zeon Electric", "score": 0.9}, {"name": "Zeon Solar", "score": 0.85}]}
    assert follow_ups("find", {"query": "Zeon"}, True, close) == []
    person_too = {**one, "people": [{"name": "Zeon Kumar", "score": 0.7}]}
    assert follow_ups("find", {"query": "Zeon"}, True, person_too) == []
    assert follow_ups("find", {"query": "Zeon"}, False, one) == []


async def test_the_loop_reads_the_colleague_when_the_name_was_hers():
    register = RoutedRegister({"/v1/assistant/company": LOOKS_LIKE_PERSON, "/v1/assistant/person": PERSON})
    sarvam = FakeSarvam(tool_call_turn("company_status", {"company": "Bhavna"}),
                        text_turn("**Bhavana Rao** carries 2 product lines."))
    text, chunks = await collect(agent(sarvam, register), "What's happening with Bhavna?")

    person_req = [r for r in register.requests if r.url.path == "/v1/assistant/person"]
    assert len(person_req) == 1 and person_req[0].url.params["q"] == "bhavana@example.test"
    # The writer saw the workload as if it had asked for it, headline first.
    msgs = sarvam.bodies[1]["messages"]
    auto = [m for m in msgs if m["role"] == "assistant" and m.get("tool_calls")
            and m["tool_calls"][0]["id"].startswith("auto_")]
    assert auto and auto[0]["tool_calls"][0]["function"]["name"] == "person_workload"
    assert json.loads(msgs[-1]["content"])["headline"].startswith("Bhavana Rao: 2 product lines")
    progress = [c["event"]["data"]["description"] for c in chunks if "event" in c]
    assert "Looking at what bhavana@example.test is handling…" in progress
    assert chunks[-1]["chitti"]["outcome"] == "ANSWERED"


async def test_follow_ups_can_be_switched_off():
    register = RoutedRegister({"/v1/assistant/company": LOOKS_LIKE_PERSON, "/v1/assistant/person": PERSON})
    sarvam = FakeSarvam(tool_call_turn("company_status", {"company": "Bhavna"}), text_turn("Which Bhavna?"))
    await collect(agent(sarvam, register, agent_auto_follow=False), "What's happening with Bhavna?")
    assert [r.url.path for r in register.requests] == ["/v1/assistant/company"]


# ---- reasoning only on hard turns -------------------------------------------------------
def test_hard_questions():
    assert hard_question("Which of those have been stuck the longest?", has_history=True)
    assert not hard_question("Which of those have been stuck the longest?", has_history=False)
    assert hard_question("Why is Zeon on hold?", has_history=False)
    assert not hard_question("What is Bhavana handling?", has_history=False)


async def test_reasoning_is_paid_for_only_where_the_turn_is_hard():
    register = RoutedRegister({"/v1/assistant/company": LOOKS_LIKE_PERSON, "/v1/assistant/person": PERSON})
    sarvam = FakeSarvam(tool_call_turn("company_status", {"company": "Bhavna"}), text_turn("Bhavana Rao."))
    _, chunks = await collect(agent(sarvam, register, agent_reasoning_effort="none",
                                    agent_hard_reasoning_effort="low"), "What's happening with Bhavna?")
    # Picking the read: off (sent as null). Writing up a name that was someone else's: low.
    assert sarvam.bodies[0]["reasoning_effort"] is None
    assert sarvam.bodies[1]["reasoning_effort"] == "low"
    assert chunks[-1]["chitti"]["efforts"] == ["base", "hard"]


async def test_an_easy_turn_stays_off_and_no_hard_setting_changes_nothing():
    sarvam = FakeSarvam(tool_call_turn("person_workload", {"person": "Bhavana"}), text_turn("Two lines."))
    await collect(agent(sarvam, RoutedRegister({"/v1/assistant/person": PERSON}),
                        agent_reasoning_effort="none", agent_hard_reasoning_effort="low"),
                  "What is Bhavana handling?")
    assert [b["reasoning_effort"] for b in sarvam.bodies] == [None, None]
    plain = FakeSarvam(tool_call_turn("company_status", {"company": "Bhavna"}), text_turn("Bhavana."))
    await collect(agent(plain, RoutedRegister({"/v1/assistant/company": LOOKS_LIKE_PERSON,
                                               "/v1/assistant/person": PERSON})), "Why Bhavna?")
    assert all("reasoning_effort" not in b for b in plain.bodies)


# ---- grounding --------------------------------------------------------------------------
LINES = {"live": [{"company": "Wevois Labs", "kind": "Lending", "stage": "Sanctioned", "days_in_stage": 237,
                   "amount_cr": 2.0, "pending_with": None},
                  {"company": "FarmWAtt Innovations", "kind": "Lending", "stage": "On Hold",
                   "days_in_stage": 157, "amount_cr": 2.0, "pending_with": "Client"},
                  {"company": "JMR clean", "kind": "Platform deal", "stage": "IM in Prep",
                   "days_in_stage": 126, "amount_cr": 20.0, "pending_with": "Credit Committee"}],
         "remarks": "₹75 lakhs available for further disbursement"}


def test_an_invented_ball_holder_and_numbers_are_named():
    answer = ("**Wevois Labs** — 237 days in Sanctioned, "
              "ball with **Disbursement / Ready for Disbursement**. "
              "**Engrow Carbon** — 312 days, ball with **RM**. Total ₹99 Cr.")
    flags = unsupported(answer, [LINES], "Which have been stuck longest?", "instructions")
    assert "“Disbursement / Ready” as who holds the ball" in flags
    assert "“RM” as who holds the ball" in flags
    assert "312 days" in flags and "₹99 Cr" in flags and "“Engrow Carbon”" in flags


def test_supported_claims_pass_quietly():
    answer = ("**Wevois Labs** — Sanctioned, 237 days, pending with: not recorded.\n"
              "**FarmWAtt Innovations** — On Hold, 157 days, pending with **Client**.\n"
              "**JMR clean** — 126 days, waiting on Credit Committee; waiting on her for nothing.\n"
              "Lending ₹4 Cr in all, ₹24 Cr live; ₹75 lakhs still to disburse.\n"
              "**Live lines (sabse lambe stuck):** **Handled by:** Bhavana")
    assert unsupported(answer, [LINES], "What is she handling?", "Handled by") == []


async def test_the_loop_names_unsupported_claims_under_the_answer():
    sarvam = FakeSarvam(tool_call_turn("person_workload", {"person": "Bhavana"}),
                        text_turn("**Sunrise Agro** is 41 days in Diligence, pending with **Disbursement**."))
    text, chunks = await collect(agent(sarvam, RoutedRegister({"/v1/assistant/person": PERSON})),
                                 "What is Bhavana handling?")
    assert text.endswith("_Not found in what PRISM returned for this answer — treat as unverified: "
                         "“Disbursement” as who holds the ball._")
    assert chunks[-1]["chitti"]["grounding"] == {"unsupported": ["“Disbursement” as who holds the ball"]}

    clean = FakeSarvam(tool_call_turn("person_workload", {"person": "Bhavana"}),
                       text_turn("**Sunrise Agro** is 41 days in Diligence, pending with **Client**."))
    text, chunks = await collect(agent(clean, RoutedRegister({"/v1/assistant/person": PERSON})),
                                 "What is Bhavana handling?")
    assert "unverified" not in text and chunks[-1]["chitti"]["grounding"] == {"unsupported": []}


# ---- a conversation remembers who it is about -------------------------------------------
async def test_a_follow_up_knows_who_the_conversation_is_about():
    register = RoutedRegister({"/v1/assistant/person": PERSON})
    sarvam = FakeSarvam(tool_call_turn("person_workload", {"person": "Bhavana"}), text_turn("Two lines."),
                        text_turn("Sunrise Agro."), text_turn("Hello."))
    a = agent(sarvam, register)
    first = "What is Bhavana handling?"
    await collect(a, first)
    await collect(a, "Which of those is oldest?",
                  history=[{"role": "user", "content": first},
                           {"role": "assistant", "content": "Two lines."}])
    assert "Already identified in this conversation" in sarvam.bodies[2]["messages"][0]["content"]
    assert "colleague Bhavana Rao" in sarvam.bodies[2]["messages"][0]["content"]
    # Another conversation starts clean.
    await collect(a, "What is on the desk?")
    assert "Already identified" not in sarvam.bodies[3]["messages"][0]["content"]
    assert CALLER.email == "admin@evamfinance.com"


def test_rounded_amounts_and_label_words_are_not_flagged():
    answer = "**Also** — ₹106 Cr across 3 lines (rounded from the Register's figure); **Note**: none."
    assert unsupported(answer, [{"live_amount_cr": 105.5}], "q", "i") == []
    assert unsupported("₹107 Cr", [{"live_amount_cr": 105.5}], "q", "i") == ["₹107 Cr"]


async def test_a_follow_up_without_new_reads_is_checked_against_the_last_ones():
    register = RoutedRegister({"/v1/assistant/person": PERSON})
    sarvam = FakeSarvam(tool_call_turn("person_workload", {"person": "Bhavana"}), text_turn("Two lines."),
                        text_turn("**Sunrise Agro** has waited 237 days."))
    a = agent(sarvam, register)
    first = "What is Bhavana handling?"
    await collect(a, first)
    text, chunks = await collect(a, "Which of those is oldest?",
                                 history=[{"role": "user", "content": first},
                                          {"role": "assistant", "content": "Two lines."}])
    assert len(register.requests) == 1
    assert chunks[-1]["chitti"]["grounding"] == {"unsupported": ["237 days"]}
    assert "treat as unverified: 237 days" in text


def test_lakhs_match_a_rupee_figure_in_indian_grouping():
    facts = [{"remarks": "interest of ₹6,93,150 received"}]
    assert unsupported("₹6.93 Lakhs received", facts, "q", "i") == []


def test_field_names_and_service_accounts_are_not_shown_to_the_model():
    shaped = shape("person_workload", {**PERSON, "matched_names": ["Bhavana Rao"]})
    assert "matched_names" not in shaped
    kept = shape("person_workload", {**PERSON, "matched_names": ["Bhavana Rao", "Bhavna"]})
    assert kept["matched_names"] == ["Bhavana Rao", "Bhavna"]
    act = shape("recent_activity", {"items": [{"who": "svc_pulse", "what": "added news"},
                                              {"who": "asha@example.test", "what": "moved a line"}]})
    assert [i["who"] for i in act["items"]] == ["PULSE (automated)", "asha@example.test"]


def test_a_rupee_figure_after_rs_dot_and_a_lender_as_holder():
    facts = [{"interactions": [{"summary": "reminder for interest and instalment totaling Rs.693,307"}],
              "lenders": [{"lender_name": "Yes Bank", "status": "Evaluating"}]}]
    answer = "Instalment of ₹6.93 Lakhs due; waiting on Yes Bank and the promoter."
    assert unsupported(answer, facts, "q", "i") == []
    assert unsupported("₹2.5 Cr", [{"amount_cr": 2.5}], "q", "i") == []
    assert unsupported("₹5 Cr", [{"amount_cr": 2.5}], "q", "i") == ["₹5 Cr"]


def test_amounts_cut_short_to_the_digits_written_pass():
    facts = [{"pipeline": [{"amount_cr": 4192.68}, {"amount_cr": 584.51}, {"amount_cr": 0.52},
                           {"amount_cr": 169.0}]}]
    assert unsupported("₹4,192 Cr, ₹584 Cr and ₹0.5 Cr", facts, "q", "i") == []
    assert unsupported("₹170 Cr", facts, "q", "i") == ["₹170 Cr"]
