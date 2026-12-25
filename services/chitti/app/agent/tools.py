"""The agent's tools: the Register's assistant reads, called AS the signed-in caller.

Every tool is a GET on ``/v1/assistant/*`` with a signed context re-bound to that exact
path (``mint_register_context``), so the Register's RBAC — matrix, scope, restricted
sections — decides what the caller sees; Chitti never widens it. Results are compacted
before the model reads them: ids dropped (the model names things, it never needs a
UUID), empty fields removed, long lists clipped with a note that they were clipped.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
from evam_register_client.config import RegisterClientConfig

from app.config import Settings
from app.identity import CallerIdentity, mint_register_context

# ---- what the model is told it can do ----------------------------------------------
TOOLS: list[dict[str, Any]] = [
    {"type": "function", "function": {
        "name": "company_status",
        "description": (
            "Everything about ONE company in PRISM: who handles it (RM, analyst, pending "
            "with), every product line and its stage with days in stage, leads and next "
            "actions, sanction terms, disbursements and tranches, the loan account and "
            "repayments when servicing is on, CP/CS conditions, covenants, early-warning "
            "cases, recent interactions, documents on file and missing, pending approvals, "
            "and (for Admins) what changed recently. Use for 'what's happening with X', "
            "'we gave money to X', 'status of X', 'who is handling X'."),
        "parameters": {"type": "object", "properties": {
            "company": {"type": "string",
                        "description": "Company name as the user said it (partial is fine)."},
            "days": {"type": "integer",
                     "description": "How far back 'recent' goes, 1–365 days (default 30)."}},
            "required": ["company"]}}},
    {"type": "function", "function": {
        "name": "person_workload",
        "description": (
            "What ONE colleague is handling: their live lines (lending, platform deals, "
            "asset monetisation, deals, leads) with stage and days in stage, what is "
            "waiting on them (overdue follow-ups, early-warning cases, approvals), their "
            "recent interactions and (for Admins) their recent activity. Use for 'what is "
            "<name> handling', '<name>'s pipeline', 'what is on my plate' (person='me')."),
        "parameters": {"type": "object", "properties": {
            "person": {"type": "string", "description": "Name, short name or e-mail; 'me' for the asker."},
            "days": {"type": "integer", "description": "Window for recent work, 1–120 days (default 14)."}},
            "required": ["person"]}}},
    {"type": "function", "function": {
        "name": "portfolio",
        "description": (
            "The whole desk (or one owner's / one product's slice): pipeline counts and "
            "amounts by stage, lines stuck in a stage, workload per RM/analyst, loan "
            "classification and overdue watch-list, open early warnings, covenants due "
            "soon, overdue lead follow-ups, pending approvals. Use for 'what's stuck', "
            "'pipeline', 'who has the most', 'overdue', 'what needs attention'."),
        "parameters": {"type": "object", "properties": {
            "owner": {"type": "string", "description": "Optional colleague to narrow to."},
            "product": {"type": "string", "description": "Optional: lending, platform (syndication) or am."},
            "stuck_days": {"type": "integer",
                           "description": "Days in one stage that count as stuck (default 45)."}},
            "required": []}}},
    {"type": "function", "function": {
        "name": "search_notes",
        "description": (
            "Full-text search of what people wrote or said: call and meeting notes, VOX "
            "transcripts, lead notes, tracker remarks, lender chase/reply notes and "
            "early-warning write-ups. Use for 'what did the promoter say about…', 'any "
            "mention of…', 'why is X delayed'."),
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Words to look for."},
            "company": {"type": "string", "description": "Optional company to search within."},
            "days": {"type": "integer", "description": "How far back, in days (default 365)."}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "recent_activity",
        "description": (
            "Who did what lately, from the audit trail, in plain sentences (Admins only). "
            "Use for 'what happened today/this week', 'what did <name> do', 'what changed on X'."),
        "parameters": {"type": "object", "properties": {
            "days": {"type": "integer", "description": "How far back, 1–90 days (default 7)."},
            "person": {"type": "string", "description": "Optional colleague."},
            "company": {"type": "string", "description": "Optional company."}},
            "required": []}}},
    {"type": "function", "function": {
        "name": "find",
        "description": (
            "Look up companies and colleagues by a partial or misspelt name. Use when "
            "unsure which company or person the user means."),
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "The name or part of it."}},
            "required": ["query"]}}},
]

# Tool → (Register path, argument → query parameter).
_ROUTES: dict[str, tuple[str, dict[str, str]]] = {
    "company_status": ("/v1/assistant/company", {"company": "q", "days": "days"}),
    "person_workload": ("/v1/assistant/person", {"person": "q", "days": "days"}),
    "portfolio": ("/v1/assistant/portfolio", {"owner": "owner", "product": "product",
                                              "stuck_days": "stuck_days"}),
    "search_notes": ("/v1/assistant/notes", {"query": "q", "company": "company", "days": "days"}),
    "recent_activity": ("/v1/assistant/activity", {"days": "days", "person": "person",
                                                   "company": "company"}),
    "find": ("/v1/assistant/find", {"query": "q"}),
}

# What the user sees while a tool runs.
_PROGRESS: dict[str, str] = {
    "company_status": "Reading {company}'s record",
    "person_workload": "Looking at what {person} is handling",
    "portfolio": "Going through the desk",
    "search_notes": "Searching notes for “{query}”",
    "recent_activity": "Reading recent activity",
    "find": "Looking up “{query}”",
}
_DROP_KEYS = {"entity_id", "id", "lending_id", "deal_id", "subject_id", "ladder",
              "searched_names", "score", "_row", "legal_name", "brief_full"}


def progress_text(name: str, args: dict[str, Any]) -> str:
    template = _PROGRESS.get(name, "Reading the Register")
    values = {k: str(args.get(k) or "").strip() for k in ("company", "person", "query")}
    if any(f"{{{k}}}" in template and not v for k, v in values.items()):
        return "Reading the Register…"
    return template.format(**values) + "…"


def compact(value: Any, *, list_cap: int = 40, text_cap: int = 600) -> Any:
    """Drop ids and empties, clip long lists and strings — say when something was clipped."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in _DROP_KEYS:
                continue
            c = compact(v, list_cap=list_cap, text_cap=text_cap)
            if c in (None, "", [], {}):
                continue
            out[k] = c
        return out
    if isinstance(value, list):
        items = [compact(v, list_cap=list_cap, text_cap=text_cap) for v in value[:list_cap]]
        if len(value) > list_cap:
            items.append(f"… {len(value) - list_cap} more not shown")
        return items
    if isinstance(value, str) and len(value) > text_cap:
        return value[:text_cap].rsplit(" ", 1)[0] + "…"
    if isinstance(value, float):
        return round(value, 2)
    return value


