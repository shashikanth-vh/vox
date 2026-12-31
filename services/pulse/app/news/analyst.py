"""The analyst — a reader for every story, and a search desk for the names that matter.

WHY. The rules in ``triage.py`` judge a HEADLINE, and the name rules in ``monitor.py``
judge whether a headline prints a firm's name. Neither opens the story. Measured against
the desk's own morning note over twenty days (17 Nov–6 Dec 2026), that is exactly where
the radar lost: a US chip maker filed under a Surat solar firm with the same first name,
a German parent's insolvency printed under its Indian subsidiary, a petition the tribunal
had already DISMISSED still shown as live — and the ratings, court orders and
local-language reports that no headline search surfaces were simply absent.

So a model that can search and open pages does the two things rules cannot:

  READ      one story found under a firm's name: is it this firm (or a namesake), who
            did it happen TO (the firm, its parent, a subsidiary), what was the firm's
            role (accused, creditor, victim, impersonated), what stage has it reached in
            words that do not overstate, how serious is it, and is it the same event the
            desk was already told about.
  DISCOVER  for a few firms a night: go and look — filings, rating rationales, tribunal
            orders, the Hindi and regional press, a foreign parent's home press, X — and
            bring back what the headline search did not, each item with the page it read.

ONLY PUBLIC FACTS LEAVE. The model is an outside service. It is told a firm's public
identity — names, sector, city, registry number, website, the directors an analyst
listed — and the public story. It is never told what the firm is to us (borrower or
lead), a contact read off a lead, an amount, a remark. ``public_profile`` is the one
door, and it is a whitelist.

NEVER INVENT, NEVER SKIP SILENTLY. A link the model gives must be on a site it actually
opened in that call; one that is not is dropped and the verdict says so. A story the
analyst could not read (no key, the day's budget spent, the service down) is filed by the
rules as before and SAYS it was not read — it is not held back and it is not dressed up.

THE DAY HAS A BUDGET, in dollars (``daily_usd``). Every answer carries what it cost; the
analyst adds it up and stops at the limit, saying so on the monitor's status.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlparse

import httpx
from evam_backend_core.logging import get_logger

from app.news.schedules import desk_tz

log = get_logger("pulse.analyst")

# One US dollar, in the API's cost unit (``usage.cost_in_usd_ticks``).
TICKS_PER_USD = 10_000_000_000

BUCKETS = ("UGLY", "BAD", "GROUP", "WATCH", "POSITIVE", "VERIFY", "SCREENED", "REJECT")
REJECT_CODES = ("NAMESAKE", "NOT_ADVERSE", "NOT_NAMED", "GROUP_UNRELATED")
# The analyst's bucket in the radar's own four colours, and the category that says which
# kind of amber it is. A linked entity's event and an early warning are both worth
# knowing and neither is the firm's own default.
SEVERITY_OF: dict[str, tuple[str, str]] = {
    "UGLY": ("UGLY", "adverse"), "BAD": ("BAD", "stress"), "GROUP": ("BAD", "group"),
    "WATCH": ("BAD", "watch"), "POSITIVE": ("GOOD", "positive"),
    "VERIFY": ("BAD", "verify"), "SCREENED": ("GOOD", "screened"),
}
# What a reading was before its link failed PULSE's check, when that was good news: held
# for the link, and never shown as something bad about the firm.
_GOOD_CLAIMS = ("POSITIVE", "SCREENED")
# Gravest first. A story graver than the event it is matched to is never a repeat.
_RANK = {"UGLY": 0, "BAD": 1, "GROUP": 2, "WATCH": 3, "VERIFY": 4, "POSITIVE": 5, "SCREENED": 6}
# Kept on the screen for a person to settle; never sent in the digest as news.
HELD_BACK = ("VERIFY", "SCREENED")
# A fact first public this long before the run and never sent is a late find, not news
# dressed as today's.
LATE_AFTER_DAYS = 2
# grok-4.7's list prices (7 Dec 2026), used only when an answer carries no cost of its own.
LIST_USD_PER_M_IN, LIST_USD_PER_M_OUT, LIST_USD_PER_TOOL_CALL = 2.0, 6.0, 0.005
# Counted for an answer with no cost and no token count, and for a call that timed out —
# the provider may have done the work and charged for it.
UNPRICED_USD = 0.05
# Three failures in a row and the analyst is left alone for a quarter of an hour: a
# provider that hangs must not hold every story of the night for its full timeout.
FAILURES_BEFORE_PAUSE = 3
PAUSE_SECONDS = 900
# How many of a firm's earlier events the reader is shown, to tell a repeat from news.
KNOWN_EVENTS_SHOWN = 12
EVENTS_KEPT_PER_FIRM = 40

_EVENT_TYPES = ["insolvency", "litigation", "regulatory_investigation", "enforcement_criminal",
                "tax", "environmental", "rating_action", "rating_information_request",
                "m_and_a", "funding", "labour", "operations_incident", "governance",
                "contract", "results", "other"]

_VERDICT_PROPS: dict[str, Any] = {
    "identity": {"type": "string", "enum": ["confirmed", "namesake", "unconfirmed"]},
    "identity_basis": {"type": "string"},
    "subject_entity": {"type": "string"},
    "link": {"type": "string", "enum": ["self", "parent", "subsidiary", "sister", "shareholder",
                                        "guarantor", "offtaker", "promoter", "counterparty",
                                        "none"]},
    "link_note": {"type": "string"},
    "role": {"type": "string", "enum": ["accused", "respondent", "petitioner_creditor",
                                        "complainant_victim", "impersonated", "counterparty",
                                        "subject", "incidental"]},
    "event_type": {"type": "string", "enum": _EVENT_TYPES},
    "matter_id": {"type": "string"},
    "stage": {"type": "string"},
    "outcome": {"type": "string", "enum": ["pending", "adverse", "favourable", "mixed", "n.a."]},
    "bucket": {"type": "string", "enum": list(BUCKETS)},
    "reject_code": {"type": "string", "enum": ["", *REJECT_CODES]},
    "what": {"type": "string"},
    "meaning": {"type": "string"},
    "next": {"type": "string"},
    "amount_as_published": {"type": "string"},
    "amount_inr_crore": {"type": ["number", "null"]},
    "amount_status": {"type": "string", "enum": ["stated", "not_stated", "under_verification"]},
    "india_perimeter": {"type": "string", "enum": ["included", "excluded", "undisclosed", "n.a."]},
    "event_date": {"type": "string"},
    "first_public_date": {"type": "string"},
    "evidence_url": {"type": "string"},
    "read": {"type": "string", "enum": ["opened", "headline_only"]},
    "same_event": {"type": "string"},
    "novelty": {"type": "string", "enum": ["new", "update", "repeat"]},
    "what_new": {"type": "string"},
    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
    "confidence_reason": {"type": "string"},
}
VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object", "properties": _VERDICT_PROPS, "required": list(_VERDICT_PROPS),
    "additionalProperties": False,
}
_FOUND_PROPS: dict[str, Any] = {
    "headline": {"type": "string"}, "url": {"type": "string"},
    "publisher": {"type": "string"}, "published": {"type": "string"},
    "language": {"type": "string"}, **_VERDICT_PROPS,
}
_FOUND: dict[str, Any] = {
    "items": {"type": "array", "items": {
        "type": "object", "properties": _FOUND_PROPS, "required": list(_FOUND_PROPS),
        "additionalProperties": False}},
    "namesakes_seen": {"type": "array", "items": {"type": "string"}},
    "searched": {"type": "array", "items": {"type": "string"}},
}
FOUND_SCHEMA: dict[str, Any] = {
    "type": "object", "properties": _FOUND, "required": list(_FOUND),
    "additionalProperties": False,
}
# Which registered company a thin Register row is — worked out once by the news desk,
# kept on the firm, and shown to every later reading. The Register often holds only a
# trading name and a sector tag; without this each story is matched against a name.
_CARD_PROPS: dict[str, Any] = {
    "legal_name": {"type": "string"}, "cin": {"type": "string"},
    "registered_office": {"type": "string"}, "listed_as": {"type": "string"},
    "website": {"type": "string"}, "business": {"type": "string"},
    "parent_or_group": {"type": "string"},
    # Its promoters and directors as public sources name them: searched for by name on
    # every later night, so the people are watched as well as the company.
    "promoters_and_directors": {"type": "array", "items": {"type": "string"}},
    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
    "basis": {"type": "string"},
}
NEWS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"identity_card": {
        "type": "object", "properties": _CARD_PROPS, "required": list(_CARD_PROPS),
        "additionalProperties": False}, **_FOUND},
    "required": ["identity_card", *_FOUND], "additionalProperties": False,
}

# The desk's method, as the reader's instructions. Kept in the desk's vocabulary on
# purpose: a credit person can read this and argue with it, as they can with the rules.
RULES = """\
You are the reader on a lender's news desk in India. The lender finances climate and cleantech
companies. Overriding principle: never miss adverse news on a tracked company, and never invent —
no fact, amount, date or URL that you did not read.

