"""Email a news digest — the desk's own reading, in their inbox.

SMTP settings come from the environment (``PULSE_SMTP_*``); nothing is read from a file
checked into the repo, and a blank user/password simply DISABLES email — search keeps
working, and every route says plainly that email is not configured rather than failing in
a way that reads like a bug.

Ported from the desk's atlas_serve.py, including the two details that took a real outage
to learn: the envelope-from must be a bare address (Brevo and other relays reject a
display-name string there) while the header From may carry the friendly name, and every
message goes out as BOTH plain text and HTML so a text-only client is not handed markup.
"""

from __future__ import annotations

import html as _html
import re
import smtplib
import ssl
from dataclasses import dataclass
from datetime import date, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, parseaddr
from typing import Any

from evam_backend_core.logging import get_logger

log = get_logger("pulse.mailer")

_SEV_COLOR = {"GOOD": "#2E7D4F", "BAD": "#C98A1B", "UGLY": "#B3432B",
               "POLICY": "#1F6FA8"}


@dataclass(frozen=True)
class SmtpConfig:
    host: str = ""
    port: int = 587
    user: str = ""
    password: str = ""
    sender: str = ""
    from_name: str = ""

    @property
    def ready(self) -> bool:
        """Email is OFF unless a host, a login and a key are all present. Half-configured
        is treated as off, not as an error to discover at send time."""
        return bool(self.host and self.user and self.password)


# Ordered most-serious first: a firm's card is coloured by its worst article, and the
# digest leads with the firms carrying the most UGLY news.
_SEV_RANK = {"UGLY": 0, "BAD": 1, "POLICY": 2, "GOOD": 3}
_NAVY, _MUTED, _RULE = "#1B2A4A", "#5F6E76", "#E6EAEE"
_FONT = "font-family:Segoe UI,Helvetica,Arial,sans-serif"
_OLDER_GRACE_DAYS = 7
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _day(stamp: str) -> str:
    """'20261009' or '2026-10-09' -> '9 Oct 2026'; anything else is shown as given."""
    digits = re.sub(r"\D", "", stamp or "")[:8]
    if len(digits) != 8 or not 1 <= int(digits[4:6]) <= 12:
        return stamp or ""
    return f"{int(digits[6:])} {_MONTHS[int(digits[4:6]) - 1]} {digits[:4]}"


def _span(dfrom: str, dto: str) -> str:
    return f"{_day(dfrom)} to {_day(dto)}" if dfrom or dto else "last 3 months"


