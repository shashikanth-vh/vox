"""The news desk as an MCP server, for a Grok Bot on a monthly seat.

Grok Bot reaches a "custom connector" (a remote MCP server) from the connector service,
not from the Bot's cloud computer, so a plan without that computer can still use one;
a static header carries the key. A routine (nightly) then works the book through three
tools: the desk's instructions, the next firms, and filing what it found. Nothing is
billed per question — it spends the seat's weekly usage.

The protocol part is deliberately small: Streamable HTTP, stateless, one JSON answer
per POST (no event stream, no session), only ``initialize``, ``ping``, ``tools/list``
and ``tools/call``. The work is the Bot bridge's (``bot`` and the monitor): the same
worklist lease, the same link checks by PULSE, the same filing.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from app.news import analyst as ana
from app.news import bot
from app.news import reading as rd

SERVER = {"name": "prism-news-desk", "version": "1.0"}
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

# What the agent sends back for one firm. Loose on purpose: PULSE cleans every field
# (``bot.accept``) and a missing one becomes a held finding, never a refused report.
_ITEM = {"type": "object", "properties": ana._FOUND_PROPS, "required": ["headline", "url"]}
_CARD = {"type": "object", "properties": ana._CARD_PROPS}
# One firm's report — the same shape whether filed alone or in a batch.
_REPORT = {"type": "object", "properties": {
    "firm": {"type": "string", "description": "The firm's id from get_next_firms."},
    "identity_card": _CARD,
    "items": {"type": "array", "items": _ITEM, "maxItems": bot.MAX_ITEMS},
    "namesakes_seen": {"type": "array", "items": {"type": "string"}},
    "searched": {"type": "array", "items": {"type": "string"}}},
    "required": ["firm", "items"]}
# Firms filed in one call: fewer round trips spend less of the seat's weekly usage.
BATCH_MAX = 10

TOOLS: list[dict[str, Any]] = [
    {"name": "get_sweep_instructions",
     "title": "The news desk's instructions",
     "description": "Read this first, every run: the lender's rules for judging news and "
                    "how to work the list of firms.",
     "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "get_next_firms",
     "title": "The next firms to search",
     "description": "The next firms due a search: public identity, the date window to "
                    "search, whether it is the firm's first (30-day) sweep, and the events "
                    "the desk already knows. Empty (done, with the reason) when tonight's "
                    "work is done or tonight's allowance of firms is used: then stop. A firm "
                    "handed out is not handed out again for a few hours.",
     "inputSchema": {"type": "object", "properties": {
         "limit": {"type": "integer", "minimum": 1, "maximum": 25, "default": 10}}},
     "annotations": {"readOnlyHint": False, "idempotentHint": False,
                     "openWorldHint": False}},
    {"name": "file_findings",
     "title": "File what was found on one firm",
     "description": "Send the findings for ONE firm from get_next_firms, even when there "
                    "are none (an empty items list means searched, nothing new). PULSE "
                    "opens every link itself; one it cannot open, or that does not name "
                    "the firm, is held for a person. Answers what was filed, what was "
                    "held, and what the desk already had on file (not filed again).",
     "inputSchema": _REPORT,
     "annotations": {"readOnlyHint": False, "destructiveHint": False,
                     "idempotentHint": True, "openWorldHint": False}},
    {"name": "file_findings_batch",
     "title": "File what was found on several firms at once",
     "description": f"The same as file_findings, for up to {BATCH_MAX} firms in ONE call "
                    "(prefer it: fewer calls). One report per firm searched, an empty "
                    "items list when nothing was found. Answers each firm's result; a "
                    "firm not on the list is answered with an error and the others are "
                    "still filed.",
     "inputSchema": {"type": "object", "properties": {
         "reports": {"type": "array", "items": _REPORT, "minItems": 1,
                     "maxItems": BATCH_MAX}},
         "required": ["reports"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False,
                     "idempotentHint": True, "openWorldHint": False}},
]

# One story's reading: its id and the analyst's verdict fields, cleaned by PULSE.
_READING = {"type": "object", "properties": {
    "story": {"type": "string", "description": "The story's id from get_stories_to_read."},
    **ana._VERDICT_PROPS}, "required": ["story", "bucket"]}
TOOLS += [
    {"name": "get_stories_to_read",
     "title": "Stories filed unread",
     "description": "The next stories PULSE filed that nobody has read: adverse first, then "
                    "the newest, from the last few days, each with the firm's public facts "
                    "and the events the desk already knows. Read each and send the verdicts "
                    "with file_readings. Empty when there is nothing left to read. A story "
                    "handed out is not handed out again for a few hours.",
     "inputSchema": {"type": "object", "properties": {
         "limit": {"type": "integer", "minimum": 1, "maximum": rd.READ_MAX, "default": 10},
         "days": {"type": "integer", "minimum": 1, "maximum": rd.READ_DAYS_MAX,
                  "default": rd.READ_DAYS}}},
     "annotations": {"readOnlyHint": False, "idempotentHint": False,
                     "openWorldHint": False}},
    {"name": "file_readings",
     "title": "Send the verdicts on stories read",
     "description": f"Up to {rd.READ_MAX} readings, one per story from get_stories_to_read: "
                    "the story's id and the full verdict. PULSE re-grades the story, or "
                    "sets it aside (a namesake, noise, a repeat) with your reason — never "
                    "deletes it. Answers each story's outcome.",
     "inputSchema": {"type": "object", "properties": {
         "readings": {"type": "array", "items": _READING, "minItems": 1,
                      "maxItems": rd.READ_MAX}},
         "required": ["readings"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False,
                     "idempotentHint": True, "openWorldHint": False}},
]

ToolFn = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


class ToolError(Exception):
    """A tool call the agent should correct (a firm not on the list): told, not raised."""


def instructions(agent: str = "grok") -> str:
    """The run, in tool terms. The method itself is the analyst's, word for word. The
    connector is the Grok Bot's unless the caller names another agent."""
    return f"""PRISM NEWS SWEEP — instructions for the search agent (read afresh each run)

{ana.RULES}

{ana.DISCOVER_TASK}

HOW TO RUN
get_next_firms, file_findings and file_findings_batch are tools of THIS connector
(prism-news-desk): call them directly. Never search the web for their names — each such
search spends the run's usage and finds nothing.
{bot.DEPTHS}

{bot.NATURAL_SOURCES}

{bot.FOCUS.get(bot.agent_key(agent), "")}
1. Call get_next_firms (limit 3 when they are "full"; 25 when they are "daily").
   Each firm has "firm" (an id to send back), "profile"
   (public facts only), "window" (from, to), whether it is the first sweep, and
   "known_events" the desk already has — report what is new or changed, not those again.
2. For EACH firm, search inside its window at its depth: at "full", every part (a) to
   (h) above. Judge from titles and snippets; open a page only when they leave who or
   what unclear.
3. File the firms you searched with ONE call to file_findings_batch (up to
   {BATCH_MAX} reports; file_findings takes one firm). Each report: firm,
   identity_card, items (headline, url, publisher, published, language and every
   verdict field the rules name), namesakes_seen, searched. EVERY separate
   event is an item, the most serious first: {bot.MAX_ITEMS} a report, the rest in another
   report of the same firm. Report every firm searched,
   even when you found nothing: an empty list says "looked, nothing new", which is
   different from not looking.
4. A result with "depth_ok": false names what is "missing": do it for that firm and file
   it again before taking more firms.
5. Repeat from step 1 until get_next_firms answers no firms. If your usage runs short,
   stop after a firm you finished — never skim the rest. Never invent work, links or
   facts.
If a tool answers an error, say so in this conversation instead of retrying blindly.

{rd.READING}
R1. Call get_stories_to_read (limit up to {rd.READ_MAX}): each story has "story" (an id to
    send back), "firm", "profile", "known_events", headline, url, publisher, published,
    snippet and "radar_grade" (the headline's colour).
R2. Call file_readings with one reading per story: "story" and every verdict field the
    rules name. The answer says, per story, what PULSE did: read, re-graded, set aside.
Unless your focus says when, work the reading queue after get_next_firms answers no
firms, until it answers no stories or your usage runs short.
"""


