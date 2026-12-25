"""The CAM read as a whole — the step that sees what no single part can.

WHY. v2 writes a CAM sub-section by sub-section and reviews it part by part, so each part
can be right on its own and wrong beside the others: one draft called the same buyer's GST
"verified, active" and "not yet verified", gave the cash credit as over its limit "in all 16
months" and as positive early in the year, certified that nothing rested on an open check
under a list of open checks, and explained a debt gap by loans "taken after year-end" that
were taken in it. The credit team found these by reading the memo from end to end; nothing
in PRISM did.

Two halves. Pure checks and clean-up a program can do exactly (a year that had not ended,
"three concerns" followed by four, a PAN of nine characters, markup left in the text). Then
``review``: a reviewer reads the finished memo, every issue it raises must quote the words it
objects to, and only the sub-section holding those words is rewritten. A rewrite is kept only
when it holds on to the rest of the text and fails no more of PRISM's checks than before;
what is left is handed back to be named, never hidden.

No network here: the caller passes the model calls in.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.cam_evidence import Answer
from app.cam_facts import place_tables, statement_period
from app.text_breaks import flat

_MONTH = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug",
                                      "sep", "oct", "nov", "dec"), 1)}
_DATE = re.compile(r"\b(" + "|".join(_MONTH) + r")[a-z]*[\s\-']*(20\d\d)\b", re.I)
_AFTER_YEAR_END = re.compile(
    r"\b(?:after|since|post)[\s-]+(?:the\s+)?(?:financial\s+)?(?:year[\s-]?end|balance[\s-]sheet"
    r"\s+date)\b", re.I)


# ------------------------------------------------------------------- exact checks
_UNSURE = re.compile(r"\bwhether\b|\bhow much\b|\bnot (?:by itself )?(?:establish|explain|show)", re.I)


def year_end_faults(text: str, latest: str) -> list[str]:
    """Events dated inside the latest historical year but said to come after its end: a
    February loan is in the March balance sheet. ``latest`` is the period's label."""
    year = statement_period(latest)
    if not year:
        return []
    end = (2000 + int(year[2:]), 3)
    out = []
    for s in re.split(r"(?<=[.;])\s+|[\n|]", text or ""):
        if not _AFTER_YEAR_END.search(s) or _UNSURE.search(s):
            continue                                # "does not establish how much is post-year-end"
        if not _DATE.search(s) and re.search(r"\b(?:loans?|debt|borrowings?|stack)\b", s, re.I):
            out.append(f"says debt was added after the year-end without a date: '{s.strip()[:160]}' "
                       "— give the loan's date from the documents, or say the difference is to be "
                       "reconciled")
            continue
        dates = [(int(y), _MONTH[m.lower()]) for m, y in _DATE.findall(s)]
        if dates and all(d < end for d in dates):
            out.append(f"places an event after the {year} year-end that its own date puts inside "
                       f"{year} (which ends 31 March {end[0]}): '{s.strip()[:160]}' — it cannot "
                       "explain a difference from the year-end balances; say the difference is "
                       "to be reconciled unless a document explains it")
    return out


_COUNTED = re.compile(r"\b(two|three|four|five|six)\s+(?:\w+\s+){0,2}?"
                      r"(concerns|risks|reasons|strengths|factors|issues|conditions)\b", re.I)
_COUNT = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
_ORDINAL = re.compile(r"(?:^|[.;:]\s+)(First|Second|Third|Fourth|Fifth|Sixth|Seventh)(?:ly)?\b,?")
_ORD = {w: n for n, w in enumerate(("First", "Second", "Third", "Fourth", "Fifth", "Sixth",
                                    "Seventh"), 1)}


def count_faults(text: str) -> list[str]:
    """"Three concerns carry the weight. First, … Fourth, …" in one paragraph."""
    out = []
    for para in re.split(r"\n\s*\n", text or ""):
        said = list(_COUNTED.finditer(para))
        if len(said) != 1:
            continue
        listed = max((_ORD[m.group(1)] for m in _ORDINAL.finditer(para, said[0].end())), default=0)
        if listed >= 2 and listed != _COUNT[said[0].group(1).lower()]:
            out.append(f"says '{said[0].group(0)}' and then lists {listed}")
    return out