1. IDENTITY. Confirm WHO the story is about using at least one fact beyond the name: legal form,
   country and city, sector and products, directors, registry number, website. The desk's record
   of a company is often thin — a trading name and a sector tag that may be loose; a name in
   brackets after it is the desk's note of its group, sponsor or project (a linked entity, not
   part of the name). Work out which registered company it is and say so in identity_basis.
   A different company with the same or a similar name is a NAMESAKE -> bucket REJECT,
   reject_code NAMESAKE — but only on a fact that rules the tracked company OUT: another
   country, an unrelated business, a different listed entity. Two Indian companies of the same
   name in the same line of business are not told apart by guesswork: if the facts given do not
   settle which one the desk tracks, identity is unconfirmed, and a serious story about either
   is VERIFY with the doubt stated — never REJECT. Name and sector or place consistent, nothing
   contradicting, nothing confirming -> identity unconfirmed. A place, a person or a generic
   phrase that merely contains the name -> REJECT, NOT_NAMED.
2. SUBJECT AND LINK. subject_entity is the entity the event happened TO. If that is the tracked
   company, link = self. If it is a parent, subsidiary, sister company, shareholder or sponsor,
   guarantor, offtaker or promoter of the tracked company, say which and explain the link in one
   sentence. Never present a parent's or an affiliate's event as the tracked company's own: a
   foreign parent's insolvency is not the Indian company's insolvency, and an offtaker's or
   sponsor's trouble is not the borrower's — say that the effect on the tracked company is not
   established unless the source establishes it. An ordinary story about a distant affiliate is
   REJECT, GROUP_UNRELATED.
3. ROLE. accused; respondent (a case against it); petitioner_creditor (it is owed money — a
   receivable at risk, not its own insolvency); complainant_victim (never tagged as the
   wrongdoer); impersonated (fraudsters used its name; it is not accused); counterparty; subject
   (results, ratings, deals, funding); incidental.
4. STAGE, in words that do not overstate. A cause-list listing is "listed for hearing", not an
   outcome. A petition filed is "filed, not admitted". A dismissed or withdrawn petition is
   "dismissed" / "withdrawn" and its outcome is favourable; an FIR quashed is "quashed". A
   commitment is "to invest up to", not "raised"; talks are "in talks", not money received. An
   MoU is pipeline, not investment. A signing is "signed, subject to approvals", not "acquired".
   A milestone is not commissioning. A summons is an investigation, not a finding. An FIR is an
   allegation. A rating agency awaiting information is an information request, not Issuer Not
   Cooperating.
5. BUCKET.
   UGLY     fraud or diversion of funds; arrest of promoters, directors or staff; raids or searches
            by ED, CBI, SFIO, EOW, DGGI or income tax; PMLA or tax attachment; a closure order;
            CURRENT insolvency admitted (CIRP, liquidation); loan default, NPA, wilful defaulter;
            SARFAESI, DRT, e-auction; rating at D or C, or "delays in debt servicing" in a rationale;
            deaths or a major accident at a plant; a mid-term auditor resignation.
   BAD      an insolvency petition filed or pending, not admitted; a downgrade of two or more
            notches; Issuer Not Cooperating; unpaid salaries or vendors, strikes; a show-cause
            notice; material litigation as respondent; blacklisting, a contract or PPA terminated;
            a bank guarantee encashed; a director, CEO, CFO or company secretary resigning; a
            regulatory summons or investigation; cash-flow stress.
   GROUP    a serious event at a linked entity (link is not self) — including one that ended in
            the group's favour, such as a petition against a subsidiary dismissed: say the
            outcome. A parent's, sister's, sponsor's or offtaker's event is ALWAYS GROUP, however
            grave: its stage says how grave. Only if the linked entity guarantees the tracked
            company's debt, or is its promoter, use UGLY or BAD and state the link.
   WATCH    early warnings: a one-notch downgrade; a negative outlook; a rating agency awaiting
            information; weak results WITH specifics (a loss, a margin fall, negative operating
            cash flow, rising short-term debt, payables or inventories while cash falls); a
            share-price fall with a company-specific cause; new charges, pledges or a corporate
            guarantee given; a proposed sale of a major subsidiary or asset to meet capital
            needs; listing papers withdrawn or returned; a deal, divestment or approval delayed;
            the company as petitioner or creditor in someone else's insolvency; a dispute settled
            or quashed that still leaves money to recover; a change of control with no distress
            shown.
   POSITIVE funding; an order, contract or PPA with a stated value or capacity; an MoU;
            commissioning or a project milestone; an approval, listing or scheme selection; an
            upgrade or a newly assigned rating; an acquisition by the company; a favourable
            ruling — and ALWAYS a buyer, bid, takeover or rescue for a distressed or insolvent
            parent or group company; then state india_perimeter: included, excluded or
            undisclosed.
   VERIFY   serious but unconfirmed: identity unconfirmed with nothing ruling the company out,
            or the story could not be opened and its headline carries a serious signal.
   SCREENED real but of low value: share-price moves and 52-week lists with no company-specific
            cause; algorithmic or broker stock opinions ("Strong Sell"); peer screens and generic
            sector stories naming the company in passing; the scheduled end of a director's
            term; staff below board and key-managerial level leaving; sustainability or CSR
            statements; business profiles and features with no new event; consumer-forum claims
            and old decrees of trivial value; opinion.
   REJECT   with reject_code NAMESAKE, NOT_NAMED, NOT_ADVERSE (routine or incidental) or
            GROUP_UNRELATED.
   Only CURRENT insolvency is insolvency; one the company has exited is history. For a rating, the
   rationale's content decides, not the headline move: a reaffirmation whose rationale shows
   falling margins is WATCH; one that shows servicing delays is UGLY. For results, the figures
   decide, not the share price.