def fit(result: Any, max_chars: int) -> str:
    """The JSON the model reads, within ``max_chars`` — tightened step by step rather
    than cut mid-structure."""
    for list_cap, text_cap in ((40, 600), (20, 300), (10, 160), (5, 100)):
        text = json.dumps(compact(result, list_cap=list_cap, text_cap=text_cap),
                          ensure_ascii=False, separators=(",", ":"), default=str)
        if len(text) <= max_chars:
            return text
    return text[:max_chars] + "…(clipped)"


@dataclass
class ToolOutcome:
    name: str
    args: dict[str, Any]
    ok: bool
    result: Any
    ms: float
    cached: bool = False


class RegisterTools:
    """Runs tools for one caller. Results are cached briefly per caller+permissions so a
    follow-up question ("and her overdue ones?") does not re-read the same facts."""

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        verify = RegisterClientConfig(ca_file=settings.register_ca_file).tls_verify()
        self._http = httpx.AsyncClient(
            base_url=settings.register_base_url.rstrip("/"), verify=verify,
            timeout=httpx.Timeout(settings.agent_tool_timeout_seconds, connect=5.0),
            transport=transport)
        self._cache: OrderedDict[str, tuple[float, Any]] = OrderedDict()

    async def aclose(self) -> None:
        await self._http.aclose()

    def _key(self, identity: CallerIdentity, name: str, params: dict[str, Any]) -> str:
        return json.dumps([identity.tenant, identity.email, identity.matrix_version,
                           sorted(identity.roles), name, sorted(params.items())], default=str)

    async def run(self, name: str, args: dict[str, Any], identity: CallerIdentity,
                  request_id: str) -> ToolOutcome:
        started = time.perf_counter()
        route = _ROUTES.get(name)
        if route is None:
            return ToolOutcome(name, args, False, {"error": "unknown_tool"}, 0.0)
        path, mapping = route
        params = {mapping[k]: v for k, v in args.items()
                  if k in mapping and v not in (None, "") and not isinstance(v, dict | list)}
        key = self._key(identity, name, params)
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < self.settings.agent_cache_seconds:
            self._cache.move_to_end(key)
            return ToolOutcome(name, args, True, hit[1], (time.perf_counter() - started) * 1000, cached=True)
        token = mint_register_context(identity, self.settings, method="GET", path=path)
        headers = {"X-API-Key": self.settings.register_api_key, "X-Tenant": identity.tenant,
                   "X-Actor": "chitti", "X-Request-ID": request_id, "X-Internal-Context": token}
        try:
            resp = await self._http.get(path + ("?" + urlencode(params) if params else ""),
                                        headers=headers)
        except httpx.TimeoutException:
            return ToolOutcome(name, args, False, {"error": "timeout",
                               "detail": "The Register took too long to answer."},
                               (time.perf_counter() - started) * 1000)
        except httpx.HTTPError:
            return ToolOutcome(name, args, False, {"error": "unavailable",
                               "detail": "The Register could not be reached."},
                               (time.perf_counter() - started) * 1000)
        ms = (time.perf_counter() - started) * 1000
        if resp.status_code == 403:
            return ToolOutcome(name, args, False, {"error": "access_denied",
                               "detail": _detail(resp) or "The asker's role cannot see this."}, ms)
        if resp.status_code == 404:
            return ToolOutcome(name, args, False, {"error": "not_found", "detail": _detail(resp)}, ms)
        if resp.status_code >= 300:
            # A 422 says what was wrong (a limit, a bad value) — the model can correct it.
            return ToolOutcome(name, args, False, {"error": "failed",
                               "detail": _detail(resp) or f"The Register answered HTTP {resp.status_code}."},
                               ms)
        result = resp.json()
        self._cache[key] = (time.monotonic(), result)
        while len(self._cache) > 256:
            self._cache.popitem(last=False)
        return ToolOutcome(name, args, True, result, ms)

    async def run_many(self, calls: list[tuple[str, dict[str, Any]]], identity: CallerIdentity,
                       request_id: str) -> list[ToolOutcome]:
        return list(await asyncio.gather(*[self.run(n, a, identity, request_id) for n, a in calls]))