_PAN_LIKE = re.compile(r"\b[A-Z]{5}\d{2,6}[A-Z]\b")


def pan_faults(text: str, sources: str) -> list[str]:
    """A PAN that is not five letters, four digits and a letter, with the one the documents
    print beside it when they print a near match."""
    if not re.search(r"\bPAN\b", text or ""):
        return []
    real = set(re.findall(r"\b[A-Z]{5}\d{4}[A-Z]\b", sources or ""))
    out = []
    for p in sorted({m.group(0) for m in _PAN_LIKE.finditer(text)} - real):
        if re.fullmatch(r"[A-Z]{5}\d{4}[A-Z]", p):
            continue                                # well formed: "in no document" is elsewhere
        near = sorted(r for r in real if r[:5] == p[:5] and r[-1] == p[-1])
        out.append(f"'{p}' is not a valid PAN ({len(p)} characters; a PAN has 10)"
                   + (f" — the documents print {near[0]}" if len(near) == 1 else
                      " — say the number on file is incomplete and must be verified"))
    return out + pan_conflicts(text, sources)


def pan_conflicts(text: str, sources: str) -> list[str]:
    """A PAN the documents disagree on, written in the minority's form. Pulze's CAM gave
    Siddhaarth's PAN as KWOPS2099A — the text layer of one PAN-card scan — while the
    CIBIL report, the net-worth form, the ITRs and Sarvam's own read of the card all
    print KWDPS2099A. The PAN was "in a document", so nothing caught it. A PAN one
    character from another that the documents print more often is named, with both counts."""
    found = re.findall(r"\b[A-Z]{5}\d{4}[A-Z]\b", sources or "")
    counts: dict[str, int] = {}
    for p in found:
        counts[p] = counts.get(p, 0) + 1
    out = []
    for p in sorted(set(re.findall(r"\b[A-Z]{5}\d{4}[A-Z]\b", text or "")) & set(counts)):
        twins = [r for r in counts if r != p and sum(a != b for a, b in zip(r, p)) == 1
                 and counts[r] > counts[p]]
        if twins:
            best = max(twins, key=lambda r: counts[r])
            out.append(f"PAN {p} is printed {counts[p]} time(s) in the documents, but {best} — one "
                       f"character different — {counts[best]} times: use {best} and note that "
                       f"one document reads {p}")
    return out


_NOTHING_OPEN = re.compile(r"[^.\n]*\bno\s+(?:conclusion|finding|recommendation)\b[^.\n]*\b(?:rests?|"
                           r"depends?|relies)\b[^.\n]*\b(?:outstanding|pending|open)\b[^.\n]*", re.I)


def open_check_faults(text: str, checks_open: bool) -> list[str]:
    """A certificate that nothing rests on an open check, while checks are open."""
    if not checks_open:
        return []
    return [f"certifies that nothing rests on an open check ('{m.group(0).strip()[:140]}') while "
            "this memorandum lists checks not performed — name them as open and say the "
            "recommendation is subject to them" for m in _NOTHING_OPEN.finditer(text or "")]


_CAPPED = re.compile(r"(?:growth|capped|cap)\b[^.\n|%]{0,40}?(\d{1,2}(?:\.\d+)?)\s*%", re.I)
_BASE = re.compile(r"base[\s-]case", re.I)
# A clause about someone else's case: the CMA's or management's projection, a downside or a
# stress case. Its figures are theirs and are not the latest sales grown at the analyst's rate.
_NOT_BASE = re.compile(r"\b(?:CMA|management|projections?|projected|projects|downside|stress(?:ed)?)\b",
                       re.I)
