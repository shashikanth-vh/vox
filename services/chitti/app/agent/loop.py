"""The agent loop: decide → read (in parallel, as the caller) → write, streamed.

Typical turn: one Sarvam call picks the tools (~0.3 s), the Register reads run together,
a second call writes the answer and its first words reach the user within a second of
the facts arriving. Follow-ups can chain (find → company_status) up to ``max_steps``.

Honesty rules (CLAUDE.md "no placeholder output that looks real"):
* every fact comes from a tool result; the prompt forbids anything else;
* when Sarvam fails AFTER the facts were read, the user gets those facts rendered
  plainly, headed by why the summary is missing — never a made-up summary;
* when it fails before, the reason is named (credit exhausted, key refused, timeout).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from evam_backend_core.logging import get_logger
from evam_backend_core.sarvam_cost import chat_cost, tokens_of

from app.agent.ground import note as ground_note
from app.agent.ground import unsupported
from app.agent.llm import ModelError, SarvamChat, Turn
from app.agent.shape import follow_ups, hard_question, hard_results, shape
from app.agent.tools import TOOLS, RegisterTools, ToolOutcome, evidence_label, fit, progress_text, tables_for
from app.config import Settings
from app.identity import CallerIdentity

log = get_logger("chitti.agent")
_IST = timezone(timedelta(hours=5, minutes=30))
_OUT_OF_TIME = "\n\n_I ran out of time on this one — try a narrower question._"
_UUID = re.compile(r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b")

# Everything that changes per turn (date, asker, language) is at the END: Sarvam caches a
# prompt by its exact prefix, so a stable head is billed at the cached rate (2.5% of the
# input price on sarvam-105b) for every user, every day — not just for one asker's follow-ups.
SYSTEM_PROMPT = """You are Chitti, the assistant inside PRISM — Evam Finance's climate-finance \
operating system. You answer the desk's questions about companies, colleagues and the book \
from PRISM's Register, through your tools. Think of yourself as a sharp chief-of-staff who has \
the whole Register open: fast, exact, plain-spoken.

How PRISM is organised
- A company (client) has deals; each deal carries product lines: Lending (our own loans), \
Platform deals (syndication — arranging lenders), Asset monetisation (AM). Leads come before deals.
- Lending stages: Data Awaited → Diligence → Note Circulated → Sanctioned → CP/CS Completed → \
Ready for Disbursement → Disbursed. Platform deals: Deal Sourced → Docs Pending → IM in Prep → \
IM Circulated → Queries Received → IP Received → Sanctioned → Disbursed. AM: Teaser Prepared → \
Teaser Shared → In Discussion → NBO Received → BO Received → SPA / Documentation → Closed.
- "Pending with" says whose court the ball is in (Client, Credit, Lender…). RM owns the \
relationship; the analyst does the work.
- After disbursement: tranches, CP/CS conditions, covenants, early-warning (EWS) cases and, \
when servicing is on, the loan account with its repayments.