6. AMOUNTS. amount_as_published exactly as printed (value, currency, unit). Convert rupees to
   crore: 1 crore = 10 million = 100 lakh; 1 billion = 100 crore. Foreign currency:
   amount_inr_crore null. If sources conflict, or two figures for the same thing differ ten-fold
   (a million read as a crore, 2,553 crore against 2.55 billion), amount_status
   under_verification and give both in amount_as_published. No figure: not_stated. Never compute
   a total or a share the source does not state.
7. LINES. what: what changed and when, in stage wording, one sentence. meaning: the company's
   role and what it means for a lender, with any identity caveat and the group link. next: ONE
   concrete follow-up action. matter_id: the case or petition number, the FIR number and police
   station, the rating instrument, or the deal counterparty; else a short plain description.
8. DATES as YYYY-MM-DD, "" if not stated. event_date is when it happened; first_public_date the
   earliest publication or disclosure you saw. An old fact found late keeps its old date.
9. EVIDENCE. evidence_url is a page you actually opened that supports the verdict, else "". read
   is "opened" only if you read the story's text. If you could not open it, read is
   "headline_only": report only what the headline and snippet say, and never rate above VERIFY
   unless the headline alone is unmistakable.
10. THE SAME EVENT. You are shown the events already reported to the desk for this company. If
    this story is one of them, same_event is that event's key. novelty is "repeat" when it adds no
    material fact (a new copy, a translation, a re-filing, commentary, a relisting with no order);
    "update" when the state changed — the stage moved either way, a new accused or complainant, a
    new or different amount, a denial, a stay, bail, an appeal, a new perimeter fact — and
    what_new says exactly what changed. One programme is one event: successive phases of a
    commissioning, later reports of the same contract and extra detail on a known deal belong to
    it. Otherwise same_event is "" and novelty is "new". When unsure whether a fact is new, call
    it an update and say what appears new."""

READ_TASK = """\
You are given ONE tracked company (public facts only) and ONE news story or official record found
under its name. Open the story, and at most a few corroborating pages, read it in whatever language
it is written, and return the verdict."""

_REPORTING = """\
One item per event — the best source you read — not one per report. Leave namesakes out of items
and name them in namesakes_seen. Leave out anything you would bucket SCREENED or REJECT. Report
only what you opened and read: every item carries the URL you read, and a verdict by the rules
above. If you find nothing, return an empty list — never pad. searched lists the queries and
sources you actually tried."""

DISCOVER_TASK = """\
You are also the news desk's searcher. For the ONE company below, find every material development
published or disclosed inside the window — bad and good: a lender wants both.
First settle WHICH company this is — legal name, registry number, city, listing, website, parent
or group, and its promoters and directors by name — and return it as identity_card, with your
confidence and what it rests on. If the desk already worked this out (shown below), start from
it, correct it if what you read says otherwise, and add what is missing. Search under the legal
name as well as the trading name, and under each promoter's and director's name: their own
cases, arrests, disqualifications, other companies in trouble and new ventures are the firm's
news too. The WINDOW may be a month (a first sweep) or a day or two (the daily run): report
everything inside it, and for a matter the desk already has, report only what moved. Then
search in this order, and do not stop at the first hit:
(1) adverse: fraud, cheating, FIRs, arrests, raids, GST or tax action, insolvency petitions,
    tribunal and court orders, defaults, SARFAESI, regulator action, auditor or senior exits,
    pollution-board or NGT orders, contract terminations, unpaid wages, protests, accidents — in
    English, in Hindi and in the language of the state it works in: local papers carry police
    cases the national press does not;
(2) financial condition: the latest results and what they show, losses, cash flow, debt,
    guarantees given, stake or subsidiary sales, change of control, deals delayed;
(3) its parent, sponsor, group, subsidiaries and promoters, and the offtaker where the desk's
    note names one; for a foreign parent search that country's press in its own language;
(4) growth: funding, orders and contracts, PPAs, MoUs, commissioning, approvals, acquisitions,
    favourable rulings.