_FIGURE = re.compile(r"(?<![\w.])\d[\d,]*\.\d+|(?<![\w.])\d{1,3}(?:,\d{2,3})+")
_CLAUSE_END = re.compile(r"[;|]|\.(?=\s+[A-Z(]|\s*$)")


def _base_case_said(text: str) -> list[tuple[str, str]]:
    """Each analyst base-case statement as (its clause, where its own figure stands).

    WHY. A line naming the base case often names other cases too ("Management projects
    3,635.2 (18%); the base case, growth capped at 15%, gives 3,542.8"): testing every figure
    on it dictated the base-case figure into the CMA's projection. A prose clause's figure is
    the first one after its "capped at N%"; a table row's is the first figure after the cell
    that says base case."""
    out: list[tuple[str, str]] = []
    for ln in (text or "").splitlines():
        if ln.lstrip().startswith("|"):
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            for i, cell in enumerate(cells):
                if _BASE.search(cell) and not _NOT_BASE.search(cell):
                    cap = _CAPPED.search(cell)
                    own = cell[cap.end():] if cap and _FIGURE.search(cell[cap.end():]) else ""
                    out.append((cell, own or " | ".join(cells[i + 1:])))
            continue
        for clause in _CLAUSE_END.split(ln):
            if _BASE.search(clause) and not _NOT_BASE.search(clause):
                cap = _CAPPED.search(clause)
                out.append((clause, clause[cap.end():] if cap else ""))
    return out


def base_case_rates(text: str) -> list[float]:
    """The growth rates a text states for its base case ("growth capped at 15%")."""
    return sorted({float(r) for clause, _own in _base_case_said(text)
                   for r in _CAPPED.findall(clause)})


def base_case_faults(text: str, sales: float | None) -> list[str]:
    """The Analyst Base Case's revenue, against the latest sales grown at the rate the text
    itself states ("growth capped at 15%": 3,080.7 gives 3,542.8, not 3,592.8). Only the base
    case's own figure is tested, never another figure that shares its line."""
    if not sales or sales <= 0:
        return []
    rates = base_case_rates(text)
    out: list[str] = []
    for _clause, own in _base_case_said(text):
        m = _FIGURE.search(own)
        if m is None:
            continue
        v = float(m.group(0).replace(",", ""))
        g = 100 * (v / sales - 1)
        if not 0.5 < g < 60 or not rates or any(abs(g - r) < 0.06 for r in rates):
            continue
        near = min(rates, key=lambda r: abs(g - r))
        if abs(g - near) <= 3:
            said = (f"base-case revenue {m.group(0)} is {g:.1f}% above the latest "
                    f"{sales:,.1f}, not the {near:g}% stated: {sales:,.1f} × "
                    f"{1 + near / 100:g} = {sales * (1 + near / 100):,.1f}")
            if said not in out:
                out.append(said)
    return out


# ------------------------------------------------------------------------ clean-up
_EMPTY_FINDING = re.compile(r"(?:no findings?(?: set)?|finding not set|none set)\.?", re.I)


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def drop_empty_columns(md: str) -> str:
    """A table column whose every cell says "No finding set" is the form, not the content."""
    lines = md.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        j = i
        while j < len(lines) and lines[j].lstrip().startswith("|"):
            j += 1
        if j - i < 3:
            out += lines[i:max(j, i + 1)]
            i = max(j, i + 1)
            continue
        rows = [_cells(ln) for ln in lines[i:j]]
        width = len(rows[0])
        gone = [c for c in range(width) if all(len(r) == width for r in rows)
                and all(_EMPTY_FINDING.fullmatch(r[c].strip(" *")) for r in rows[2:])]
        if gone and width - len(gone) >= 2:
            out += ["| " + " | ".join(c for k, c in enumerate(r) if k not in gone) + " |"
                    for r in rows]
        else:
            out += lines[i:j]
        i = j
    return "\n".join(out)