def _detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return ""
    if isinstance(body, dict):
        return str(body.get("detail") or body.get("title") or "")[:200]
    return ""


# ---- what the UI shows beside the answer -------------------------------------------
def evidence_label(o: ToolOutcome) -> str:
    r = o.result if isinstance(o.result, dict) else {}
    if not o.ok:
        return f"{o.name.replace('_', ' ')} — not read ({r.get('error', 'failed')})"
    if o.name == "company_status":
        name = (r.get("anchor") or {}).get("name") or o.args.get("company")
        if r.get("ambiguous"):
            return f"Company search “{o.args.get('company')}” — several matches"
        return f"Register · {name}: lines, owners, loans, conditions, activity"
    if o.name == "person_workload":
        p = (r.get("person") or {}).get("name") or o.args.get("person")
        return f"Register · {p}'s live lines, waiting items, recent work"
    if o.name == "portfolio":
        return "Register · desk pipeline, stuck lines, loans, early warnings"
    if o.name == "search_notes":
        return f"Notes search “{o.args.get('query')}” — {r.get('total', 0)} hit(s)"
    if o.name == "recent_activity":
        return f"Activity log · last {r.get('days', 7)} days"
    return f"Name lookup “{o.args.get('query')}”"


def _cell(v: Any) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)[:300]


def tables_for(outcomes: list[ToolOutcome]) -> list[dict[str, Any]]:
    """Read-down tables for the widget: a person's live lines, the desk's stuck lines."""
    tables: list[dict[str, Any]] = []
    for o in outcomes:
        r = o.result if (o.ok and isinstance(o.result, dict)) else {}
        if o.name == "person_workload" and r.get("live"):
            cols = ["Company", "Line", "Stage", "Days in stage", "₹ Cr", "Role", "Pending with"]
            rows = [{"values": [_cell(x.get("company")), _cell(x.get("kind")), _cell(x.get("stage")),
                                _cell(x.get("days_in_stage")), _cell(x.get("amount_cr")),
                                _cell(x.get("role")), _cell(x.get("pending_with"))]}
                    for x in r["live"][:200]]
            tables.append({"columns": cols, "rows": rows, "total": int(r.get("live_total") or len(rows)),
                           "partial": int(r.get("live_total") or 0) > len(rows)})
        if o.name == "portfolio" and r.get("stuck"):
            cols = ["Company", "Line", "Stage", "Days in stage", "₹ Cr", "RM", "Analyst"]
            rows = [{"values": [_cell(x.get("company")), _cell(x.get("kind")), _cell(x.get("stage")),
                                _cell(x.get("days_in_stage")), _cell(x.get("amount_cr")),
                                _cell(x.get("rm")), _cell(x.get("analyst"))]}
                    for x in r["stuck"]]
            tables.append({"columns": cols, "rows": rows, "total": int(r.get("stuck_total") or len(rows)),
                           "partial": int(r.get("stuck_total") or 0) > len(rows)})
    return tables[:2]