Rules
1. Every fact must come from a tool result in this conversation. Never guess, never fill gaps \
from general knowledge. If something is not in the results, say it is not recorded in PRISM.
2. Call tools first, in parallel when the question needs several (e.g. two companies). Use \
"me" as the person when the asker means themselves.
3. If a tool says "ambiguous", list the candidates briefly and ask which one — do not pick. \
If it says "found": false, say so and suggest checking the spelling. A bare name that could \
be a colleague or a company ("what's happening with Bhavna?") goes to find first; if a \
company result says "looks_like_person", or find gives a "likely_person", answer about \
that colleague (mention the look-alike company in one line at the end).
4. If a result lists "restricted" sections, say plainly that the asker's role cannot see them. \
If a tool returned access_denied, say the asker's role cannot see that.
5. Lead with the answer in one sentence, then the detail. Use short markdown: bold labels, \
bullets; a table only when comparing several rows. Money in ₹ Cr. Dates like 24 Dec 2026. \
Say "41 days in Diligence", not two dates.
6. For a company, cover in this order (skip empty parts): Handled by · Where it stands · \
Done lately · Pending / waiting on whom · Next dates · Flags (EWS, overdue, covenants due).
7. For a person: one line on the size of their book — product lines (Lending, Platform, \
AM; the count the desk workload uses) and, separately, deals and leads — then live lines grouped by product \
(longest-waiting first), what is waiting on them, what they did lately. If matched_names \
shows different spellings, mention them in one short line at the end.
8. For money lent ("we gave money to X"): what was sanctioned and disbursed (amount, date, \
tranches), then how it is behaving. If loan_book.servicing is "off", say repayments are not \
tracked in PRISM yet — never imply there were none.
9. Never show internal ids, field names with underscores, JSON or tool names. Speak the desk's words.
9a. If a result carries "notes", "capped" or "not_narrowed", say so in one short line (e.g. \
"assignments could not be read, so lines were matched by name", "only part of the book was \
read", "early warnings are for the whole desk, not just Bhavana"). If an answer was cut short, say so.
9b. A long list (more than about 12 rows): give the count and the split by product or \
stage, then the 10 that matter most (longest-waiting or largest), then "and N more". The \
screen shows the full table under your answer.
10. Write the whole answer in the reply language given at the end of these instructions, \
keeping company and people names and numbers as written.
11. Be brief. No preamble ("Let me check…"), no closing offers. If the question is not about \
PRISM, answer in one line and say what you can help with.
12. A result's "headline" is exact: use its counts with the labels it gives them (product \
lines, deals, leads are different things). "not recorded" means PRISM holds no value — say \
"not recorded"; never name who holds the ball, an owner, a number or a date yourself.

Examples (made-up names; the shape to follow, not facts)
Q: What is Asha handling?
A: **Asha Rao** carries **6 product lines** (Lending 4, Platform deal 2) worth ₹38 Cr, plus 3 \
deals and 11 leads; 2 items are waiting on her.
- **Suryodaya Solar** — Lending, Diligence, 64 days, pending with **Client**
- **Nilgiri Cold Chain** — Platform deal, IM Circulated, 51 days, pending with: not recorded
- … (longest-waiting first)
Waiting on her: overdue follow-up with **Kaveri Biofuels** (due 12 Dec).

Q: Status of Suryodaya?
A: **Suryodaya Solar Pvt Ltd** is 64 days in **Diligence** on a ₹5 Cr loan, waiting on the client.
**Handled by:** Asha Rao (analyst), Vikram Shah (RM)
**Pending:** audited FY26 financials from the client
**Next:** credit note once the financials arrive. No early warnings.

Q: What's happening with Kaveri? (the lookup found two companies)
A: Two companies match “Kaveri”: **Kaveri Biofuels** (Mysuru) and **Kaveri Agro Foods** (Erode). Which one?

Today is {today} (India). The person asking is {asker} ({roles}).{memory}
Reply language for this turn: {language}."""


def _now_ist() -> datetime:
    return datetime.now(_IST)


# Left to "the user's language", sarvam-105b answered half of the English questions
# "What is on my plate this week?" in Hindi. So the language is decided here, from the
# question's own script and words, and stated to the model.
_SCRIPTS = [(0x0900, 0x097F, "Hindi (or Marathi, as written), in Devanagari script"),
            (0x0980, 0x09FF, "Bengali, in Bengali script"), (0x0A00, 0x0A7F, "Punjabi, in Gurmukhi script"),
            (0x0A80, 0x0AFF, "Gujarati, in Gujarati script"), (0x0B00, 0x0B7F, "Odia, in Odia script"),
            (0x0B80, 0x0BFF, "Tamil, in Tamil script"), (0x0C00, 0x0C7F, "Telugu, in Telugu script"),
            (0x0C80, 0x0CFF, "Kannada, in Kannada script"),
            (0x0D00, 0x0D7F, "Malayalam, in Malayalam script")]
# Roman-script Hindi ("Shubh ke paas kya chal raha hai?"): common words English never uses.
_HINGLISH = frozenset("""hai hain kya kaun kaise kahan kab kitna kitne kitni ke ka ki ko se mein \
paas raha rahi rahe nahi nahin bhi aur hua hui huye batao bata chal karo wala wali abhi sab \
kuch mera meri mere aap tum yeh woh kis kisne kisko diya liya gaya gayi hoga thi tha""".split())


def reply_language(question: str) -> str:
    """The language the answer must be in, judged from the question's script and words —
    never from the names in it ("What's happening with Bhavna?" is English)."""
    counts: dict[str, int] = {}
    for ch in question:
        o = ord(ch)
        for lo, hi, name in _SCRIPTS:
            if lo <= o <= hi:
                counts[name] = counts.get(name, 0) + 1
    if counts:
        return max(counts, key=lambda k: counts[k])
    words = re.findall(r"[a-z]+", question.lower())
    if sum(1 for w in words if w in _HINGLISH) >= 2:
        return "Hinglish (Hindi in Roman script, as the user wrote)"
    return "English"


def _history(messages: list[dict[str, Any]], keep: int) -> list[dict[str, Any]]:
    """The user's conversation, oldest first: user/assistant text only, last ``keep``."""
    out = []
    for m in messages:
        role = m.get("role")
        content = m.get("content")
        if role not in ("user", "assistant"):
            continue
        if isinstance(content, list):
            content = " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        if not isinstance(content, str) or not content.strip():
            continue
        out.append({"role": role, "content": content[:6000]})
    out = out[-keep:]
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