def tidy_markup(md: str) -> str:
    """HTML a model mixed into its Markdown, as Markdown: the Word CAM printed "<em>"."""
    md = re.sub(r"<(em|i)>(.*?)</\1>", lambda m: f"*{m.group(2).strip()}*", md, flags=re.I | re.S)
    md = re.sub(r"<(strong|b)>(.*?)</\1>", lambda m: f"**{m.group(2).strip()}**", md,
                flags=re.I | re.S)
    md = re.sub(r"\s*<br\s*/?>\s*", " ", md, flags=re.I)
    return re.sub(r"</?(?:em|i|strong|b|u|p|span|div)>", "", md, flags=re.I)


def clean(md: str) -> str:
    return drop_empty_columns(tidy_markup(md))


# ---------------------------------------------------------------- the whole-memo review
_RETURN = (
    "\n\nReturn JSON only: {\"issues\": [{\"quote\": \"the exact words to change, copied "
    "character for character from ONE place in the memo, 5 to 30 words\", \"problem\": \"one "
    "line\", \"fix\": \"what it should say, with the figure or fact and where in the memo or in "
    "PRISM'S FIGURES it stands\", \"settled_by\": \"figures\" when PRISM'S FIGURES state "
    "the right answer, \"arithmetic\" when a sum you show in the fix proves it, \"wording\" when "
    "only how it is said changes, \"nothing\" otherwise}]} — at most 25, the most important "
    "first; an empty list when there is nothing. When two passages disagree and neither "
    "PRISM'S FIGURES nor arithmetic decides, settled_by is \"nothing\": give both passages in "
    "the problem, and the analyst decides from the documents — never pick one. Inside the values write single quotation marks, never double ones. When the same wrong statement stands in "
    "several places, give one issue for each place. Never ask for a fact the memo and PRISM'S "
    "FIGURES do not hold.")
FACTS_TASK = (
    "You are the last reader of this credit memorandum before the committee. Read it from end "
    "to end and find where it is WRONG AGAINST ITSELF or against PRISM'S FIGURES:\n"
    "1. The same fact stated two ways in two places (a count, a date, a status, a limit, a "
    "ratio, whether a check was done, whether a loan is secured).\n"
    "2. A conclusion its own figures do not support: a covenant the recommended amount would "
    "breach on day one, a certificate that contradicts the list of open checks, a cover or "
    "ratio worked on an amount other than the one recommended without saying so.\n"
    "3. Arithmetic: totals, percentages, growth applied to a base, with or without GST.\n"
    "4. Time: an event placed before or after a year-end that its date contradicts (a financial "
    "year ends on 31 March); a figure labelled with one date that belongs to another.\n"
    "5. An explanation given as fact that nothing in the memo supports.\n"
    "6. A number in words that its own list or table does not match ('three of the four' where "
    "the table shows four); a peak called a low point.\n"
    "7. A GREEN, AMBER or RED its own row contradicts. The signals PRISM'S FIGURES give are "
    "settled — never change those.\n"
    "8. A size put in words that the figures contradict ('single-digit crore' of a turnover in "
    "the teens of crores).\n"
    "9. A question that decides who the borrower is or what it owes, left as a condition after "
    "sanction instead of one to settle before it.\n"
    "Not style. Not a fact merely repeated, if it agrees.")
CLARITY_TASK = (
    "You are the editor of this credit memorandum. A committee member reads it once, quickly. "
    "Find the passages that would stop them:\n"
    "1. A sentence that is garbled, or that cannot be understood on one reading.\n"
    "2. Misspellings and wrong words.\n"
    "3. A figure whose label could be read as something else (is it declared, or after "
    "deductions? on the amount asked for, or the amount recommended? as at which date?).\n"
    "4. A term or an abbreviation used before it is explained, or a label from a form left "
    "standing where the content should be.\n"
    "5. A cell that says two things at once. Where they are two different facts, settled_by is "
    "\"nothing\": which is true is not a matter of wording.\n"
    "6. A paragraph whose point comes last, after a list of figures: the fix puts the point "
    "first.\n"
    "Keep every figure and every judgment as it is: only how it is said. Leave good plain "
    "sentences alone.")
