"""Which months a document covers — "Bank statements — 12 months", "Audited financials —
last 3 FYs", "GST returns — 12 months" are complete only when the months are there.

``period_of(text)`` reads a file's name, its folders or its own words, and answers
``{"from": "YYYY-MM", "to": "YYYY-MM"}`` (a financial year is April to March) or None.
What it understands, Indian usage first:

- FY25, FY 2024-25, FY24-25, F.Y. 2024-25 → Apr 2024 – Mar 2025; AY 2025-26 → the same FY
- "year ended 31st March 2025", "as at 31.03.2025" (audited accounts) → FY 2024-25
- 2024-25 standing alone, when the row is yearly (audited, ITR, provisional, CMA)
- 01/04/2025 to 30/09/2025, 01-Apr-2025 to 30-Sep-2025, "from 1 April 2025 to 30 Sept 2025",
  Apr-Sep 2025, Apr 25 - Sep 25, April 2025 to September 2025
- one month: Mar-25, March 2025, Mar 2025, 2025-03, 20251231, 31.12.2025 (a statement as on a day)
"""

from __future__ import annotations

import re
from datetime import date

_MONTHS = {m: i for i, ms in enumerate([
    ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",),
    ("jun", "june"), ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"),
    ("oct", "october"), ("nov", "november"), ("dec", "december")], 1) for m in ms}
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|" \
       r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_YEAR = r"((?:19|20)\d{2}|'?\d{2})"
_SEP = r"\s*(?:-|–|—|to|till|until|/)\s*"

YEARLY_ROWS = {"af3", "itr", "pitr", "prov", "cma"}


def _year(y: str) -> int | None:
    y = y.strip("'")
    if len(y) == 2:
        n = int(y)
        return 2000 + n if n < 80 else 1900 + n
    n = int(y)
    return n if 1980 <= n <= 2100 else None


def _ym(y: int, m: int) -> str:
    return f"{y:04d}-{m:02d}"


def _fy(start_year: int) -> dict[str, str]:
    return {"from": _ym(start_year, 4), "to": _ym(start_year + 1, 3)}


def _mon(s: str) -> int | None:
    s = s.lower()
    return _MONTHS.get(s) or _MONTHS.get(s[:3])


def _valid(p: dict[str, str] | None) -> dict[str, str] | None:
    if not p or p["from"] > p["to"]:
        return None
    if not ("1990-01" <= p["from"] <= f"{date.today().year + 1}-12"):
        return None
    return p


_DMY = r"(\d{1,2})[./\-\s]((?:\d{1,2})|" + _MON + r")[./\-\s,]*((?:19|20)\d{2}|\d{2})"


def _dmy(d: str, m: str, y: str) -> tuple[int, int] | None:
    mm = int(m) if m.isdigit() else _mon(m)
    yy = _year(y)
    if not mm or not (1 <= mm <= 12) or yy is None or not (1 <= int(d) <= 31):
        return None
    return yy, mm


def period_of(text: str, *, row: str | None = None) -> dict[str, str] | None:
    t = re.sub(r"[_]+", " ", text or "").lower()
    t = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", t)
    # names run a date together ("01Apr26 to 19Aug2026", "as on 31Mar2026") and spell the
    # year out ("Assessment year 23-24"): said the way the patterns below expect them
    # "Aug03,2026", "June 17, 2026": a day after the month, then the year
    t = re.sub(r"\b" + _MON + r"\.?\s?(\d{1,2})\s?,\s?((?:19|20)\d{2})\b", r"\2 \1 \3", t)
    t = re.sub(r"(?<=\d)(?=" + _MON + r"\.?[\s\-']*(?:(?:19|20)\d{2}|\d{2})\b)", " ", t)
    t = re.sub(r"\bassessment\s+year\b", "ay", t)
    t = re.sub(r"\bfinancial\s+year\b", "fy", t)
    # a GSTR's own first page: "Year 2024-25 Period March" (its filing date is a month later)
    m = re.search(r"\byear\s*((?:19|20)\d{2})\s*-\s*(\d{2})\s*(?:tax\s*)?period\s*" + _MON + r"\b", t)
    if m:
        gst_mo = _mon(m.group(3))
        if gst_mo:
            gst_y = int(m.group(1)) if gst_mo >= 4 else int(m.group(1)) + 1
            return _valid({"from": _ym(gst_y, gst_mo), "to": _ym(gst_y, gst_mo)})
    # an ITR acknowledgement prints "Assessment Year" and the year apart; its filing date is
    # in the NEXT financial year
    m = re.search(r"income tax return acknowledgement.{0,400}?\b((?:19|20)\d{2})\s*-\s*(\d{2})\b", t, re.S)
    if m and int(m.group(2)) == (int(m.group(1)) + 1) % 100:
        return _valid(_fy(int(m.group(1)) - 1))
    # FY / AY
    fy_rx = r"\b(f\.?\s?y|a\.?\s?y)\.?\s*'?((?:19|20)?\d{2})\s*(?:-|–|/|to)?\s*((?:19|20)?\d{2})?\b"
    # several years in one name ("Top 10 customers FY 22-23 to FY 25-26", "FY24 FY25 FY26"):
    # the first to the last
    named = [x.group(0) for x in re.finditer(fy_rx, t)]
    if len(named) > 1:
        several = [period_of(x, row=row) for x in named]
        if all(several):
            return _valid({"from": min(p["from"] for p in several if p),
                           "to": max(p["to"] for p in several if p)})
    m = re.search(fy_rx, t)
    if m:
        a = _year(m.group(2))
        b = _year(m.group(3)) if m.group(3) else None
        if a is not None:
            if b is not None and b == a + 1:
                start = a
            elif b is None:
                start = a - 1                   # FY25 = the year ending March 2025
            else:
                start = None
            if start is not None:
                if m.group(1).replace(".", "").replace(" ", "").startswith("a"):
                    start -= 1                  # AY 2025-26 assesses FY 2024-25
                return _valid(_fy(start))
    # a year's accounts: "year ended 31 March 2025", "as at 31.03.2025"
    m = re.search(r"(?:year|period) end(?:ed|ing)\s*(?:on\s*)?" + _DMY, t) or \
        re.search(r"\bas (?:at|on)\s*31[./\-\s](?:0?3|mar(?:ch)?)[./\-\s,]*((?:19|20)\d{2})", t)
    if m and "year" in m.group(0):
        ym = _dmy(m.group(1), m.group(2), m.group(4))
        if ym:
            y, mo = ym
            return _valid(_fy(y - 1) if mo == 3 else {"from": _ym(y - 1, mo % 12 + 1), "to": _ym(y, mo)})
    elif m and row in YEARLY_ROWS:
        end_y = _year(m.group(1))
        if end_y:
            return _valid(_fy(end_y - 1))
    # a range of dates
    m = re.search(_DMY + _SEP + _DMY, t)
    if m:
        d1 = _dmy(m.group(1), m.group(2), m.group(4))
        d2 = _dmy(m.group(5), m.group(6), m.group(8))
        if d1 and d2:
            return _valid({"from": _ym(*d1), "to": _ym(*d2)})
    # a range of months: "apr-sep 2025", "apr 25 - sep 25", "april 2025 to september 2025"
    m = re.search(r"\b" + _MON + r"\.?\s*" + _YEAR + r"?" + _SEP + _MON + r"\.?\s*" + _YEAR + r"\b", t)
    if m:
        m1, m2 = _mon(m.group(1)), _mon(m.group(3))
        y2 = _year(m.group(4))
        y1 = _year(m.group(2)) if m.group(2) else (y2 if m1 and m2 and m1 <= m2 else (y2 - 1 if y2 else None))
        if m1 and m2 and y1 and y2:
            return _valid({"from": _ym(y1, m1), "to": _ym(y2, m2)})
    # a yearly row: "2024-25" standing alone
    if row in YEARLY_ROWS:
        m = re.search(r"\b((?:19|20)\d{2})\s*(?:-|–|/)\s*((?:19|20)?\d{2})\b", t)
        if m:
            a, b = _year(m.group(1)), _year(m.group(2))
            if a and b and b == a + 1:
                return _valid(_fy(a))
    # a GST return named by its month: "GSTR3B_<GSTIN>_032025" is March 2025
    if row == "gstr" or "gstr" in t:
        m = re.search(r"(?<!\d)(0[1-9]|1[0-2])(20\d{2})(?!\d)", t)
        if m:
            month = _ym(int(m.group(2)), int(m.group(1)))
            return _valid({"from": month, "to": month})
    # one month
    m = re.search(r"\b" + _MON + r"\.?[\s\-']*" + _YEAR + r"\b", t)
    if m:
        one_mo, one_y = _mon(m.group(1)), _year(m.group(2))
        if one_mo and one_y:
            return _valid({"from": _ym(one_y, one_mo), "to": _ym(one_y, one_mo)})
    m = re.search(r"\b((?:19|20)\d{2})[-/\s]?(0[1-9]|1[0-2])(?:[-/\s]?(0[1-9]|[12]\d|3[01]))?\b", t)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        return _valid({"from": _ym(y, mo), "to": _ym(y, mo)})
    m = re.search(r"\b" + _DMY, t)
    if m:
        d1 = _dmy(m.group(1), m.group(2), m.group(4))
        if d1:
            return _valid({"from": _ym(*d1), "to": _ym(*d1)})
    # a day written as eight digits: "BC 31032026", "FixedDepositAdvice_…_29092026"
    m = re.search(r"(?<!\d)(0[1-9]|[12]\d|3[01])(0[1-9]|1[0-2])(20\d{2})(?!\d)", t)
    if m:
        month = _ym(int(m.group(3)), int(m.group(2)))
        return _valid({"from": month, "to": month})
    return None


# The rows whose completeness is a span of time.
COVERAGE_ROWS = {"bs12": "months", "gstr": "months", "af3": "years", "itr": "years"}
