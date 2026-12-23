"""Rating-agency actions — what CRISIL, ICRA and CARE published, read once for the book.

WHY. A rating action is often the first public sign of stress at an unlisted firm: a
downgrade, an outlook turned negative, "issuer not cooperating" (the agency cannot get
the borrower's numbers — a warning in itself), a default grade. Scored against the desk's
own events, four missed events in three weeks were rating actions that no news outlet
carried. Each agency publishes its actions as a list a server can read:

  * CRISIL — a JSON listing behind its rating-rationale page, newest first, with the
    company's registered name and the action as a heading. One call covers weeks.
  * ICRA — one page per rationale, numbered in sequence (``ShowRationaleReport?Id=N``),
    whose title is "<registered name>: <action>". The newest ids are on the rationale
    list; PULSE walks forward from the last id it read.
  * CARE — a JSON rating list (company, current rating, publication date), fifty a
    page, newest first. It gives the rating, not the verb: a "D", "issuer not
    cooperating" or a negative outlook in it says enough.

India Ratings, Acuité, Brickwork and Infomerics publish no list a server can read
cleanly (a script-built page, a captcha, a form, file names without company names):
they are named as not covered, never silently absent.

Matching is the official records' own (``official.match_official``): an agency names the
company by its registered name, so a firm matches only when its name is the same once
the company-form words are stripped.
"""

from __future__ import annotations

import asyncio
import html
import re
from datetime import datetime
from typing import Any

import httpx

from app.news.schedules import desk_tz

CRISIL_LIST = ("https://www.crisilratings.com/bin/crisil/listing/rating_sme_listing_service.json"
               "?cmd=RR&start=0&limit=%d")
CRISIL_DOC = "https://www.crisilratings.com/mnt/winshare/Ratings/RatingList/RatingDocs/%s"
ICRA_LIST = "https://www.icra.in/Rating/AllRatingRationales"
ICRA_DOC = "https://www.icra.in/Rationale/ShowRationaleReport?Id=%d"
CARE_LIST = "https://www.careratings.com/api/content/rating-list?page=%d&limit=50"
CARE_SITE = "https://www.careratings.com"
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
           "Accept": "application/json, text/html"}

AGENCIES = ("CRISIL", "ICRA", "CARE")
NOT_COVERED = {
    "India Ratings": "its site builds the list in the browser; no list a server can read",
    "Acuité": "its rationale list sits behind a captcha",
    "Brickwork": "its list is a search form, not a page",
    "Infomerics": "its press releases are files named by abbreviation, not by company",
}

# The words that make a rating action adverse. A default grade or a default is the
# gravest; a downgrade, a negative outlook or watch, an issuer that stopped cooperating,
# a suspension: stress. Everything else (assigned, reaffirmed, upgraded) is filed as news.
# The agency's name is matched after anything but a letter or digit: "[ICRA]D" opens with
# a bracket, where a word boundary before it never matches after a space, so ICRA's own
# default grade read as a plain rating.
_DEFAULT = re.compile(r"(?:(?<!\w)(?:crisil|care|\[icra\])\s*d\b|\bdefault\b|"
                      r"\bd\s*;?\s*issuer not)", re.I)
_STRESS = re.compile(
    r"downgrad|negative|not cooperat|non[- ]?cooperat|\binc\b|awaiting information|"
    r"suspend|watch with negative|credit watch", re.I)
# Words that name the stress only to say it has passed: an outlook revised "to Stable from
# Negative", a rating "removed from Rating Watch with Negative Implications". Taken out
# before the stress words are looked for — read whole, these are good news, not alarms. A
# withdrawal is not stress on its own (a loan repaid, at the firm's request); one with the
# issuer not cooperating is caught by those words.
_PASSED = re.compile(
    r"\bfrom\s+negative\b|\bremoved\s+from\s+(?:the\s+)?(?:rating\s+|credit\s+)?watch"
    r"(?:\s+with\s+(?:negative|developing)\s+implications?)?", re.I)


def severity_of(text: str) -> str:
    if _DEFAULT.search(text or ""):
        return "UGLY"
    if _STRESS.search(_PASSED.sub(" ", text or "")):
        return "BAD"
    return "GOOD"


def _record(source: str, company: str, action: str, url: str, when: str) -> dict[str, Any]:
    company = re.sub(r"\s+", " ", html.unescape(company or "")).strip()
    action = re.sub(r"\s+", " ", html.unescape(action or "")).strip()
    sev = severity_of(action)
    return {"title": f"{source}: {company} — {action}"[:400], "url": url, "source": source,
            "via": source, "when": when, "snippet": action[:400], "company": company,
            "official": True, "record_type": "rating action", "severity": sev,
            "category": "rating"}


def _ymd(text: str, fmt: str) -> str:
    try:
        return datetime.strptime(text.strip(), fmt).strftime("%Y%m%d")
    except ValueError:
        return ""


# --------------------------------------------------------------------------- CRISIL
def parse_crisil(data: Any) -> list[dict[str, Any]]:
    docs = data.get("docs") if isinstance(data, dict) else None
    if not isinstance(docs, list):
        raise ValueError("CRISIL answered something other than its rating list")
    out = []
    for d in docs:
        if not isinstance(d, dict):
            continue
        company = str(d.get("companyName") or "")
        heading = str(d.get("heading") or "")
        # "Meera Agency:Long-term rating downgraded to ..." — the action after the name.
        action = heading.split(":", 1)[1] if ":" in heading else heading
        if not company or not action:
            continue
        name = str(d.get("ratingFileName") or "")
        url = CRISIL_DOC % name.replace(" ", "%20") if name else (
            "https://www.crisilratings.com/en/home/our-business/ratings/rating-rationale.html")
        out.append(_record("CRISIL", company, action, url,
                           _ymd(str(d.get("ratingDate") or ""), "%b %d, %Y")))
    return out