REWRITE_TASK = (
    "The sub-section below is in the finished memorandum, '{heading}'. A reader of the whole "
    "memo found:\n{issues}\n\nCorrect each point, in plain, short sentences a committee member "
    "understands on one reading, and state the corrected fact as the memo's own — never mention "
    "a review or a correction, or that two passages disagree. Never say a check was done, or "
    "cover a name with it, that the text does not already say was done for that name. Where a point asks for something the sources above contradict, "
    "keep what the sources say. Change nothing else: every other sentence, figure, table row "
    "and {{{{table:…}}}} token stays exactly as it is. Return the whole sub-section without its "
    "heading line.\n\n===== THE SUB-SECTION =====\n{text}")


@dataclass
class Issue:
    quote: str
    problem: str
    fix: str
    settled_by: str = "nothing"
    part: int = -1
    block: int = -1


_SETTLED = ("figures", "arithmetic", "wording")


@dataclass
class Report:
    """What the whole-memo review did — every issue ends in exactly one of the lists."""
    fixed: list[str] = field(default_factory=list)
    left: list[str] = field(default_factory=list)
    # Passages that disagree where nothing PRISM holds decides: the analyst's to settle.
    ask: list[str] = field(default_factory=list)
    # What the documents settled, with the words and page that did: for the analyst to check.
    proved: list[str] = field(default_factory=list)
    unplaced: int = 0              # raised without words the memo contains: not acted on
    unplaced_said: list[str] = field(default_factory=list)   # ... and what each said
    failed: list[str] = field(default_factory=list)    # review calls that did not answer

    def as_dict(self) -> dict[str, Any]:
        return {"fixed": self.fixed, "left": self.left, "ask": self.ask, "proved": self.proved,
                "unplaced": self.unplaced, "unplaced_said": self.unplaced_said,
                "failed": self.failed}


def split_blocks(part: str) -> list[str]:
    """A part as its "###" sub-sections (the lines before the first are a block of their
    own); joined again they are the part, character for character."""
    return [b for b in re.split(r"(?m)^(?=### )", part) if b]


def parse_found(raw: str) -> list[Issue]:
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        got = json.loads(m.group(0)) if m else None
    except ValueError:
        got = None
    if not isinstance(got, dict) or not isinstance(got.get("issues"), list):
        # One slip in one issue (a bare quote mark inside its words) made twenty unreadable:
        # each issue that reads on its own is taken, and the caller is told of the rest.
        each = []
        for one in re.findall(r"\{[^{}]*\}", raw or ""):
            try:
                each.append(json.loads(one))
            except ValueError:
                continue
        if not each:
            raise ValueError("the review was not readable")
        got = {"issues": each}
    return [Issue(str(i.get("quote") or "").strip(), str(i.get("problem") or "").strip()[:400],
                  str(i.get("fix") or "").strip()[:600],
                  str(i.get("settled_by") or "nothing").strip().lower())
            for i in got["issues"][:25] if isinstance(i, dict) and i.get("problem")]


def lost_issues(raw: str, read: int) -> int:
    """How many issues an answer held that could not be read."""
    return max(0, min(25, len(re.findall(r'"problem"\s*:', raw or ""))) - read)


def locate(issue: Issue, parts: list[list[str]], frozen: set[int]) -> bool:
    """Find the words the issue quotes; an issue that quotes nothing on the page is not
    acted on. A part that may not change (the terms, word for word) is never the target."""
    want = flat(issue.quote).strip(" .…|")
    if len(want) < 12:
        return False
    for p, blocks in enumerate(parts):
        for b, text in enumerate(blocks):
            if p not in frozen and want in flat(text):
                issue.part, issue.block = p, b
                return True
    return False


_OPEN = re.compile(r"not\s+(?:yet\s+)?(?:been\s+)?(?:performed|verified|done|run|confirmed|checked)\b"
                   r"|to be (?:completed|confirmed|verified)|\bunverified\b", re.I)