def _counts(articles: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for a in articles:
        sev = a.get("severity") or "GOOD"
        out[sev] = out.get(sev, 0) + 1
    return out


def _chip(sev: str, label: str | None = None) -> str:
    colour = _SEV_COLOR.get(sev, _SEV_COLOR["GOOD"])
    return (f'<span style="display:inline-block;background:{colour};color:#fff;'
            'font-size:10px;font-weight:700;letter-spacing:.4px;padding:2px 7px;'
            f'border-radius:9px;white-space:nowrap">{_html.escape(label or sev)}</span>')


def _tally(counts: dict[str, int]) -> str:
    """'1 UGLY · 2 BAD', most serious first, each count in its severity colour."""
    return " &middot; ".join(
        f'<span style="color:{_SEV_COLOR.get(sev, _MUTED)};font-weight:700">{n} {sev}</span>'
        for sev, n in sorted(counts.items(), key=lambda kv: _SEV_RANK.get(kv[0], 9)))


# Words that say nothing about WHICH story a headline tells.
_STOP = frozenset("""
about after again against also amid among before being below between could during
first from have into more most news over report reports said says than that their
them then there these they this those under until very what when where which while
will with would year years over says said into onto amid amidst week weeks today
""".split())


def _stems(title: str, skip: set[str]) -> set[str]:
    """The content words of a headline, cut to five letters so "targets" and
    "targeted" agree. The firm's own name is skipped: every one of its headlines
    shares that, and it says nothing about which story is which."""
    return {w[:5] for w in re.findall(r"[a-z]+", (title or "").lower())
            if len(w) >= 4 and w not in _STOP and w not in skip}


def stories(articles: list[dict[str, Any]], name: str = "") -> list[list[dict[str, Any]]]:
    """Group headlines that tell the same story: two that share two or more content
    words are joined, and joins chain ("arrested" links to "bail" through a third).
    Input order is kept, so the first of each group is its lead."""
    skip = set(re.findall(r"[a-z]+", name.lower()))
    stems = [_stems(a.get("title", ""), skip) for a in articles]
    # Where the analyst read the stories, ITS event decides: two reports of one event
    # are one item whatever their headlines say, and two events are two.
    events = [str((a.get("analyst") or {}).get("event_key") or "") for a in articles]
    parent = list(range(len(articles)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(articles)):
        for j in range(i):
            same = (events[i] == events[j] if events[i] and events[j]
                    else len(stems[i] & stems[j]) >= 2)
            if same:
                parent[root(i)] = root(j)
    groups: dict[int, list[dict[str, Any]]] = {}
    for i, a in enumerate(articles):
        groups.setdefault(root(i), []).append(a)
    return [_latest_first(g) for g in groups.values()]


def _latest_first(group: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reports of ONE event the analyst read lead with its latest state, not its
    gravest: "admitted" a week ago must not sit above "admission stayed" yesterday.
    Headline-matched groups keep their order (most serious first)."""
    if len(group) < 2 or not all((a.get("analyst") or {}).get("event_key") for a in group):
        return group
    newest = max(group, key=lambda a: (re.sub(r"\D", "", str(a.get("when") or ""))[:8],
                                       (a.get("analyst") or {}).get("tag") == "UPDATE"))
    return [newest, *(a for a in group if a is not newest)]


def anchor_of(term: str) -> str:
    """A stable in-email anchor for a firm's card."""
    return "firm-" + (re.sub(r"[^a-z0-9]+", "-", (term or "").lower()).strip("-") or "x")


_NATURE = {"allegation": "Allegation", "action": "Action taken", "outcome": "Outcome",
           "report": "Report"}


def evidence_line(a: dict[str, Any]) -> str:
    """"Allegation · pending · SEBI · Rs 120 crore" — what the story asserts, so the
    reader tells a probe from an order before opening it. Official records say so.
    Empty when there is no reading (a win, or a story found before readings existed)."""
    ev = a.get("evidence") or {}
    if not ev:
        return ""
    bits = [("Official record — " if ev.get("basis") == "official record" else "")
            + _NATURE.get(str(ev.get("nature")), str(ev.get("nature") or "").title())]
    if ev.get("favourable"):
        bits.append("in the firm's favour")
    elif ev.get("stage") and ev["stage"] != "unknown":
        bits.append(str(ev["stage"]))
    bits += [str(f) for f in ev.get("forums") or []][:2]
    if ev.get("amount"):
        bits.append(str(ev["amount"]))
    return (f'<div style="color:#5A4A1F;font-size:11.5px;margin-top:2px">'
            f'{_html.escape(" · ".join(b for b in bits if b))}</div>')


_BUCKET_LABEL = {"GROUP": "GROUP", "WATCH": "WATCH"}
_LINK_WORDS = {"parent": "its parent", "subsidiary": "its subsidiary",
               "sister": "a sister company", "shareholder": "its shareholder",
               "guarantor": "its guarantor", "offtaker": "its offtaker",
               "promoter": "its promoter", "counterparty": "a counterparty"}
_ROLE_WORDS = {"petitioner_creditor": "the firm is the creditor, not the debtor",
               "complainant_victim": "the firm is the complainant",
               "impersonated": "the firm's name was used by others; it is not accused",
               "respondent": "the firm is the respondent", "accused": "the firm is accused"}


def bot_badge(a: dict[str, Any], small: bool = False) -> str:
    """A story an outside search agent found, not PULSE's own search: a filled tag
    before its headline — purple GROK BOT / GROK TASK, rust CLAUDE — so the desk sees at
    a glance whose find it is. Empty for PULSE's own stories."""
    via = str(a.get("via") or "")
    if via.startswith("Claude "):
        label, color = "CLAUDE", _CLAUDE_COLOR
    elif via.startswith("Grok "):
        label = "GROK TASK" if via.startswith("Grok task") else "GROK BOT"
        color = _BOT_COLOR
    else:
        return ""
    size = "9px" if small else "10px"
    return (f'<span style="display:inline-block;background:{color};color:#fff;'
            f'font-size:{size};font-weight:700;letter-spacing:.6px;padding:1px 6px;'
            f'border-radius:3px;margin-right:6px;vertical-align:2px">{label}</span>')


_BOT_COLOR = "#5B3FA0"
_CLAUDE_COLOR = "#B4532A"


def chip_label(a: dict[str, Any]) -> str | None:
    """GROUP and WATCH are amber like BAD, and say which amber they are."""
    return _BUCKET_LABEL.get(str((a.get("analyst") or {}).get("bucket") or ""))


def analyst_block(a: dict[str, Any]) -> str:
    """The analyst's reading of a story, under its headline: what happened in stage
    wording, what it means for a lender, one thing to do next — with who the event
    happened to when that is not the firm itself. A story it could not read says so,
    so a rules-only colour is never taken for a reading."""
    r = a.get("analyst") or {}
    if not r:
        return ""
    if r.get("read") == "not_read":
        return (f'<div style="color:{_MUTED};font-size:11.5px;margin-top:3px">Graded by the '
                f'headline only &mdash; not read by the analyst ({_html.escape(str(r.get("why") or ""))})'
                '.</div>')
    if not r.get("bucket"):
        return ""
    esc = _html.escape
    head = []
    if r.get("tag") in ("UPDATE", "LATE FIND"):
        head.append(f'<b style="color:#8A4B0F">{esc(r["tag"])}</b>')
    subject, link = str(r.get("subject") or ""), str(r.get("link") or "")
    if link in _LINK_WORDS and subject:
        head.append(f'About <b>{esc(subject)}</b>, {_LINK_WORDS[link]}')
    if r.get("role") in _ROLE_WORDS:
        head.append(esc(_ROLE_WORDS[r["role"]]))
    if r.get("stage"):
        head.append(esc(str(r["stage"])))
    if r.get("amount_status") == "under_verification":
        head.append(f'amount under verification ({esc(str(r.get("amount") or ""))})')
    elif r.get("amount"):
        head.append(esc(str(r["amount"])))
    if r.get("india_perimeter") in ("included", "excluded", "undisclosed"):
        head.append(f'India perimeter {esc(r["india_perimeter"])}')
    if r.get("identity") == "unconfirmed":
        head.append("identity to confirm")
    if r.get("read") == "headline_only":
        head.append("judged from the headline — the page could not be opened")
    if int(a.get("reports") or 0) > 1:
        head.append(f'{int(a["reports"])} reports of this event')
    lines = [" &middot; ".join(head)] if head else []
    what = str(r.get("what_new") or "") if r.get("tag") == "UPDATE" else ""
    for label, text in (("New", what), ("What", r.get("what")), ("Evam", r.get("meaning")),
                        ("Next", r.get("next"))):
        if text:
            lines.append(f'<b>{label}:</b> {esc(str(text))}')
    if r.get("evidence_url"):
        lines.append(f'<a href="{esc(str(r["evidence_url"]))}" style="color:{_NAVY}">'
                     'the page the analyst read</a>')
    elif r.get("evidence_note"):
        lines.append(esc(str(r["evidence_note"])))
    return ('<div style="margin-top:5px;padding:6px 9px;background:#F6F8FA;border-radius:5px;'
            'color:#2B3440;font-size:12px;line-height:1.5">'
            + "<br>".join(lines) + '</div>')


def firm_card(term: str, articles: list[dict[str, Any]],
              dfrom: str = "", dto: str = "", *, anchor: str = "") -> str:
    """One firm: its NAME is the headline of the card, the stories sit under it.

    The card's left edge carries the colour of the worst article, so a scan down the
    email finds the serious ones without reading. Several outlets carrying one story
    show as ONE item — the most serious, newest headline — with the other reports
    listed small beneath it ("Satyendar Jain arrested" arrived as seven items). A
    story published before the window (search engines resurface old pieces) is
    marked as older rather than passed off as this week's news. An article found
    through one of the firm's key people names that person above the headline.
    ``anchor`` makes the card a target for the contents line, with a way back up."""
    # Most serious first; within a severity, what is NEW since the last email first.
    arts = sorted(articles, key=lambda a: (_SEV_RANK.get(a.get("severity", ""), 9),
                                           a.get("new") is False,
                                           -int(re.sub(r"\D", "", a.get("when") or "")[:8] or 0)))
    counts = _counts(arts)
    worst = min(counts, key=lambda s: _SEV_RANK.get(s, 9)) if counts else "GOOD"
    # Search engines date by first seen and lag a few days, so a piece a week before
    # the window is ordinary; older than that, it is an old story resurfacing.
    floor = re.sub(r"\D", "", dfrom or "")[:8]
    if len(floor) == 8:
        floor = (date(int(floor[:4]), int(floor[4:6]), int(floor[6:]))
                 - timedelta(days=_OLDER_GRACE_DAYS)).strftime("%Y%m%d")

    def is_older(a: dict[str, Any]) -> bool:
        when = re.sub(r"\D", "", a.get("when") or "")[:8]
        return bool(floor and when and when < floor)

    def meta(a: dict[str, Any], with_via: bool = True) -> str:
        out = " &middot; ".join(x for x in (
            _html.escape(a.get("source", "")),
            f'via {_html.escape(a["via"])}' if with_via and a.get("via") else "",
            _html.escape(_day(a.get("when", "")))) if x)
        # Found under a name other than the card's own (a short name, or an analyst's
        # news name): said, so a namesake ("nSure.ai" for NSure Energy) is seen as one.
        found = str(a.get("matched") or "")
        if found and not a.get("about") and found.casefold() != term.split(" · ")[0].casefold():
            out += (f' &middot; <span style="color:#1F6FA8">found as '
                    f'&ldquo;{_html.escape(found)}&rdquo;</span>')
        if is_older(a):
            out += ' &middot; <span style="color:#8A6D1F;font-weight:600">older story</span>'
        if a.get("new") is False:
            out += f' &middot; <span style="color:{_MUTED}">sent before</span>'
        return out

    groups = stories(arts, term)
    rows = []
    for group in groups:
        a, rest = group[0], group[1:]
        also = ""
        if rest:
            also = (f'<div style="margin-top:6px;padding-left:10px;border-left:2px solid {_RULE}">'
                    f'<div style="color:{_MUTED};font-size:11px;font-weight:700;'
                    f'margin-bottom:2px">{len(rest)} more report{"" if len(rest) == 1 else "s"}'
                    ' of this story</div>'
                    + "".join(
                        '<div style="font-size:12px;line-height:1.4;margin:2px 0">'
                        + bot_badge(r, small=True)
                        + f'<a href="{_html.escape(r.get("url", ""))}" style="color:{_NAVY};'
                        f'text-decoration:none">{_html.escape(r.get("title", ""))}</a>'
                        f' <span style="color:{_MUTED}">&middot; {meta(r, False)}</span></div>'
                        for r in rest) + '</div>')
        rows.append(
            '<tr><td style="padding:10px 0 10px 0;border-top:1px solid ' + _RULE + ';'
            'vertical-align:top;width:58px">' + _chip(a.get("severity", "GOOD"), chip_label(a))
            + '</td>'
            '<td style="padding:10px 0;border-top:1px solid ' + _RULE + '">'
            + (f'<div style="color:#1F6FA8;font-size:11px;font-weight:700;'
               f'letter-spacing:.3px;margin-bottom:2px">{_html.escape(a["about"])}</div>'
               if a.get("about") else '')
            + ('<span style="display:inline-block;background:#C0392B;color:#fff;'
               'font-size:10px;font-weight:700;letter-spacing:.6px;padding:1px 6px;'
               'border-radius:3px;margin-right:6px;vertical-align:2px">NEW</span>'
               if a.get("new") else '')
            + bot_badge(a)
            + f'<a href="{_html.escape(a.get("url", ""))}" style="color:{_NAVY};'
            'text-decoration:none;font-size:14px;font-weight:600;line-height:1.35'
            + (';opacity:.75' if is_older(a) else '') + f'">{_html.escape(a.get("title", ""))}</a>'
            f'<div style="color:{_MUTED};font-size:12px;margin-top:3px">{meta(a)}</div>'
            + evidence_line(a) + analyst_block(a) + also + '</td></tr>')
    body = "".join(rows) or (
        f'<tr><td style="padding:10px 0;color:{_MUTED};border-top:1px solid {_RULE}">'
        'No articles in this window.</td></tr>')
    n, k = len(arts), len(groups)
    about_people = sum(1 for a in arts if a.get("about"))
    from_bot = sum(1 for a in arts if bot_badge(a))
    tally = (f'{k} stor{"y" if k == 1 else "ies"}'
             + (f' from {n} reports' if n != k else '')) if n else "0 articles"
    target = (f'<a name="{anchor}" id="{anchor}" style="text-decoration:none"></a>'
              if anchor else '')
    up = (f'<a href="#top" style="float:right;color:{_MUTED};font-size:11px;'
          'text-decoration:none;font-weight:400;margin-top:6px">&uarr; Top</a>'
          if anchor else '')
    return (
        f'{target}<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="border-collapse:separate;background:#fff;border:1px solid {_RULE};'
        f'border-left:4px solid {_SEV_COLOR.get(worst, _SEV_COLOR["GOOD"])};'
        'border-radius:8px;margin:0 0 14px 0"><tr><td style="padding:14px 18px 6px 18px">'
        f'<div style="{_FONT};color:{_NAVY};font-size:20px;font-weight:700;line-height:1.25">'
        f'{up}{_html.escape(term)}</div>'
        f'<div style="{_FONT};color:{_MUTED};font-size:12px;margin:4px 0 8px 0">'
        + tally + (f' &middot; {_tally(counts)}' if counts else '')
        + (f' &middot; {about_people} about its directors / promoters' if about_people else '')
        + (f' &middot; <span style="color:{_BOT_COLOR};font-weight:600">{from_bot} found by '
           'the search agents</span>' if from_bot else '')
        + '</div>'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="{_FONT};border-collapse:collapse">{body}</table>'
        '</td></tr></table>')


_ASIDE = {"NAMESAKE": "another company of the same name", "NOT_NAMED": "the firm is not named",
          "NOT_ADVERSE": "not adverse", "GROUP_UNRELATED": "a distant affiliate, unrelated",
          "UNCONFIRMED": "could not be confirmed as this firm"}


def _bot_note(bot: dict[str, Any] | None, stories: int) -> str:
    """The outside search agents' part of the digest (Claude, the Grok Bot), said apart
    from PULSE's own search: who searched how many firms, what they added, what PULSE
    already had — and, plainly, when none ran or a night fell short of the whole book, so
    a lapsed agent is not mistaken for a quiet night. Nothing when none is set up."""
    if not bot:
        return ""
    tag = (f'<span style="display:inline-block;background:{_BOT_COLOR};color:#fff;'
           'font-size:9px;font-weight:700;letter-spacing:.6px;padding:1px 5px;'
           'border-radius:3px;margin-right:6px;vertical-align:1px">SEARCH AGENTS</span>')
    amber = ('<div style="margin-top:8px;padding:8px 10px;background:#FFF6E5;'
             'border:1px solid #F0D9A8;border-radius:6px;color:#6B4E0E;font-size:12px">')
    check = (' Check the scheduled runs (Claude&rsquo;s scheduled task, the Grok Bot&rsquo;s '
             'routine) and their usage.</div>')
    if not bot.get("ran"):
        return (amber + tag + '<b>No search agent ran</b> (Claude, Grok) in this window, so '
                'this digest is PULSE&rsquo;s own search only.' + check)
    n = int(bot.get("reported") or 0)
    night = bot.get("last_night") or {}
    book, swept = int(bot.get("book") or 0), int(night.get("reported") or 0)
    short = ""
    resting = int(night.get("resting") or 0)
    if book and swept + resting < book:
        # The rule is every firm, every day: a night that fell short says so first.
        miss = book - swept - resting
        short = (amber + tag + f'<b>The search agents swept {swept} of {book} firms</b> on '
                 f'their last night ({_html.escape(str(night.get("date") or ""))}); '
                 f'<b>{miss} {"was" if miss == 1 else "were"} not swept</b> by them '
                 '(PULSE&rsquo;s own search only).' + check)
    by = {str(k): int(v or 0) for k, v in (bot.get("by") or {}).items() if v}
    who = (" (" + ", ".join(f'{_html.escape(k)} {v}' for k, v in sorted(by.items())) + ")"
           if by else "")
    parts = [f'searched {n} firm{"" if n == 1 else "s"}{who}'
             + (f', last report {_html.escape(str(bot["last"]))}' if bot.get("last") else '')
             + (f'; {resting} quiet firm{"" if resting == 1 else "s"} due on a later night'
                if resting else ''),
             f'{stories} of the stories below {"is" if stories == 1 else "are"} their finds '
             '(marked CLAUDE or GROK BOT)']
    if bot.get("already_on_file"):
        k = int(bot["already_on_file"])
        parts.append(f'{k} more they found {"was" if k == 1 else "were"} already on file '
                     'from PULSE&rsquo;s own search')
    if bot.get("held"):
        k = int(bot["held"])
        parts.append(f'{k} unconfirmed {"is" if k == 1 else "are"} held for review')
    out = (f'<div style="color:{_BOT_COLOR};font-size:12px;margin-top:6px">{tag}'
           + "; ".join(parts) + '.</div>')
    if bot.get("capped"):
        out += (f'<div style="color:{_MUTED};font-size:11px;margin-top:3px">They were '
                f'stopped at the emergency limit of {int(bot["capped"])} firms a night '
                '(PULSE_BOT_FIRMS_PER_NIGHT).</div>')
    return short + out


def _coverage_note(coverage: dict[str, Any] | None, found: int) -> str:
    """The run's coverage, said in the email: how many firms were searched, and which
    source could not be searched for how many of them, with the reason. A short digest
    must never pass for a complete one — the 13 Oct live run had Google News blocked
    for 365 of 489 firms, and the email it produced said nothing."""
    if not coverage or not coverage.get("firms"):
        return ""
    n = int(coverage["firms"])
    lines = [f'<div style="color:{_MUTED};font-size:12px">{n} firm{"" if n == 1 else "s"} '
             f'searched &middot; {found} with news to report</div>']
    warn, info = [], []
    for src, k in sorted((coverage.get("down") or {}).items(), key=lambda kv: -kv[1]):
        why = str((coverage.get("why") or {}).get(src) or "")
        if why.startswith("not asked"):
            info.append(f'{_html.escape(src)} was not asked for {k} of {n} firms '
                        f'({_html.escape(why[len("not asked: "):])}); the other sources '
                        'covered them.')
        else:
            warn.append(f'<b>{_html.escape(src)}</b> could not be searched for {k} of {n} '
                        f'firms{f" ({_html.escape(why)})" if why else ""}.')
    if warn:
        lines.append(
            '<div style="margin-top:8px;padding:8px 10px;background:#FFF6E5;'
            'border:1px solid #F0D9A8;border-radius:6px;color:#6B4E0E;font-size:12px">'
            + " ".join(warn) + ' Those firms were searched on the other sources only, so '
            'this digest may be missing news about them.</div>')
    if info:
        lines.append(f'<div style="color:{_MUTED};font-size:11px;margin-top:6px">'
                     + " ".join(info) + '</div>')
    lines.append(_bot_note(coverage.get("bot"), int(coverage.get("bot_stories") or 0)))
    held, unread = int(coverage.get("held") or 0), int(coverage.get("not_read") or 0)
    if held:
        lines.append(f'<div style="color:{_MUTED};font-size:11px;margin-top:6px">'
                     f'{held} unconfirmed or low-value item{"" if held == 1 else "s"} '
                     f'{"is" if held == 1 else "are"} held on the News Radar screen for '
                     'review, not listed here.</div>')
    aside = [j for j in coverage.get("set_aside") or [] if isinstance(j, dict)]
    if aside:
        # What the analyst turned away although the headline rules had it as adverse:
        # shown, with its reason, so a wrong call is seen by a person and not buried.
        total = int(coverage.get("set_aside_count") or len(aside))
        shown = "".join(
            f'<div style="margin-top:3px">{_html.escape(str(j.get("firm") or ""))}: '
            + (f'<a href="{_html.escape(str(j.get("url")), quote=True)}" '
               f'style="color:{_MUTED}">{_html.escape(str(j.get("title") or ""))}</a>'
               if str(j.get("url") or "").startswith(("http://", "https://"))
               else _html.escape(str(j.get("title") or "")))
            + f' &mdash; {_html.escape(_ASIDE.get(str(j.get("code")), "set aside"))}'
            + (f': {_html.escape(str(j.get("why"))[:160])}' if j.get("why") else "")
            + '</div>' for j in aside)
        lines.append(
            f'<div style="color:{_MUTED};font-size:11px;margin-top:6px">'
            f'{total} adverse-looking stor{"y was" if total == 1 else "ies were"} set aside '
            f'by the analyst and not filed'
            + (f' (the first {len(aside)} shown)' if total > len(aside) else "")
            + f' &mdash; check {"it" if total == 1 else "them"}:{shown}</div>')
    if unread:
        lines.append(f'<div style="color:#6B4E0E;font-size:11px;margin-top:6px">'
                     f'{unread} stor{"y was" if unread == 1 else "ies were"} graded by the '
                     'headline only: the analyst could not read '
                     f'{"it" if unread == 1 else "them"} (each says why).</div>')
    return "".join(lines)


def digest_page(groups: list[tuple[str, list[dict[str, Any]]]], dfrom: str = "",
                dto: str = "", *, adverse_only: bool = False,
                coverage: dict[str, Any] | None = None) -> str:
    """The whole email: ONE masthead (brand small, the window and the totals), a
    contents line naming the firms most-serious first — each a link to its card, and
    each card a link back up — then a card per firm. The brand is said once: the
    firms are what the reader opened the email for. (In-email links work in Outlook,
    Apple Mail and most phone clients; Gmail on the web ignores them, and the
    contents line still reads as a list there.)"""
    groups = sorted(groups, key=lambda g: (
        tuple(-_counts(g[1]).get(s, 0) for s in ("UGLY", "BAD", "POLICY")), g[0].casefold()))
    articles = [a for _, arts in groups for a in arts]
    totals = _counts(articles)
    title = "Adverse news digest" if adverse_only else "News digest"
    firms = len(groups)
    n_stories = sum(len(stories(a, t)) for t, a in groups)
    n_new = sum(1 for a in articles if a.get("new"))
    marked = any("new" in a for a in articles)
    stats = ((f'<b style="color:#C0392B">{n_new} new</b> since the last email &middot; '
              if marked else '')
             + f'{firms} firm{"" if firms == 1 else "s"} &middot; {n_stories} '
             f'stor{"y" if n_stories == 1 else "ies"}'
             + (f' from {len(articles)} reports' if len(articles) != n_stories else '')
             + (f' &middot; {_tally(totals)}' if totals else ''))
    anchors = {t: anchor_of(t) for t, _ in groups} if firms > 1 else {}
    index = ""
    if firms > 1:
        cells = [f'<span style="white-space:nowrap;display:inline-block;margin:0 14px 6px 0">'
                 f'<a href="#{anchors[t]}" style="color:{_NAVY};font-weight:600;'
                 f'text-decoration:underline;text-decoration-color:{_RULE}">{_html.escape(t)}</a> '
                 f'<span style="color:{_MUTED}">({_tally(_counts(a))})</span></span>'
                 for t, a in groups]
        index = (f'<tr><td style="background:#fff;padding:14px 22px 6px 22px;font-size:12px;'
                 f'border-bottom:1px solid {_RULE}">'
                 f'<div style="color:{_MUTED};font-size:11px;font-weight:700;'
                 'letter-spacing:.8px;text-transform:uppercase;margin-bottom:8px">'
                 'In this digest, most serious first &middot; tap a name to jump to it</div>'
                 + "".join(cells) + '</td></tr>')
    cards = "".join(firm_card(t, a, dfrom, dto, anchor=anchors.get(t, ""))
                    for t, a in groups) or (
        f'<div style="{_FONT};color:{_MUTED};padding:16px">No matching news in this window.</div>')
    return (
        '<div style="background:#F3F5F8;padding:18px 0">'
        '<a name="top" id="top"></a>'
        '<table role="presentation" align="center" width="100%" cellpadding="0" cellspacing="0" '
        f'style="max-width:680px;margin:0 auto;border-collapse:collapse;{_FONT}">'
        f'<tr><td style="background:{_NAVY};padding:16px 22px;border-radius:10px 10px 0 0">'
        '<div style="color:#9FB3BA;font-size:11px;font-weight:700;letter-spacing:1.2px">'
        'EVAM PRISM &middot; NEWS RADAR</div>'
        f'<div style="color:#fff;font-size:18px;font-weight:600;margin-top:4px">{title}'
        f' <span style="color:#9FB3BA;font-weight:400;font-size:14px">&middot; '
        f'{_span(dfrom, dto)}</span></div></td></tr>'
        f'<tr><td style="background:#fff;padding:12px 22px;font-size:13px;color:{_MUTED};'
        f'border-bottom:1px solid {_RULE}">{stats}{_coverage_note(coverage, firms)}</td></tr>'
        + index
        + f'<tr><td style="padding:16px 0 0 0">{cards}</td></tr>'
        f'<tr><td style="color:#8A97A0;font-size:11px;padding:6px 4px 0 4px">'
        'Generated by the PRISM News Radar. Every headline links to its source; severity is '
        'PRISM\'s reading of the headline, so open the article before acting on it.</td></tr>'
        '</table></div>')


def digest_html(term: str, articles: list[dict[str, Any]],
                dfrom: str = "", dto: str = "") -> str:
    """A one-firm email (the "email this search" button): the same page, one card."""
    return digest_page([(term, articles)], dfrom, dto)


def _smtp_hint(exc: Exception, cfg: Any) -> str:
    """The SMTP layer's errors name a syscall, not a cause.

    "[Errno -2] Name or service not known" is the resolver refusing the host, and it
    reads on screen as a mail problem when it is a hostname or an egress problem. The
    library cannot say which of the two it is, but it CAN say what to look at — and the
    host it actually tried, which is the fact the desk needs and never has.
    """
    text = str(exc)
    host = f"{cfg.host}:{cfg.port}"
    if "Name or service not known" in text or "nodename nor servname" in text:
        return (f" — the SMTP host {host!r} could not be resolved from this container. "
                "Check PULSE_SMTP_HOST for a typo or a stray comma, and that the "
                "container is allowed to resolve and reach it.")
    if "Connection refused" in text or "Network is unreachable" in text:
        return (f" — nothing is listening at {host} from this container. Check the port "
                "(587 = STARTTLS, 465 = implicit SSL) and any egress firewall.")
    if "timed out" in text.lower():
        return (f" — {host} accepted no connection in time, which is usually an egress "
                "firewall silently dropping outbound SMTP.")
    if "authentication" in text.lower() or "5.7." in text or "535" in text:
        return (" — the host answered but rejected the credentials. For most providers "
                "PULSE_SMTP_PASS is an API/SMTP key, not the account password.")
    return ""

def send_email(cfg: SmtpConfig, recipients: list[str], subject: str,
               html_body: str) -> tuple[bool, str]:
    """Blocking on purpose — callers run it in a threadpool. Returns (ok, message) where
    the message is written to be shown to the person who asked, not only logged."""
    if not cfg.ready:
        return False, ("Email is not configured — set PULSE_SMTP_HOST / _USER / _PASS "
                       "(search works without it).")
    recipients = [r.strip() for r in recipients if r and r.strip()]
    if not recipients:
        return False, "No valid recipients."

    sender = cfg.sender or cfg.user
    # The envelope sender must be a BARE address: several relays (Brevo among them)
    # reject a display-name string here even though the header From accepts one.
    envelope_from = parseaddr(sender)[1] or sender
    header_from = (formataddr((cfg.from_name, envelope_from))
                   if cfg.from_name and "<" not in sender else sender)

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = header_from
    msg["To"] = ", ".join(recipients)
    # Text part first: a client that prefers plain text must not be handed raw markup.
    msg.attach(MIMEText(re.sub("<[^>]+>", "", html_body), "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    log.info("pulse_email_sending", extra={"subject": subject, "host": cfg.host,
                                           "port": cfg.port, "recipients": len(recipients)})
    try:
        if cfg.port == 465:
            with smtplib.SMTP_SSL(cfg.host, cfg.port,
                                  context=ssl.create_default_context(), timeout=20) as s:
                s.login(cfg.user, cfg.password)
                s.sendmail(envelope_from, recipients, msg.as_string())
        else:
            with smtplib.SMTP(cfg.host, cfg.port, timeout=20) as s:
                s.starttls(context=ssl.create_default_context())
                s.login(cfg.user, cfg.password)
                s.sendmail(envelope_from, recipients, msg.as_string())
    except Exception as exc:  # noqa: BLE001 - reported to the caller, never raised at them
        log.error("pulse_email_failed", extra={"host": cfg.host, "port": cfg.port,
                                               "user": cfg.user, "error": str(exc)})
        return False, f"Send failed: {exc}{_smtp_hint(exc, cfg)}"
    log.info("pulse_email_sent", extra={"recipients": len(recipients)})
    return True, f"Sent to {len(recipients)} recipient(s)."