async def fetch_crisil(client: httpx.AsyncClient, rows: int = 400,
                       timeout: float = 40.0) -> list[dict[str, Any]]:
    resp = await client.get(CRISIL_LIST % max(10, rows), headers=HEADERS, timeout=timeout,
                            follow_redirects=True)
    resp.raise_for_status()
    return parse_crisil(resp.json())


# ----------------------------------------------------------------------------- ICRA
_ICRA_ID = re.compile(r"ShowRationaleReport\?[Ii]d=(\d+)")
_TITLE = re.compile(r"<title>(.*?)</title>", re.S | re.I)


def icra_ids(list_html: str) -> list[int]:
    return sorted({int(i) for i in _ICRA_ID.findall(list_html or "")})


def parse_icra(rid: int, page_html: str, when: str) -> dict[str, Any] | None:
    """One rationale page. Its title is "<company>: <action> - ICRA …"."""
    m = _TITLE.search(page_html or "")
    title = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else ""
    title = re.sub(r"\s+-\s+ICRA\b.*$", "", title)
    if ":" not in title:
        return None
    company, action = title.split(":", 1)
    if not company.strip() or not action.strip():
        return None
    return _record("ICRA", company, action, ICRA_DOC % rid, when)


async def fetch_icra(client: httpx.AsyncClient, after: int, *, first_back: int = 150,
                     most: int = 200, spacing_s: float = 0.5,
                     timeout: float = 30.0) -> tuple[list[dict[str, Any]], int, list[str]]:
    """The rationales published since id ``after`` (0 = never read: the last
    ``first_back``). Answers the records, the newest id read, and what was NOT read, in
    words for the source's detail line.

    Only an answer is a read: a page (200) or a rationale that is not public (404). Any
    other answer — ICRA throttling (429), its server failing (5xx) — or no answer ends the
    walk there, and the next pass resumes from that id: a rationale is never passed over
    because ICRA was busy. More than ``most`` ids behind (after an outage) the oldest are
    not walked, and how many, from which to which, is said."""
    resp = await client.get(ICRA_LIST, headers=HEADERS, timeout=timeout,
                            follow_redirects=True)
    resp.raise_for_status()
    ids = icra_ids(resp.text)
    if not ids:
        raise ValueError("ICRA's rationale list named no rationales")
    newest = ids[-1]
    gaps: list[str] = []
    start = after + 1 if after else newest - first_back + 1
    if not after:
        gaps.append(f"first read: from no. {max(1, start)}, earlier rationales not read")
    if start < newest - most + 1:
        skipped = newest - most + 1 - start
        gaps.append(f"{skipped} ids not read (no. {start}–{newest - most}): more than "
                    f"{most} behind")
        start = newest - most + 1
    today = datetime.now(desk_tz()).strftime("%Y%m%d")
    out: list[dict[str, Any]] = []
    last = after
    for rid in range(start, newest + 1):
        try:
            page = await client.get(ICRA_DOC % rid, headers=HEADERS, timeout=timeout,
                                    follow_redirects=True)
        except httpx.HTTPError as exc:
            gaps.append(f"{newest - rid + 1} ids not read yet (no. {rid}–{newest}): "
                        f"{type(exc).__name__}, resumed next pass")
            break
        if page.status_code not in (200, 404):
            gaps.append(f"{newest - rid + 1} ids not read yet (no. {rid}–{newest}): "
                        f"ICRA answered HTTP {page.status_code}, resumed next pass")
            break
        last = rid
        if page.status_code == 200:
            # ICRA's page carries no machine-readable date: it is the day PULSE read it,
            # which for the walk forward is the day it was published or the day after.
            rec = parse_icra(rid, page.text, today)
            if rec is not None:
                out.append(rec)
        if spacing_s:
            await asyncio.sleep(spacing_s)
    return out, max(last, after), gaps


# ----------------------------------------------------------------------------- CARE
def parse_care(data: Any) -> list[dict[str, Any]]:
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError("CARE answered something other than its rating list")
    out = []
    for it in items:
        if not isinstance(it, dict) or not it.get("company_name"):
            continue
        rating = str(it.get("rating_title") or it.get("rating") or "")
        when = str(it.get("rr_pr_published_date") or "")[:10].replace("-", "")
        out.append(_record("CARE", str(it["company_name"]), f"rated {rating}" if rating
                           else "rating published", CARE_SITE + "/press-release", when))
    return out


async def fetch_care(client: httpx.AsyncClient, pages: int = 2, *, spacing_s: float = 1.0,
                     timeout: float = 30.0) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for page in range(1, max(1, pages) + 1):
        resp = await client.get(CARE_LIST % page, headers=HEADERS, timeout=timeout,
                                follow_redirects=True)
        resp.raise_for_status()
        rows = parse_care(resp.json())
        out.extend(rows)
        if not rows:
            break
        if spacing_s and page < pages:
            await asyncio.sleep(spacing_s)
    return out