_DONE = re.compile(r"(?<!not )(?<!not yet )(?<!to be )\b(?:verified|confirmed(?!\s+"
                   r"(?:orders?|POs?|purchase|book|value|total|order-book))|search(?:es)? run|"
                   r"checked|no rating found)\b", re.I)
_NOTE = re.compile(r"reconcile with section|(?:two|both) (?:statements|passages|sections) (?:disagree|"
                   r"conflict)|\bthis memo (?:previously|earlier)\b|\b(?:reviewer|corrected from)\b", re.I)


def closes_a_check(old: str, new: str) -> bool:
    """A rewrite that makes an open check read as done. One turned "rating check not
    performed" into "search run, no rating found" for buyers nobody had searched. Whether a
    check was done is for the person who did it to say."""
    return (len(_OPEN.findall(new)) < len(_OPEN.findall(old))
            or len(_DONE.findall(new)) > len(_DONE.findall(old)))


def note_faults(text: str) -> list[str]:
    """An editor's remark left in the memo for the committee to read."""
    return [f"an editor's note is left in the text: '{m.group(0)}' — remove it"
            for m in _NOTE.finditer(text or "")]


_FIG = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")


_PERIOD = re.compile(r"\b(?:FY\s?'?\d{2}(?:\d{2})?(?:\s?-\s?\d{2,4})?|(?:19|20)\d{2}(?:-\d{2,4})?)\b",
                     re.I)


def _pinned(text: str) -> Counter[tuple[str, str]]:
    """Each figure with the period its sentence gives it for: "in FY25 3,080.7 and in FY24
    2,610.2" swapped to the other years has the same figures but not the same facts."""
    out: Counter[tuple[str, str]] = Counter()
    # A sentence ends before a capital: "Rs. 3,080.7" goes on.
    for sentence in re.split(r"(?<=;)\s+|(?<=[.!?])\s+(?=[A-Z(])|\n", text):
        period = ""
        for m in re.finditer(f"{_PERIOD.pattern}|{_FIG.pattern}", sentence, re.I):
            if _PERIOD.fullmatch(m.group(0)):
                period = re.sub(r"\W", "", m.group(0)).upper()
            else:
                out[(period, m.group(0))] += 1
    return out


def holds_on(old: str, new: str, issues: list[Issue], own: list[str] | None = None,
             known: str = "") -> bool:
    """The rewrite kept the rest: most of its length, its table rows, and every figure the
    points did not speak of.

    WHY. ``settled_by`` is the reviewer's own label, and a rewrite asked to change words
    swapped two years' sales and wrote DSCR 1.43x for 1.34x: it was kept, because every
    figure the issue named was exempt and one more could always go. Now a block whose every
    point is wording keeps each figure with its period; otherwise a figure may go only if a
    point speaks of it, and a new one must be in a point's fix (or PRISM's own fault) and stand
    in PRISM's figures or the memo (``known``), or on the page that proved the fix."""
    if len(new) < len(old) * 0.6 or len(new) > len(old) * 1.6 + 600:
        return False

    def rows(t: str) -> int:
        return sum(ln.lstrip().startswith("|") for ln in t.splitlines())

    own = own or []
    if rows(new) < rows(old) - len(issues) - len(own):
        return False
    if issues and not own and all(i.settled_by == "wording" for i in issues):
        return _pinned(new) == _pinned(old)
    had, now = Counter(_FIG.findall(old)), Counter(_FIG.findall(new))
    spoken = set(_FIG.findall(" ".join([*(f"{i.quote} {i.problem} {i.fix}" for i in issues), *own])))
    told = set(_FIG.findall(" ".join([*(i.fix for i in issues), *own])))
    # A fix the documents proved (cam_evidence) stands on its page: its figures are known.
    stands = set(_FIG.findall("\n".join([known, old, *(i.fix for i in issues
                                                      if i.settled_by == "documents")])))
    return (all(f in spoken for f in had - now)
            and all(f in told and f in stands for f in now - had))