Check X as well as the web.
""" + _REPORTING

RATINGS_TASK = """\
You are the rating desk. Search ONLY the rating agencies' own sites (CRISIL, ICRA, CARE, India
Ratings, Acuite) for the ONE company below and its rated group companies: every rating action,
rationale, advisory ("awaiting information", "issuer not cooperating"), outlook change or
withdrawal published inside the window. Open the rationale: quote the rating and outlook, the
instrument and its amount, and the agency's reasons (margins, working capital, leverage, debt
service). An upgrade or a newly assigned rating is POSITIVE; a plain reaffirmation whose
rationale shows nothing weakening is left out.
""" + _REPORTING

FILINGS_TASK = """\
You are the filings desk. Search ONLY the stock exchanges (BSE, NSE), SEBI, NCLT and IBBI for the
ONE company below and its listed parent, if it has one: announcements, orders and listings dated
inside the window — results and what they show; orders won, with value; guarantees given,
pledges and charges; acquisitions, disposals and fund-raising; summons, notices and penalties;
auditor and key-managerial changes; insolvency petitions, cause-list entries and orders. If the
company is not listed and nothing names it, return an empty list.
""" + _REPORTING

# The search desk is three desks: each one question, each with its own sources. The news
# desk (the open web and X) goes first and settles who the company is; the other two
# search only the sites named — a rating rationale and an exchange filing are rarely
# on a search engine's first page, which is how a negative outlook and an "awaiting
# information" advisory were missed on the benchmark (8 Dec 2026). ``share`` is the part
# of the firm's page allowance each may use.
DESKS: dict[str, dict[str, Any]] = {
    "news": {"task": DISCOVER_TASK, "domains": None, "x": True, "share": 1.0},
    "ratings": {"task": RATINGS_TASK, "x": False, "share": 0.45,
                "domains": ("crisilratings.com", "icra.in", "careratings.com",
                            "indiaratings.co.in", "acuite.in")},
    "filings": {"task": FILINGS_TASK, "x": False, "share": 0.6,
                "domains": ("bseindia.com", "nseindia.com", "sebi.gov.in", "nclt.gov.in",
                            "ibbi.gov.in")},
}
# A linked entity whose event is the group's, never the firm's own colour (rule 5).
_GROUP_LINKS = ("parent", "sister", "shareholder", "offtaker", "counterparty")

# A field the model left outside its choices reads as the cautious one: not confirmed,
# not opened, low confidence, a new event (so nothing is swallowed as a repeat).
_IF_UNSAID = {"identity": "unconfirmed", "link": "none", "role": "incidental",
              "event_type": "other", "outcome": "n.a.", "reject_code": "",
              "amount_status": "not_stated", "india_perimeter": "n.a.",
              "read": "headline_only", "novelty": "new", "confidence": "low"}


def _refusal(resp: httpx.Response) -> str:
    """Why the provider refused, in the desk's words. The provider's own message is NOT
    passed on: it goes into Register rows and the digest e-mail, and it can carry the
    account's id (xAI's out-of-credit refusal does), or echo part of the request back."""
    status = resp.status_code
    if status in (402, 403, 429) and re.search(r"credit|spending limit|billing", resp.text, re.I):
        return "the analyst's account is out of credit or at its spending limit"
    if status in (401, 403):
        return "the analyst's key was refused"
    if status == 429:
        return "the analyst is rate-limited or out of credit"
    if status >= 500:
        return "the analyst's service is down"
    return "the analyst refused the request"


def _cost(usage: Any) -> float:
    """What one answer cost, in dollars: the provider's own figure, else — when it
    gives none — the tokens and tool calls at list price, so an unpriced answer still
    counts against the day's budget and never reads as free."""
    if not isinstance(usage, dict):
        return UNPRICED_USD

    def num(key: str) -> float:
        value = usage.get(key)
        return float(value) if isinstance(value, int | float) and not isinstance(
            value, bool) else 0.0

    if num("cost_in_usd_ticks") > 0:
        return num("cost_in_usd_ticks") / TICKS_PER_USD
    tokens = num("input_tokens") * LIST_USD_PER_M_IN + num("output_tokens") * LIST_USD_PER_M_OUT
    listed = tokens / 1_000_000 + num("num_server_side_tools_used") * LIST_USD_PER_TOOL_CALL
    return max(listed, UNPRICED_USD)


class AnalystError(RuntimeError):
    """The analyst could not answer. The message is what the desk is shown."""


class BudgetSpentError(AnalystError):
    """Today's budget is used up; nothing was sent."""


@dataclass
class AnalystConfig:
    api_key: str = ""
    base_url: str = "https://api.x.ai/v1"
    model: str = "grok-4.7"
    # How hard the reader thinks. "low" read the benchmark cases correctly at about a
    # third of the cost of the model's default.
    effort: str = "low"
    discover_effort: str = "low"
    # Pages the reader may open for one story, and the search desk for one firm: the
    # search desk without a cap opened 31 pages and cost $0.93 for one firm (7 Dec 2026).
    read_tool_calls: int = 6
    discover_tool_calls: int = 14
    daily_usd: float = 1.0
    # Spend the day's dollar on adverse stories only: a positive or policy story is filed
    # by the rules, as before the reader existed, and never sent (it moves no grade).
    adverse_only: bool = True
    # Firms the search desk looks into each night; 0 = the reader only.
    discover_per_night: int = 0
    # A firm's first search looks back ``first_sweep_days``; each later one from its last
    # good search, a day's overlap included, so a firm missed for a few nights loses
    # nothing. ``discover_window_days`` is the least any search looks back.
    discover_window_days: int = 2
    first_sweep_days: int = 30
    # Which of the search desk's three desks run for a firm (see DESKS).
    discover_desks: tuple[str, ...] = ("news", "ratings", "filings")
    # Stories the name rules refused that the reader is still shown per firm and search,
    # when their headline is adverse — the rules cannot tell "Acme" the borrower from
    # "Acme" the namesake, and for an adverse headline a reader should decide.
    refused_shown: int = 3
    x_search: bool = True
    timeout_s: float = 240.0

    @property
    def enabled(self) -> bool:
        return bool(self.api_key.strip())


# ------------------------------------------------------------------ what may leave
_PUBLIC_FIELDS = ("name", "legal_name", "sector", "city", "state", "country", "cin", "website")


def public_profile(firm: dict[str, Any]) -> dict[str, Any]:
    """The firm as an outside service may know it: public identity only. A WHITELIST —
    a field added to the monitor's firm row tomorrow does not leave unless it is added
    here on purpose. People an analyst listed are public directors and promoters; a
    contact read off a lead (``source: lead``) is the desk's own CRM and stays in."""
    out: dict[str, Any] = {k: str(firm.get(k) or "").strip() for k in _PUBLIC_FIELDS}
    out["also_known_as"] = [str(a).strip() for a in (firm.get("aliases") or [])
                            if str(a or "").strip()][:8]
    out["directors_and_promoters"] = [
        {"name": str(p.get("name") or "").strip(), "role": str(p.get("role") or "").strip()}
        for p in (firm.get("people") or [])
        if p.get("source") != "lead" and str(p.get("name") or "").strip()][:8]
    if not out["country"]:
        out["country"] = "India"
    return {k: v for k, v in out.items() if v}


def _host(url: str) -> str:
    host = (urlparse(str(url or "")).hostname or "").lower()
    return re.sub(r"^(?:www|m|amp|beta)\.", "", host)


def _site(host: str) -> str:
    """The registrable part, near enough: the last two labels, three for "co.in" and
    its kind — so ``nsearchives.nseindia.com`` and ``www.nseindia.com`` are one site."""
    parts = host.split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "org", "gov", "net",
                                                                 "ac", "nic"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _slug(text: str, limit: int = 60) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")[:limit]


def event_key(event_type: str, matter_id: str, what: str = "") -> str:
    """A new event's key within its firm: the kind and the matter, or — when the reader
    named no matter — the opening words of what happened."""
    return f"{event_type or 'other'}:{_slug(matter_id) or _slug(what, 48) or 'unnamed'}"