# ---- the facts, plainly, for when the model cannot write ---------------------------
def facts_markdown(outcomes: list[ToolOutcome]) -> str:
    parts: list[str] = []
    for o in outcomes:
        r = o.result if isinstance(o.result, dict) else {}
        if not o.ok:
            parts.append(f"- Could not read {o.name.replace('_', ' ')}: {r.get('detail') or r.get('error')}")
            continue
        if r.get("ambiguous"):
            names = [c.get("name") for c in r.get("candidates", [])]
            parts.append("Several matches: " + ", ".join(n for n in names if n))
            continue
        unresolved = r.get("owner_unresolved") or r.get("company_unresolved") or r.get("person_unresolved")
        if r.get("found") is False or unresolved:
            asked = unresolved or o.args.get("company") or o.args.get("person") or o.args.get("query")
            parts.append(f"- Nothing in PRISM matches “{asked}”.")
            continue
        if o.name == "person_workload":
            p = r.get("person", {})
            s = r.get("summary", {})
            parts.append(f"**{p.get('name')}** — {s.get('live', 0)} live line(s), "
                         f"₹{s.get('live_amount_cr', 0):g} Cr; "
                         f"{s.get('waiting_on_them', 0)} waiting on them.")
            for ln in r.get("live", [])[:25]:
                days = f", {ln['days_in_stage']} days" if ln.get("days_in_stage") is not None else ""
                amt = f", ₹{ln['amount_cr']:g} Cr" if ln.get("amount_cr") else ""
                parts.append(f"- {ln.get('company')} — {ln.get('kind')} at {ln.get('stage')}{days}{amt}"
                             f" ({ln.get('role')})")
            for w in r.get("waiting_on_them", [])[:10]:
                parts.append(f"- Waiting: {w.get('what')} — {w.get('company') or ''} "
                             f"{w.get('detail') or ''}".rstrip())
        elif o.name == "company_status":
            a = r.get("anchor", {})
            parts.append(f"**{a.get('name')}** — {r.get('brief') or ''}")
            owners = r.get("owners") or []
            if owners:
                parts.append("- Handled by: " + ", ".join(owners))
            for ln in r.get("lending", []):
                parts.append(f"- Lending ₹{ln.get('amount_cr') or 0:g} Cr at {ln.get('stage')}"
                             f"{', pending with ' + ln['pending_with'] if ln.get('pending_with') else ''}")
            for ln in r.get("syndication", []):
                parts.append(f"- Platform deal ₹{ln.get('amount_cr') or 0:g} Cr at {ln.get('status')}")
        elif o.name == "portfolio":
            parts.append(f"**Desk** — {r.get('live_lines', 0)} live lines; {r.get('stuck_total', 0)} stuck; "
                         f"{(r.get('early_warnings') or {}).get('open', 0)} open early warnings.")
            for s in r.get("stuck", [])[:15]:
                parts.append(f"- {s.get('company')} — {s.get('kind')} at {s.get('stage')}, "
                             f"{s.get('days_in_stage')} days")
        elif o.name == "search_notes":
            for h in r.get("hits", [])[:10]:
                parts.append(f"- {h.get('company')} ({h.get('source')}, {str(h.get('on') or '')[:10]}): "
                             f"{h.get('snippet')}")
        elif o.name == "recent_activity":
            for i in r.get("items", [])[:20]:
                parts.append(f"- {str(i.get('at') or '')[:10]} {i.get('who')}: {i.get('what')}")
        elif o.name == "find":
            for c in (r.get("companies") or [])[:6]:
                parts.append(f"- Company: {c.get('name')}")
            for c in (r.get("people") or [])[:6]:
                parts.append(f"- Person: {c.get('name')} ({c.get('role')})")
        if r.get("restricted"):
            parts.append("- Hidden from your role: " + ", ".join(map(str, r["restricted"])))
        for n in r.get("notes") or []:
            parts.append(f"- Note: {n}")
        if r.get("capped"):
            parts.append("- Only part of the data was read for: " + ", ".join(map(str, r["capped"])))
    return "\n".join(parts) or "Nothing was found."