async def review(parts: list[str], *, figures: str,
                 reviewer: Callable[[str], Awaitable[str]],
                 rewrite: Callable[[int, str, str], Awaitable[str]],
                 faults: Callable[[str], list[str]], tables: dict[str, str],
                 frozen: set[int] | None = None,
                 look_up: Callable[[str, str], Awaitable[Answer]] | None = None,
                 checks: str = "") -> tuple[list[str], Report]:
    """(the parts with what was found corrected, what was done). ``reviewer(prompt)`` reads
    the memo; ``rewrite(part, sub-section text, prompt)`` returns a sub-section, the caller
    adding the sources it may quote; ``faults(text)`` are PRISM's own checks;
    ``look_up(point, words)`` answers an open point from the documents (cam_evidence).
    ``checks`` is the public-checks log: a model wrote it, so it is shown as what was and was
    not checked, never among the figures PRISM settled."""
    frozen = frozen or set()
    report = Report()
    held = [split_blocks(p) for p in parts]
    memo = "===== THE MEMORANDUM =====\n" + "\n\n".join(parts)
    log = (f"===== THE PUBLIC-CHECKS LOG (what was and was not checked; not settled "
           f"figures) =====\n{checks}\n\n" if checks.strip() else "")
    base = f"===== PRISM'S FIGURES (settled) =====\n{figures or 'none'}\n\n{log}{memo}\n\n"

    async def read(name: str, task: str) -> list[Issue]:
        # An answer that cannot be read whole is asked for once more; the fuller is kept.
        best: list[Issue] = []
        lost, why = 0, ""
        for _ in range(2):
            try:
                raw = await reviewer(base + task + _RETURN)
                got = parse_found(raw)
            except (RuntimeError, ValueError) as exc:
                why = why or str(exc)
                continue
            missing = lost_issues(raw, len(got))
            if not missing:
                return got
            if len(got) >= len(best):
                best, lost = got, missing
        report.failed.append(f"{name}: {lost} point(s) could not be read" if best else
                             f"{name}: {why}")
        return best

    found = [i for got in await asyncio.gather(read("consistency", FACTS_TASK),
                                               read("clarity", CLARITY_TASK)) for i in got]
    by: dict[tuple[int, int], list[Issue]] = {}

    def place(issue: Issue) -> str:
        head = held[issue.part][issue.block].splitlines()[0].lstrip("# ").strip()
        return f"{head}: {issue.problem} ('{issue.quote[:120]}')"

    async def from_documents(issue: Issue, *, only_tell: bool = False) -> None:
        """An open point: corrected when the documents prove the answer, else the analyst's,
        with what the pages did show."""
        got = await look_up(f"{issue.problem} {issue.fix}", issue.quote) if look_up else Answer()
        if got.settled and not only_tell:
            issue.fix, issue.settled_by = got.answer, "documents"
            report.proved.append(f"{place(issue)} — {got.answer} Proof: {'; '.join(got.shown)}")
            return
        if got.why:
            # The pages were not heard: a failure of the review, never "the documents do not say".
            report.failed.append(f"{place(issue)}: could not be looked up — {got.why}")
            report.ask.append(f"{place(issue)} — could not be looked up: {got.why}")
            return
        n = got.searched
        report.ask.append(place(issue) + (f" — the documents show: {'; '.join(got.shown)}"
                                          if got.shown else
                                          f" — not found on the {n} passage{'s' * (n != 1)} searched"
                                          if look_up and n else
                                          " — no page of the documents speaks of it" if look_up
                                          else ""))

    placed: list[Issue] = []
    for i in found:
        if locate(i, held, frozen):
            placed.append(i)
        else:
            # Not acted on, but not lost: a point on the frozen terms or in words the memo
            # does not hold is for the analyst to read.
            report.unplaced_said.append(f"{i.problem} ('{i.quote[:120]}')")
    report.unplaced = len(found) - len(placed)
    await asyncio.gather(*(from_documents(i) for i in placed if i.settled_by not in _SETTLED))
    for issue in placed:
        if issue.settled_by in (*_SETTLED, "documents"):
            by.setdefault((issue.part, issue.block), []).append(issue)
    # PRISM's own checks on the finished text go to the same rewrite.
    own: dict[tuple[int, int], list[str]] = {}
    for p, blocks in enumerate(held):
        for b, text in enumerate(blocks):
            if p not in frozen and (wrong := faults(text)):
                own[(p, b)] = wrong
                by.setdefault((p, b), [])

    async def correct(at: tuple[int, int]) -> None:
        issues, mine = by[at], own.get(at, [])
        old = held[at[0]][at[1]]
        head, nl, body = old.partition("\n") if old.startswith("#") else ("", "", old)
        title = head.lstrip("# ").strip()
        masked = body
        for key, table in tables.items():             # PRISM's tables are never retyped
            masked = masked.replace(table, f"{{{{table:{key}}}}}") if table else masked
        listed = "\n".join([f"- '{i.quote}': {i.problem} — {i.fix}" for i in issues]
                           + [f"- {m}" for m in mine])
        names = [f"{title or 'opening'}: {i.problem}" for i in issues] \
            + [f"{title or 'opening'}: {m}" for m in mine]
        try:
            got = await rewrite(at[0], old, REWRITE_TASK.format(heading=title, issues=listed,
                                                                text=masked.strip()))
        except RuntimeError:
            report.left += names
            return
        new = re.sub(r"\A(?:\s*#{1,6}\s[^\n]*\n)+", "", (got or "").strip() + "\n").strip()
        tokens = re.findall(r"\{\{table:[a-z]+\}\}", masked)
        kept = bool(new) and all(t in new for t in tokens) \
            and holds_on(masked, new, issues, mine, known=f"{figures}\n{memo}") \
            and not closes_a_check(masked, new) and not note_faults(new)
        if kept:
            new = clean(place_tables(new, tables)[0])
            text = f"{head}\n\n{new}\n\n" if head else f"{new}\n\n"
            after = faults(text)
            if len(after) <= len(mine):
                held[at[0]][at[1]] = text
                # A point whose quoted words still stand was not corrected, whatever the
                # rewrite says: it is left, not counted fixed.
                still = {n for n, i in zip(names, issues, strict=False)
                         if len(flat(i.quote).strip(" .…|")) >= 12
                         and flat(i.quote).strip(" .…|") in flat(text)}
                report.fixed += [n for n in names
                                 if n not in still and not any(n.endswith(a) for a in after)]
                report.left += [*(f"{n} — its words still stand" for n in names if n in still),
                                *(f"{title or 'opening'}: {a}" for a in after)]
                return
        report.left += names

    await asyncio.gather(*(correct(at) for at in by))
    if report.fixed:
        # Read once more as it now stands: what is still wrong, or was made wrong, is named.
        memo = "===== THE MEMORANDUM =====\n" + "\n\n".join("".join(b) for b in held)
        base = f"===== PRISM'S FIGURES (settled) =====\n{figures or 'none'}\n\n{log}{memo}\n\n"
        # Named with what the documents show, not rewritten: nothing reads the memo after this.
        # A point the first reading already put to the analyst is not put twice.
        asked = {(i.part, i.block) for i in placed if i.settled_by not in (*_SETTLED, "documents")}
        await asyncio.gather(*(from_documents(i, only_tell=True)
                               for i in await read("second reading", FACTS_TASK)
                               if locate(i, held, frozen) and not (
                                   (i.part, i.block) in asked
                                   and any(flat(i.quote)[:40] in flat(a) for a in report.ask))))
    out = [re.sub(r"\n{3,}", "\n\n", "".join(blocks)).strip() if any(a[0] == p for a in by)
           else parts[p] for p, blocks in enumerate(held)]
    return out, report