def _result(data: dict[str, Any], *, error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
            "structuredContent": data, "isError": error}


def _error(mid: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


async def handle(msg: Any, call: ToolFn) -> dict[str, Any] | None:
    """One JSON-RPC message → its answer; None for a notification (no answer owed)."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(
            msg.get("method"), str):
        return _error(msg.get("id") if isinstance(msg, dict) else None, -32600,
                      "Invalid request")
    method, mid = msg["method"], msg.get("id")
    if "id" not in msg:
        return None                     # notifications/initialized and its kind
    raw = msg.get("params")
    params: dict[str, Any] = raw if isinstance(raw, dict) else {}
    if method == "initialize":
        asked = str(params.get("protocolVersion") or "")
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": asked if asked in VERSIONS else VERSIONS[1],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER,
            "instructions": "A lender's news desk. Call get_sweep_instructions first, then "
                            "work get_next_firms → file_findings_batch until no firms are "
                            "left, then get_stories_to_read → file_readings. These are "
                            "this connector's own tools: call them directly, never "
                            "search the web for them."}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = str(params.get("name") or "")
        given = params.get("arguments")
        args: dict[str, Any] = given if isinstance(given, dict) else {}
        if name not in {t["name"] for t in TOOLS}:
            return _error(mid, -32602, f"Unknown tool: {name[:60]}")
        try:
            data = await call(name, args)
        except ToolError as exc:
            return {"jsonrpc": "2.0", "id": mid, "result": _result(
                {"ok": False, "message": str(exc)}, error=True)}
        return {"jsonrpc": "2.0", "id": mid, "result": _result(data)}
    return _error(mid, -32601, f"Method not found: {method[:60]}")
