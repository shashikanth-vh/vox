"""The news sweep by e-mail: a scheduled task in the Grok app (a monthly plan, nothing
billed per question) searches a list of firms each day and e-mails its answer; the
mailbox reader hands any e-mail carrying the sweep block to the news monitor.

PULSE writes the task's prompt (``task_prompt``): the firms in public terms, each with a
short code (``ref_of``) that ties an answer back to the firm without the Register's ids
leaving; the desk's method, from the analyst's own rules; and the answer's form — one
JSON object per line between two marker lines. One object per line survives what mail
does to text (wrapping, HTML): a line that does not parse costs that finding only, and
is counted.

The sweep is the search; PULSE stays the judge of record. Every link is opened by PULSE
(``bot.check_link``), findings go through the event memory and filing the analyst's own
do, and a firm the answer does not mention is NOT marked searched.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from app.news import analyst as ana

SOURCE = "Grok task"           # how its findings are labelled on the screen and the digest
BEGIN = "PRISM-NEWS v1 BEGIN"
END = "PRISM-NEWS v1 END"
_REF_RX = re.compile(r"^P[0-9A-F]{6}$")
# A firm per line in the prompt; more than this and a daily task skims rather than searches.
PART_SIZE = 40


def ref_of(entity_id: str) -> str:
    """A firm's code in the prompt: stable, short, and not the Register's id."""
    return "P" + hashlib.sha256(str(entity_id).encode()).hexdigest()[:6].upper()


def _firm_line(firm: dict[str, Any]) -> str:
    p = ana.public_profile(firm)
    bits = [p.get("legal_name") if p.get("legal_name") != p.get("name") else "",
            p.get("sector", ""), ", ".join(x for x in (p.get("city"), p.get("state")) if x),
            ("CIN " + p["cin"]) if p.get("cin") else "", p.get("website", "")]
    aka = p.get("also_known_as") or []
    people = [d["name"] for d in p.get("directors_and_promoters") or []]
    line = f"{ref_of(str(firm['id']))} | {p.get('name')}"
    extra = "; ".join(b for b in bits if b)
    if extra:
        line += f" | {extra}"
    if aka:
        line += f" | also known as {', '.join(aka)}"
    if people:
        line += f" | promoters/directors: {', '.join(people)}"
    return line


def task_prompt(firms: list[dict[str, Any]], *, part: int, size: int, days: int,
                ) -> tuple[str, int]:
    """(the prompt for part ``part`` of the book, how many parts there are). Firms in a
    stable order (by code), so a part is the same firms every day."""
    ordered = sorted(firms, key=lambda f: ref_of(str(f["id"])))
    parts = max(1, -(-len(ordered) // size))
    part = min(max(1, part), parts)
    chunk = ordered[(part - 1) * size: part * size]
    window = ("the last 2 days (today and yesterday)" if days <= 2
              else f"the last {days} days")
    fields = ", ".join(k for k in ana._VERDICT_PROPS if k not in (
        "same_event", "novelty", "what_new", "evidence_url", "read"))
    text = f"""PRISM NEWS SWEEP — part {part} of {parts} ({len(chunk)} companies)

You are the search desk of a lender in India that finances climate and cleantech
companies. Search the web and X for news about EACH company below published in
{window}, and judge it by the desk's rules. Search under the legal name as well as the
trading name, and under each promoter's and director's name. Search in English, in Hindi
and in the language of the company's state. Check the rating agencies' own sites (CRISIL,
ICRA, CARE, India Ratings, Acuite) and the exchanges, SEBI, NCLT and IBBI.

THE DESK'S RULES
{ana.RULES}

COMPANIES (code | name | public facts)
{chr(10).join(_firm_line(f) for f in chunk)}

HOW TO ANSWER
Write a short readable summary first if you like. Then END the answer with this block,
exactly — the lender's system reads it, so keep to it:

{BEGIN}
<one JSON object per line, one line per event found>
<one line {{"ref": "<code>", "nothing": true}} for each company you searched and found nothing on>
{END}

Each event line is a single-line JSON object with: "ref" (the company's code above),
"headline", "url" (the page you read — a real link you opened, never invented),
"publisher", "published" (YYYY-MM-DD), and the verdict fields of the rules: {fields}.
Use the rules' words for the choices (bucket UGLY/BAD/GROUP/WATCH/POSITIVE/VERIFY/SCREENED/
REJECT and so on). Leave out namesakes and anything you would bucket SCREENED or REJECT.
One line per event, the best source you read; at most 5 lines per company. A company you
could not search gets no line at all — never write "nothing" for a company you did not
search. Never write a line break inside an object.
"""
    return text, parts


def _between(text: str) -> list[str] | None:
    """The block's lines, or None when the e-mail carries no block."""
    start = text.find(BEGIN)
    if start < 0:
        return None
    end = text.find(END, start)
    body = text[start + len(BEGIN): end if end >= 0 else len(text)]
    return body.splitlines()


def read_block(text: str) -> dict[str, Any] | None:
    """The sweep in an e-mail: ``events`` (objects by line), ``nothing`` (codes searched
    with nothing found), ``broken`` (lines that did not parse — counted, never guessed
    at), ``truncated`` (no end marker). None when the text carries no block."""
    lines = _between(text)
    if lines is None:
        return None
    events: list[dict[str, Any]] = []
    nothing: list[str] = []
    broken = 0
    pending = ""
    for raw in lines:
        line = raw.strip().strip("`").strip()
        if not line and not pending:
            continue
        if pending and line.startswith("{"):
            broken += 1             # the line before never closed: that finding is lost
            pending = ""
        # A mail client may have wrapped a long line: carry it on until it parses.
        pending = f"{pending} {line}".strip() if pending else line
        if not pending.startswith("{"):
            broken += 1 if pending else 0
            pending = ""
            continue
        try:
            obj = json.loads(pending)
        except ValueError:
            if len(pending) > 20_000:
                broken += 1
                pending = ""
            continue
        pending = ""
        if not isinstance(obj, dict):
            broken += 1
            continue
        ref = str(obj.get("ref") or "").strip().upper()
        if not _REF_RX.match(ref):
            broken += 1
            continue
        if obj.get("nothing") is True:
            nothing.append(ref)
        else:
            events.append({**obj, "ref": ref})
    if pending:
        broken += 1
    return {"events": events, "nothing": list(dict.fromkeys(nothing)), "broken": broken,
            "truncated": END not in text}