def _ymd(value: str) -> str:
    """``2026-11-19`` or ``20261119…`` -> ``2026-11-19``; anything else -> ""."""
    digits = re.sub(r"\D", "", str(value or ""))[:8]
    if len(digits) != 8:
        return ""
    try:
        return datetime.strptime(digits, "%Y%m%d").strftime("%Y-%m-%d")
    except ValueError:
        return ""


class Analyst:
    """The reader and the search desk, behind one budget. ``spend`` is the monitor's
    ledger for a tenant: ``get()`` answers today's row, ``add(usd, kind)`` writes to it —
    so the money spent survives a restart with the rest of the monitor's memory."""

    def __init__(self, config: AnalystConfig, *,
                 client: httpx.AsyncClient | None = None,
                 today: Callable[[], datetime] | None = None) -> None:
        self.config = config
        self._client = client
        # The DESK's day (India), not the server's: the containers run on UTC, so between
        # midnight and 05:30 IST "today" was still yesterday — the search window closed a
        # day early and the model was told the wrong date (release 441).
        self._today = today or (lambda: datetime.now(desk_tz()))
        self._failures = 0
        self._paused_until = 0.0

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.config.timeout_s)
        return self._client

    # ------------------------------------------------------------------ the call
    async def _ask(self, ledger: dict[str, Any], task: str, user: str, schema: dict[str, Any],
                   name: str, *, effort: str, tool_calls: int, x_window: tuple[str, str] | None,
                   domains: tuple[str, ...] | None = None,
                   ) -> tuple[dict[str, Any], set[str], int]:
        """One question. Answers (the JSON the model returned, the sites it opened, how
        many searches and pages it used) and adds what it cost to the day's ledger.
        ``domains`` keeps the web search to those sites. Raises AnalystError with a
        sentence the desk can read."""
        if not self.enabled:
            raise AnalystError("the analyst is not set up (no key)")
        if float(ledger.get("usd") or 0) >= self.config.daily_usd:
            raise BudgetSpentError(f"today's analyst budget (${self.config.daily_usd:g}) is spent")
        if time.time() < self._paused_until:
            raise AnalystError("the analyst is paused after failing "
                               f"{FAILURES_BEFORE_PAUSE} times in a row — tried again shortly")
        tools: list[dict[str, Any]] = [
            {"type": "web_search", "filters": {"allowed_domains": list(domains)}} if domains
            else {"type": "web_search"}]
        if x_window is not None and self.config.x_search:
            tools.append({"type": "x_search", "from_date": x_window[0], "to_date": x_window[1]})
        body = {
            "model": self.config.model,
            "input": [{"role": "system", "content": f"{RULES}\n\n{task}"},
                      {"role": "user", "content": user}],
            "tools": tools, "max_tool_calls": tool_calls,
            "reasoning": {"effort": effort},
            "text": {"format": {"type": "json_schema", "name": name, "schema": schema}},
            # The answer is JSON for a machine: no [[1]](url) marks inside its strings.
            "include": ["no_inline_citations"],
            # Not kept on the provider's side for later retrieval.
            "store": False,
        }
        try:
            resp = await self._http().post(
                f"{self.config.base_url.rstrip('/')}/responses", json=body,
                headers={"Authorization": f"Bearer {self.config.api_key.strip()}"})
        except httpx.HTTPError as exc:
            if isinstance(exc, httpx.TimeoutException):
                # Unanswered is not uncharged: counted, so a hanging night stays in budget.
                ledger["usd"] = round(float(ledger.get("usd") or 0) + UNPRICED_USD, 6)
                ledger["unanswered"] = int(ledger.get("unanswered") or 0) + 1
            self._failed()
            raise AnalystError(f"the analyst did not answer ({type(exc).__name__})") from exc
        if resp.status_code != 200:
            self._failed()
            log.warning("pulse_analyst_refused", extra={"kind": name, "status": resp.status_code})
            raise AnalystError(f"{_refusal(resp)} (HTTP {resp.status_code})")
        try:
            data = resp.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            self._failed()
            ledger["usd"] = round(float(ledger.get("usd") or 0) + UNPRICED_USD, 6)
            raise AnalystError("the analyst's answer was not the form asked for")
        raw_usage = data.get("usage")
        usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
        usd = _cost(usage)
        ledger["usd"] = round(float(ledger.get("usd") or 0) + usd, 6)
        ledger["calls"] = int(ledger.get("calls") or 0) + 1
        log.info("pulse_analyst_call", extra={
            "kind": name, "usd": round(usd, 4), "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "tools_used": usage.get("num_server_side_tools_used")})
        try:
            answer, sites = self._answer(data)
        except AnalystError:
            self._failed()
            raise
        self._failures = 0
        used = usage.get("num_server_side_tools_used")
        return answer, sites, int(used) if isinstance(used, int | float) else 0

    def _failed(self) -> None:
        self._failures += 1
        if self._failures >= FAILURES_BEFORE_PAUSE:
            self._failures = 0
            self._paused_until = time.time() + PAUSE_SECONDS
            log.warning("pulse_analyst_paused", extra={"seconds": PAUSE_SECONDS})

    @staticmethod
    def _answer(data: dict[str, Any]) -> tuple[dict[str, Any], set[str]]:
        """The JSON the model returned and the sites it cited. Every shape is checked:
        an answer in a form nobody expected is an error the desk is told about, never
        an exception that ends the night's pass."""
        if data.get("status") not in (None, "completed"):
            raise AnalystError("the analyst's answer was cut short")
        # The model may speak before it searches; only its LAST message is the answer.
        text, sites = "", set()
        output = data.get("output")
        for item in output if isinstance(output, list) else []:
            if not isinstance(item, dict) or item.get("type") != "message":
                continue
            text = ""
            content = item.get("content")
            for part in content if isinstance(content, list) else []:
                if not isinstance(part, dict) or part.get("type") != "output_text":
                    continue
                text += str(part.get("text") or "")
                notes = part.get("annotations")
                for note in notes if isinstance(notes, list) else []:
                    if isinstance(note, dict) and note.get("url"):
                        sites.add(_site(_host(str(note["url"]))))
        try:
            answer = json.loads(text)
        except ValueError as exc:
            raise AnalystError("the analyst's answer was not the form asked for") from exc
        if not isinstance(answer, dict):
            raise AnalystError("the analyst's answer was not the form asked for")
        return answer, sites

    # ------------------------------------------------------------------ reading
    def _clean(self, raw: dict[str, Any], sites: set[str], story_url: str = "") -> dict[str, Any]:
        return clean_verdict(raw, sites, story_url, self.config.model)

    def _context(self, firm: dict[str, Any], events: list[dict[str, Any]]) -> str:
        known = [{"key": e.get("key"), "type": e.get("type"), "stage": e.get("stage"),
                  "what": e.get("what"), "date": e.get("date")}
                 for e in events[-KNOWN_EVENTS_SHOWN:]]
        card = firm.get("card") if isinstance(firm.get("card"), dict) else None
        resolved = ""
        if card:
            # Public facts the news desk found earlier — not the desk's own record.
            shown: dict[str, Any] = {k: str(card.get(k) or "")[:300] for k in _CARD_PROPS
                                     if card.get(k) and k != "promoters_and_directors"}
            people = card.get("promoters_and_directors")
            if isinstance(people, list) and people:
                shown["promoters_and_directors"] = [str(p)[:120] for p in people][:12]
            resolved = ("\n\nWHICH COMPANY THIS IS, AS THE NEWS DESK WORKED OUT EARLIER FROM PUBLIC "
                        "SOURCES (not confirmed by the desk; below high confidence it is a lead)\n"
                        + json.dumps(shown, ensure_ascii=False, indent=1))
        return ("TRACKED COMPANY (public facts)\n"
                + json.dumps(public_profile(firm), ensure_ascii=False, indent=1) + resolved
                + "\n\nEVENTS ALREADY REPORTED TO THE DESK FOR THIS COMPANY\n"
                + (json.dumps(known, ensure_ascii=False, indent=1) if known else "none"))

    async def read(self, ledger: dict[str, Any], firm: dict[str, Any], article: dict[str, Any],
                   events: list[dict[str, Any]]) -> dict[str, Any]:
        """The verdict on one story found under a firm's name."""
        story = {"headline": str(article.get("title") or "")[:400],
                 "publisher": str(article.get("source") or ""),
                 "published": _ymd(str(article.get("when") or "")),
                 "url": str(article.get("url") or ""),
                 "snippet": str(article.get("snippet") or "")[:600]}
        # The name it was found under goes out only when it is one of the firm's public
        # names or people: a lead contact's name would tie the desk's CRM to the firm.
        profile = public_profile(firm)
        public = {str(n).casefold() for n in (
            profile.get("name"), profile.get("legal_name"), *profile.get("also_known_as", []),
            *(p["name"] for p in profile.get("directors_and_promoters", []))) if n}
        under = str(article.get("matched") or "").strip()
        if under.casefold() in public:
            story["found_under_the_name"] = under
        if article.get("official"):
            story["kind"] = f"official record ({article.get('source') or ''})"
        user = (self._context(firm, events) + "\n\nSTORY FOUND UNDER ITS NAME\n"
                + json.dumps({k: v for k, v in story.items() if v}, ensure_ascii=False, indent=1)
                + f"\n\nToday is {self._today().strftime('%Y-%m-%d')}.")
        raw, sites, _used = await self._ask(ledger, READ_TASK, user, VERDICT_SCHEMA, "verdict",
                                            effort=self.config.effort,
                                            tool_calls=self.config.read_tool_calls,
                                            x_window=None)
        ledger["read"] = int(ledger.get("read") or 0) + 1
        return self._clean(raw, sites, story["url"])

    # ------------------------------------------------------------------ searching
    async def discover(self, ledger: dict[str, Any], firm: dict[str, Any],
                       events: list[dict[str, Any]], *, stop_at_usd: float | None = None,
                       since: str | None = None) -> dict[str, Any]:
        """What the search desk found for one firm: ``items`` (each an article with its
        verdict), ``namesakes`` it set aside, ``searched`` — what it tried, ``desks`` —
        how each desk fared, ``card`` — which company the news desk worked out this is.

        The news desk goes first. If it cannot answer, the search failed and says so.
        The rating and filings desks then run side by side, told what is already found;
        one of them failing costs its findings only, and is named in ``desks``. Past
        ``stop_at_usd`` of the day's spend the other two are not asked, and say so.
        ``since`` (YYYY-MM-DD) opens the window; else the last ``discover_window_days``."""
        now = self._today()
        least = (now - timedelta(days=self.config.discover_window_days)).strftime("%Y-%m-%d")
        dfrom = min(_ymd(since or "") or least, least)
        dto = now.strftime("%Y-%m-%d")
        window = f"\n\nWINDOW: {dfrom} to {dto}. Today is {dto}."
        wanted = [d for d in self.config.discover_desks if d in DESKS] or ["news"]
        out: dict[str, Any] = {"items": [], "unlinked": 0, "namesakes": [], "searched": [],
                               "desks": {}, "card": None, "window": [dfrom, dto]}

        async def ask(desk: str, about: dict[str, Any], extra: str = "") -> None:
            spec = DESKS[desk]
            raw, sites, used = await self._ask(
                ledger, spec["task"], self._context(about, events) + extra + window,
                NEWS_SCHEMA if desk == "news" else FOUND_SCHEMA, "found",
                effort=self.config.discover_effort,
                tool_calls=max(3, round(self.config.discover_tool_calls * spec["share"])),
                x_window=(dfrom, dto) if spec["x"] else None, domains=spec["domains"])
            if desk == "news" and not used and not sites:
                # An answer from memory is not a search: nothing it says was read.
                raise AnalystError("the search desk answered without searching")
            items, unlinked = self._items(raw, sites, firm)
            out["items"] += items
            out["unlinked"] += unlinked
            out["namesakes"] += _texts(raw.get("namesakes_seen"))
            out["searched"] += [f"{desk}: {q}" for q in _texts(raw.get("searched"))]
            out["desks"][desk] = {"ok": True, "found": len(items)}
            card = raw.get("identity_card")
            if desk == "news" and isinstance(card, dict):
                people = card.get("promoters_and_directors")
                card = {k: str(card.get(k) or "").strip()[:300] for k in _CARD_PROPS}
                card["promoters_and_directors"] = [
                    str(p).strip()[:120] for p in (people if isinstance(people, list) else [])
                    if str(p or "").strip()][:12]
                if card["confidence"] not in ("high", "medium", "low"):
                    card["confidence"] = "low"
                if card["legal_name"]:
                    out["card"] = card

        about = firm
        if "news" in wanted:
            await ask("news", firm)
            if out["card"]:
                about = {**firm, "card": out["card"]}
        have = ""
        if out["items"]:
            have = ("\n\nALREADY FOUND BY THE NEWS DESK (do not report these again unless you "
                    "read a later stage)\n" + json.dumps(
                        [{"what": it["verdict"]["what"][:240], "stage": it["verdict"]["stage"][:80]}
                         for it in out["items"]], ensure_ascii=False, indent=1))

        async def side(desk: str) -> None:
            if stop_at_usd is not None and float(ledger.get("usd") or 0) >= stop_at_usd:
                out["desks"][desk] = {"ok": False, "note": "not asked: the search desk's "
                                                           "share of today's budget is spent"}
                return
            try:
                await ask(desk, about, have)
            except AnalystError as exc:
                out["desks"][desk] = {"ok": False, "note": str(exc)[:200]}

        await asyncio.gather(*(side(d) for d in wanted if d != "news"))
        ledger["searched"] = int(ledger.get("searched") or 0) + 1
        out["namesakes"], out["searched"] = out["namesakes"][:12], out["searched"][:30]
        return out

    def _items(self, raw: dict[str, Any], sites: set[str], firm: dict[str, Any],
               ) -> tuple[list[dict[str, Any]], int]:
        """A desk's findings as articles with their verdicts, and how many it gave
        without a web link (counted, never filed)."""
        items: list[dict[str, Any]] = []
        unlinked = 0
        found = raw.get("items")
        for it in found if isinstance(found, list) else []:
            if not isinstance(it, dict) or not str(it.get("headline") or "").strip():
                continue
            url = str(it.get("url") or "").strip()
            try:
                verdict = self._clean(it, sites, url)
            except AnalystError:
                continue
            if verdict["bucket"] == "REJECT":
                continue
            if not url.startswith(("http://", "https://")):
                # A found item IS its link. Without a web link there is nothing to
                # check and nothing safe to show.
                unlinked += 1
                continue
            # One whose link is not on a site the desk opened is kept for a person to
            # check, never presented as established.
            if _site(_host(url)) not in sites:
                hold(verdict, "the search desk gave this link but it was not "
                              "among the pages it opened — check it")
            elif not verdict["evidence_url"]:
                verdict["evidence_url"] = url
            items.append({
                "title": str(it["headline"]).strip()[:400], "url": url,
                "source": str(it.get("publisher") or "").strip()[:80],
                "when": re.sub(r"\D", "", _ymd(str(it.get("published") or ""))),
                "snippet": verdict["what"], "via": "Analyst search",
                "matched": str(firm.get("name") or ""), "verdict": verdict})
        return items, unlinked


def _texts(value: Any) -> list[str]:
    return [str(v)[:400] for v in value][:10] if isinstance(value, list) else []


# The most kept of any free-text field in a verdict (an agent's words, stored per story).
TEXT_MAX = 2000


def cut_note(verdict: dict[str, Any]) -> str:
    """What ``clean_verdict`` cut, in words for the agent's answer; "" when nothing."""
    cut = verdict.get("cut") or {}
    return "; ".join(f"{k} cut to {TEXT_MAX:,} of {n:,} characters"
                     for k, n in sorted(cut.items()))


def clean_verdict(raw: dict[str, Any], sites: set[str], story_url: str = "",
                  model: str = "") -> dict[str, Any]:
    """A verdict as PULSE keeps it: the model's own words, checked. An unknown
    bucket is an error (never a guessed colour); a link not on a site the model
    opened is removed and said to be."""
    bucket = str(raw.get("bucket") or "")
    if bucket not in BUCKETS:
        raise AnalystError("the analyst's verdict had no bucket")
    v: dict[str, Any] = {k: raw.get(k) for k in _VERDICT_PROPS}
    cut: dict[str, int] = {}
    for k, spec in _VERDICT_PROPS.items():
        if spec.get("type") == "string":
            v[k] = str(v[k] or "").strip()
            if "enum" in spec and v[k] not in spec["enum"]:
                v[k] = _IF_UNSAID[k]
            elif len(v[k]) > TEXT_MAX:
                # An agent's free text is kept to a bound — and what was cut is said.
                cut[k] = len(v[k])
                v[k] = v[k][:TEXT_MAX]
    if cut:
        v["cut"] = cut
    if not isinstance(v["amount_inr_crore"], int | float) or isinstance(
            v["amount_inr_crore"], bool):
        v["amount_inr_crore"] = None
    v["event_date"], v["first_public_date"] = _ymd(v["event_date"]), _ymd(
        v["first_public_date"])
    if bucket == "REJECT" and v["reject_code"] not in REJECT_CODES:
        v["reject_code"] = "NAMESAKE" if v["identity"] == "namesake" else "NOT_ADVERSE"
    if bucket in ("UGLY", "BAD") and v["link"] in _GROUP_LINKS:
        # A parent's insolvency is not the borrower's. The model is told so; this
        # holds it to that, and keeps how grave it read the event.
        v["read_as"] = bucket
        bucket = "GROUP"
    v["bucket"] = bucket
    link = v["evidence_url"]
    if link:
        site = _site(_host(link))
        if not link.startswith(("http://", "https://")) or (
                site not in sites and site != _site(_host(story_url))):
            v["evidence_url"] = ""
            v["evidence_note"] = "the link the analyst gave was not on a page it opened"
    v["model"] = model
    return v


# ------------------------------------------------------------- a verdict, applied
def late_find(verdict: dict[str, Any], article: dict[str, Any], today: datetime) -> bool:
    """First public more than two days before the run — by the reader's date, else the
    source's."""
    first = verdict.get("first_public_date") or _ymd(str(article.get("when") or ""))
    if not first:
        return False
    return datetime.strptime(first, "%Y-%m-%d").date() < (today - timedelta(
        days=LATE_AFTER_DAYS)).date()


def place_event(events: list[dict[str, Any]], verdict: dict[str, Any], article: dict[str, Any],
                today: datetime) -> tuple[str, str]:
    """Match a verdict to the firm's remembered events and update that memory.
    Answers (the event's key, the tag): REPEAT — the desk has this event and the story
    adds nothing; UPDATE — it has the event and its state changed; LATE FIND / NEW — it
    did not have it. ``events`` is the firm's list in the monitor's store, changed in
    place."""
    stamp = today.strftime("%Y-%m-%d")
    url = str(article.get("url") or "")
    known = {str(e.get("key")): e for e in events}
    same = known.get(str(verdict.get("same_event") or ""))
    novelty = str(verdict.get("novelty") or "new")
    if same is not None and same.get("type") and verdict.get("event_type") and same.get(
            "type") != verdict.get("event_type"):
        # It cites an event of another kind (a resignation against a show-cause notice):
        # not the same event, whatever it was called.
        same, novelty = None, "new"
    if same is None:
        key = event_key(verdict.get("event_type", ""), verdict.get("matter_id", ""),
                        verdict.get("what", ""))
        # The reader described a matter the desk has in the same words, without citing
        # it. The search desk's items always arrive this way — they cannot cite each other.
        same = known.get(key)
        if same is None:
            novelty = "new"
        elif novelty == "new":
            # A repeat only when nothing the desk tracks has moved. A later stage at the
            # same grade (admitted, then liquidation) and a move in the firm's favour
            # (filed, then dismissed) are both changes: noise beats a lost update.
            moved = (_slug(verdict.get("stage", "")) != _slug(str(same.get("stage") or ""))
                     or verdict.get("bucket") != same.get("bucket"))
            novelty = "update" if moved else "repeat"
            if moved:
                verdict["what_new"] = verdict.get("what_new") or (
                    f"stage now “{verdict.get('stage') or 'not stated'}” "
                    f"(was “{same.get('stage') or 'not stated'}”)")
    if same is not None and novelty != "update" and _RANK.get(
            str(verdict.get("bucket")), 9) < _RANK.get(str(same.get("bucket")), 9):
        # Called a repeat, yet graver than what the desk was told: never swallowed.
        novelty = "update"
        verdict["what_new"] = verdict.get("what_new") or (
            f"now read as {verdict.get('bucket')}, was {same.get('bucket')}: "
            f"{verdict.get('what') or ''}")
    if same is not None:
        same["reports"] = int(same.get("reports") or 1) + 1
        same["last"] = stamp
        if url and url not in (same.get("urls") or []):
            same["urls"] = [*(same.get("urls") or []), url][-10:]
        if novelty != "update":
            return str(same["key"]), "REPEAT"
        same.update(stage=verdict.get("stage") or same.get("stage"),
                    what=verdict.get("what") or same.get("what"),
                    bucket=verdict.get("bucket"),
                    date=verdict.get("event_date") or same.get("date"))
        return str(same["key"]), "UPDATE"
    events.append({"key": key, "type": verdict.get("event_type"),
                   "matter": verdict.get("matter_id"), "stage": verdict.get("stage"),
                   "what": verdict.get("what"), "bucket": verdict.get("bucket"),
                   "date": verdict.get("event_date"), "first": stamp, "last": stamp,
                   "reports": 1, "urls": [url] if url else []})
    del events[:-EVENTS_KEPT_PER_FIRM]
    return key, "LATE FIND" if late_find(verdict, article, today) else "NEW"


def hold(verdict: dict[str, Any], note: str) -> None:
    """Hold a reading whose link could not be confirmed: VERIFY, with the reason, and the
    bucket its reader gave kept as ``claimed``. Overwriting it filed every order win with
    an unopenable link as BAD (cipher-test, 19 Dec)."""
    if verdict["bucket"] != "VERIFY":
        verdict["claimed"] = verdict["bucket"]
    verdict["bucket"] = "VERIFY"
    verdict["evidence_note"] = note


def colour_of(verdict: dict[str, Any]) -> tuple[str, str]:
    """(severity, category) of a reading. Good news held for its link stays good news,
    marked unconfirmed; anything else held is amber until someone settles it."""
    if verdict["bucket"] == "VERIFY" and verdict.get("claimed") in _GOOD_CLAIMS:
        return "GOOD", "unconfirmed"
    return SEVERITY_OF[verdict["bucket"]]


def apply_verdict(article: dict[str, Any], verdict: dict[str, Any], *, key: str,
                  tag: str) -> dict[str, Any]:
    """The article as it is filed once read: the radar's colour from the analyst's
    bucket, and the reading itself under ``analyst`` for the screen and the digest."""
    severity, category = colour_of(verdict)
    reading = {k: v for k, v in {
        "bucket": verdict["bucket"], "read_as": verdict.get("read_as"), "tag": tag,
        "event_key": key,
        "identity": verdict.get("identity"), "identity_basis": verdict.get("identity_basis"),
        "subject": verdict.get("subject_entity"), "link": verdict.get("link"),
        "link_note": verdict.get("link_note"), "role": verdict.get("role"),
        "event_type": verdict.get("event_type"), "matter": verdict.get("matter_id"),
        "stage": verdict.get("stage"), "outcome": verdict.get("outcome"),
        "what": verdict.get("what"), "meaning": verdict.get("meaning"),
        "next": verdict.get("next"), "what_new": verdict.get("what_new") if tag == "UPDATE" else "",
        "amount": verdict.get("amount_as_published"),
        "amount_cr": verdict.get("amount_inr_crore"),
        "amount_status": verdict.get("amount_status"),
        "india_perimeter": verdict.get("india_perimeter"),
        "event_date": verdict.get("event_date"),
        "first_public": verdict.get("first_public_date"),
        "evidence_url": verdict.get("evidence_url"),
        "evidence_note": verdict.get("evidence_note"), "read": verdict.get("read"),
        "confidence": verdict.get("confidence"),
        "confidence_reason": verdict.get("confidence_reason"), "model": verdict.get("model"),
        # A post on LinkedIn, X …: where it was, its words, and a red held at amber.
        "channel": verdict.get("channel"), "quote": verdict.get("quote"),
        "capped_from": verdict.get("capped_from"), "claimed": verdict.get("claimed"),
    }.items() if v not in (None, "", "n.a.")}
    out = {**article, "severity": severity, "category": category, "analyst": reading}
    out.pop("verdict", None)
    out.pop("reason", None)      # the rules' context sentence; the reading replaces it
    return out


def not_read(article: dict[str, Any], why: str) -> dict[str, Any]:
    """A story filed by the rules alone, saying the analyst did not read it and why."""
    return {**article, "analyst": {"read": "not_read", "why": why[:200]}}


def today_ledger(tenant_state: dict[str, Any], day: str) -> dict[str, Any]:
    """The tenant's analyst ledger for ``day`` (``YYYY-MM-DD`` on the desk's clock), a
    fresh one when the day has turned. Yesterday's totals are kept beside it."""
    ledger = tenant_state.get("analyst")
    if not isinstance(ledger, dict) or ledger.get("day") != day:
        if isinstance(ledger, dict) and ledger.get("day"):
            tenant_state["analyst_yesterday"] = {
                k: ledger.get(k) for k in ("day", "usd", "calls", "read", "searched", "filed",
                                           "rejected", "repeats", "not_read")}
        ledger = {"day": day, "usd": 0.0, "calls": 0, "read": 0, "searched": 0, "filed": 0,
                  "rejected": 0, "repeats": 0, "not_read": 0, "deep": 0, "asked": 0}
        tenant_state["analyst"] = ledger
    return ledger


def remember_judged(tenant_state: dict[str, Any], key: str, firm: dict[str, Any],
                    article: dict[str, Any], code: str, why: str, *, keep: int = 20000,
                    ) -> None:
    """A story the reader set aside — a namesake, a repeat, routine news — kept with its
    reason so it is not read (or paid for) again, and so the desk can see what was set
    aside and why. Not filed in the Register: these are not findings."""
    judged = tenant_state.setdefault("judged", {})
    judged[key] = {"at": time.time(), "code": code, "why": str(why or "")[:300],
                   "rules": str(article.get("severity") or ""),
                   "firm": str(firm.get("name") or "")[:120],
                   "title": str(article.get("title") or "")[:200],
                   "url": str(article.get("url") or "")[:400]}
    if len(judged) > keep:
        for k in sorted(judged, key=lambda k: judged[k]["at"])[:len(judged) - keep]:
            del judged[k]