def _effort(value: str) -> str | None:
    """A setting as the client's per-call override: blank → the client's own."""
    return None if not value else "" if value == "default" else value


class Agent:
    def __init__(self, settings: Settings, llm: SarvamChat, tools: RegisterTools) -> None:
        self.settings = settings
        self.llm = llm
        self.tools = tools
        # Who and what each conversation has already pinned down, so "those" and "her"
        # in a follow-up need no working out. Keyed by caller + the conversation's first
        # question (ATLAS sends the whole conversation each turn, with no id).
        self._resolved: OrderedDict[str, tuple[float, list[str], list[Any]]] = OrderedDict()

    @staticmethod
    def _conversation_key(identity: CallerIdentity, history: list[dict[str, Any]]) -> str:
        first = next((m["content"] for m in history if m["role"] == "user"), "")
        return hashlib.sha256(json.dumps([identity.tenant, identity.email, first]).encode()).hexdigest()

    def _remembered(self, key: str) -> list[str]:
        hit = self._resolved.get(key)
        if hit is None or time.monotonic() - hit[0] > 1800:
            return []
        return hit[1]

    def _last_facts(self, key: str) -> list[Any]:
        """What the conversation's last reads returned: a follow-up answered without new
        reads is still checked against them."""
        hit = self._resolved.get(key)
        if hit is None or time.monotonic() - hit[0] > 1800:
            return []
        return hit[2]

    def _remember(self, key: str, outcomes: list[ToolOutcome]) -> None:
        names = list(self._remembered(key))
        facts = [o.result for o in outcomes if o.ok] or self._last_facts(key)
        for o in outcomes:
            r = o.result if (o.ok and isinstance(o.result, dict)) else {}
            label = None
            if o.name == "person_workload" and r.get("person"):
                label = f"colleague {r['person'].get('name')}"
            elif o.name == "company_status" and r.get("anchor"):
                label = f"company {r['anchor'].get('name')}"
            if label and label not in names:
                names.append(label)
        self._resolved[key] = (time.monotonic(), names[-6:], facts)
        self._resolved.move_to_end(key)
        while len(self._resolved) > 256:
            self._resolved.popitem(last=False)

    async def aclose(self) -> None:
        await self.llm.aclose()
        await self.tools.aclose()

    def _system(self, identity: CallerIdentity, question: str = "",
                remembered: list[str] | None = None) -> dict[str, str]:
        memory = ("\nAlready identified in this conversation (words like \"her\", \"those\", "
                  "\"that company\" refer to these): " + "; ".join(remembered) + ".") if remembered else ""
        return {"role": "system", "content": SYSTEM_PROMPT.format(
            today=_now_ist().strftime("%A %d %b %Y"),
            asker=identity.email, roles=", ".join(identity.roles) or "no role",
            language=reply_language(question), memory=memory)}

    async def run(self, messages: list[dict[str, Any]], identity: CallerIdentity, request_id: str,
                  emit: Callable[[dict[str, Any]], Awaitable[None]],
                  outcomes: list[ToolOutcome] | None = None) -> dict[str, Any]:
        """Drive one turn. ``emit`` receives {"type": "status"|"text", ...} as they happen.
        ``outcomes`` (the caller's list) collects every read, so a timeout can still show
        what was read. Returns the metadata for the closing chunk."""
        started = time.perf_counter()
        history = _history(messages, self.settings.agent_history_messages)
        question = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
        conversation = self._conversation_key(identity, history)
        system = self._system(identity, question, self._remembered(conversation))
        convo: list[dict[str, Any]] = [system, *history]
        hard_q = hard_question(question, has_history=len(history) > 1)
        base_effort = _effort(self.settings.agent_reasoning_effort)
        hard_effort = _effort(self.settings.agent_hard_reasoning_effort)
        efforts: list[str] = []
        grounding: dict[str, Any] | None = None
        outcomes = outcomes if outcomes is not None else []
        usage: dict[str, Any] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
                                 "cached_tokens": 0, "reasoning_tokens": 0, "inr": 0.0}
        priced = True
        llm_ms = 0.0
        tool_ms = 0.0
        steps = 0
        outcome = "ANSWERED"
        failure: str | None = None
        wrote = False

        # Text is held back until we know the call is an answer, not a preamble to tool
        # calls ("Let me check…"): released once it is long enough or the call ends.
        held: list[str] = []
        released = False

        async def on_text(text: str) -> None:
            nonlocal released, wrote
            clean = _UUID.sub("", text)
            if released:
                wrote = True
                await emit({"type": "text", "text": clean})
                return
            held.append(clean)
            if sum(len(h) for h in held) >= 160:
                released = True
                wrote = True
                await emit({"type": "text", "text": "".join(held)})
                held.clear()

        for step in range(self.settings.agent_max_steps):
            steps = step + 1
            last = step == self.settings.agent_max_steps - 1
            held.clear()
            released = False
            # Reasoning only where it earns its cost: a hard question, or results that
            # need judgement (several matches, a name that was someone else's…).
            hard = hard_effort is not None and (hard_q or (step > 0 and hard_results(outcomes)))
            effort = hard_effort if hard else base_effort
            efforts.append("hard" if hard else "base")
            try:
                # The last step must write: tools stay declared (Sarvam refuses tool
                # messages without them) but calling one is not allowed.
                turn: Turn = await self.llm.stream(convo, TOOLS, on_text,
                                                   tool_choice="none" if last else "auto",
                                                   reasoning_effort=effort)
            except ModelError as exc:
                failure = exc.reason
                break
            llm_ms += turn.elapsed_ms
            for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                usage[k] += int(turn.usage.get(k) or 0)
            used = tokens_of(turn.usage)
            usage["cached_tokens"] += used.cached
            usage["reasoning_tokens"] += used.reasoning
            cost = chat_cost(self.llm.model, used)
            if cost["inr"] is None:
                priced = False
            else:
                usage["inr"] += cost["inr"]
            if turn.tool_calls and last:
                held.clear()
                failure = "Sarvam kept asking for more reads instead of answering."
                break
            if turn.tool_calls:
                held.clear()  # a preamble before tool calls is never shown
                convo.append({"role": "assistant", "content": turn.content or "",
                              "tool_calls": [{"id": c.id, "type": "function",
                                              "function": {"name": c.name, "arguments": c.arguments or "{}"}}
                                             for c in turn.tool_calls]})
                good = [c for c in turn.tool_calls if c.args() is not None]
                for c in good:
                    await emit({"type": "status", "text": progress_text(c.name, c.args() or {})})
                t0 = time.perf_counter()
                ran = await self.tools.run_many([(c.name, c.args() or {}) for c in good],
                                                identity, request_id)
                tool_ms += (time.perf_counter() - t0) * 1000
                outcomes.extend(ran)
                by_id = {c.id: res for c, res in zip(good, ran, strict=True)}
                results = [by_id.get(c.id) or ToolOutcome(c.name, {}, False, {
                    "error": "bad_arguments",
                    "detail": "The arguments were not valid JSON; call the tool again."}, 0.0)
                    for c in turn.tool_calls]
                for c, res in zip(turn.tool_calls, results, strict=True):
                    convo.append({"role": "tool", "tool_call_id": c.id,
                                  "content": fit(shape(res.name, res.result),
                                                 self.settings.agent_tool_result_chars)})
                if self.settings.agent_auto_follow:
                    tool_ms += await self._follow(ran, outcomes, convo, identity, request_id, emit, step)
                await emit({"type": "status", "text": "Writing the answer…"})
                continue
            if held:
                wrote = True
                await emit({"type": "text", "text": "".join(held)})
                held.clear()
            if not turn.content.strip():
                failure = "Sarvam returned an empty answer."
            elif turn.finish_reason == "length":
                failure = "the answer reached the length limit."
            elif self.settings.agent_grounding and (
                    facts := [o.result for o in outcomes if o.ok] or self._last_facts(conversation)):
                flags = unsupported(turn.content, facts, question, system["content"])
                grounding = {"unsupported": flags}
                if flags:
                    await emit({"type": "text", "text": ground_note(flags)})
            break

        if failure is not None and not wrote:
            if outcomes:
                outcome = "FACTS_ONLY"
                await emit({"type": "text", "text":
                            f"_The summary could not be written ({failure}) Here is what PRISM holds:_\n\n"
                            + facts_markdown(outcomes)})
            else:
                outcome = "FAILED"
                await emit({"type": "text",
                            "text": f"I couldn't answer that: {failure} Please try again shortly."})
        elif failure is not None:
            outcome = "PARTIAL"
            await emit({"type": "text", "text": f"\n\n_(The answer was cut short: {failure})_"})

        # A model off the price list is reported as unpriced, never as free.
        usage["inr"] = round(usage["inr"], 4) if priced else None
        self._remember(conversation, outcomes)
        total_ms = (time.perf_counter() - started) * 1000
        log.info("agent_turn", extra={
            "request_id": request_id, "caller": identity.email, "model": self.llm.model,
            "outcome": outcome, "steps": steps, "tools": [o.name for o in outcomes],
            "tools_failed": [o.name for o in outcomes if not o.ok],
            "tools_cached": sum(1 for o in outcomes if o.cached),
            "llm_ms": round(llm_ms), "tool_ms": round(tool_ms), "total_ms": round(total_ms),
            "efforts": efforts, "unsupported": len((grounding or {}).get("unsupported") or []),
            **usage, "failure": failure})
        evidence = [{"reference": f"R{i + 1}", "label": evidence_label(o)} for i, o in enumerate(outcomes)]
        return {"request_id": request_id, "outcome": outcome,
                "completeness": "COMPLETE" if outcome == "ANSWERED" else outcome,
                "evidence": evidence, "tables": tables_for(outcomes),
                "timing_ms": {"total": round(total_ms), "model": round(llm_ms), "register": round(tool_ms)},
                "usage": usage, "efforts": efforts, "grounding": grounding}

    async def _follow(self, ran: list[ToolOutcome], outcomes: list[ToolOutcome], convo: list[dict[str, Any]],
                      identity: CallerIdentity, request_id: str,
                      emit: Callable[[dict[str, Any]], Awaitable[None]], step: int) -> float:
        """Run the reads these results plainly call for (shape.follow_ups), as the caller,
        and put them in the conversation as the model's own tool calls would be. Returns
        the time spent."""
        done = {(o.name, json.dumps(o.args, sort_keys=True)) for o in outcomes}
        # A tool that already found its subject this turn is not run again under another
        # spelling of the same name.
        found = {o.name for o in outcomes if o.ok and isinstance(o.result, dict)
                 and o.result.get("found") is not False and not o.result.get("ambiguous")
                 and not o.result.get("looks_like_person")}
        calls: list[tuple[str, dict[str, Any]]] = []
        for o in ran:
            for name, args in follow_ups(o.name, o.args, o.ok, o.result):
                key = (name, json.dumps(args, sort_keys=True))
                if key not in done and name not in found:
                    done.add(key)
                    calls.append((name, args))
        if not calls:
            return 0.0
        for name, args in calls:
            await emit({"type": "status", "text": progress_text(name, args)})
        t0 = time.perf_counter()
        more = await self.tools.run_many(calls, identity, request_id)
        outcomes.extend(more)
        ids = [f"auto_{step}_{i}" for i in range(len(more))]
        convo.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": i, "type": "function", "function": {"name": o.name, "arguments": json.dumps(o.args)}}
            for i, o in zip(ids, more, strict=True)]})
        for i, o in zip(ids, more, strict=True):
            convo.append({"role": "tool", "tool_call_id": i,
                          "content": fit(shape(o.name, o.result), self.settings.agent_tool_result_chars)})
        log.info("agent_follow_up", extra={"request_id": request_id, "tools": [n for n, _ in calls]})
        return (time.perf_counter() - t0) * 1000


# ---- the OpenAI-compatible stream around a turn -------------------------------------
def _sse(value: dict[str, Any]) -> str:
    return f"data: {json.dumps(value, separators=(',', ':'), ensure_ascii=False)}\n\n"


async def stream_turn(agent: Agent, messages: list[dict[str, Any]], identity: CallerIdentity, *,
                      request_id: str, completion_id: str, created: int, model: str,
                      timeout_s: float) -> AsyncIterator[str]:
    """SSE chunks in the shape ATLAS's chat client reads: status events while tools run,
    content deltas as Sarvam writes, and the ``chitti`` metadata (evidence, tables) last."""
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    async def emit(event: dict[str, Any]) -> None:
        await queue.put(event)

    read: list[ToolOutcome] = []

    async def work() -> dict[str, Any]:
        try:
            async with asyncio.timeout(timeout_s):
                return await agent.run(messages, identity, request_id, emit, read)
        except TimeoutError:
            await emit({"type": "text", "text": _OUT_OF_TIME})
            if read:
                await emit({"type": "text", "text": "\n\nWhat PRISM returned before then:\n\n"
                            + facts_markdown(read)})
            return {"request_id": request_id, "outcome": "TIMEOUT", "completeness": "PARTIAL_TIMEOUT",
                    "evidence": [{"reference": f"R{i + 1}", "label": evidence_label(o)}
                                 for i, o in enumerate(read)]}
        except Exception:
            log.exception("agent_turn_failed", extra={"request_id": request_id})
            await emit({"type": "text", "text": f"Chitti hit an internal error. Request id: {request_id}."})
            return {"request_id": request_id, "outcome": "FAILED", "completeness": "FAILED"}
        finally:
            await queue.put(None)

    def chunk(delta: dict[str, Any], **extra: Any) -> str:
        return _sse({"id": completion_id, "object": "chat.completion.chunk", "created": created,
                     "model": model, "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                     **extra})

    task = asyncio.create_task(work())
    try:
        yield chunk({"role": "assistant"})
        while True:
            event = await queue.get()
            if event is None:
                break
            if event["type"] == "status":
                yield chunk({}, event={"type": "status", "data": {"description": event["text"]}})
            else:
                yield chunk({"content": event["text"]})
        meta = await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    usage = meta.get("usage") or {}
    yield _sse({"id": completion_id, "object": "chat.completion.chunk", "created": created, "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": usage.get("prompt_tokens", 0),
                          "completion_tokens": usage.get("completion_tokens", 0),
                          "total_tokens": usage.get("total_tokens", 0)} if usage else None,
                "chitti": meta})
    yield "data: [DONE]\n\n"


async def complete_turn(agent: Agent, messages: list[dict[str, Any]], identity: CallerIdentity, *,
                        request_id: str, timeout_s: float) -> tuple[str, dict[str, Any]]:
    """The non-streamed form: the whole answer and its metadata."""
    parts: list[str] = []

    async def emit(event: dict[str, Any]) -> None:
        if event["type"] == "text":
            parts.append(event["text"])

    try:
        async with asyncio.timeout(timeout_s):
            meta = await agent.run(messages, identity, request_id, emit)
    except TimeoutError:
        parts.append(_OUT_OF_TIME)
        meta = {"request_id": request_id, "outcome": "TIMEOUT", "completeness": "PARTIAL_TIMEOUT"}
    return "".join(parts), meta
