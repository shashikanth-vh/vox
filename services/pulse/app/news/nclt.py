"""NCLT cause lists — every matter listed before a bench, read once a day for the book.

WHY. An insolvency petition against a borrower is public the day it is listed, weeks
before an admission reaches IBBI's announcements (which PULSE already reads). NCLT's
order search needs a captcha, but its daily cause lists do not: ``/all-cause-list`` lists
one PDF per court per day, about fifty across the benches, each a table of matters —
case number, section, purpose, and the parties as "X Vs Y". PULSE reads each new PDF
once, finds the watched firms in it, and files the matter.

MATCHING IS STRICT, because a matter filed against the wrong company is worse than none.
The firm's name (company-form words stripped, two words or six letters at least) must be
followed in the list by a company-form word or by "Vs", and preceded by "Vs", "M/s", a
number or one of the list's own column words — so "Global Medicines" never matches inside
"Tvm Global Medicines Private Limited".

WHAT IT MEANS is said plainly, never more than the list says: a firm named after "Vs" in
an insolvency petition is the respondent (a creditor says it has not been paid) — a
petition, not an admission; a firm named first is the petitioner (it is owed money by a
company in insolvency); a scheme of arrangement (sections 230-232) is restructuring.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import re
import urllib.parse
from datetime import datetime
from typing import Any

import httpx

from app.news import names as nm
from app.news.official import norm_company

BASE = "https://nclt.gov.in"
INDEX = BASE + "/all-cause-list"
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
MAX_PDF_BYTES = 12_000_000
# Words that stand right before a party's name in the lists' columns.
_BEFORE = {"vs", "v", "s", "versus", "sec", "section", "ibc", "admission", "order", "orders",
           "hearing", "motion", "mentioning", "clarification", "pronouncement", "of", "re",
           "matter", "listed", "compliance", "plan", "liquidation", "under", "with", "in"}
_CASE = re.compile(
    r"\b((?:R?C\.?\s?P\.?|T\.?C\.?P\.?|I\.?A\.?|C\.?A\.?|M\.?A\.?|Comp\.?\s?App\.?|"
    r"Co\.?\s?P\.?)\s*\(?\s*(?:I\.?B\.?C?|CAA|AA|IBC)?\s*\)?(?:\s*\(\s*[A-Za-z]+\s*\))?\s*"
    r"(?:No\.?)?\s*[-/]?\s*\d{1,5}\s*(?:\([A-Za-z]{1,4}\))?\s*/?\s*(?:\d{4})?)", re.I)
# An item's serial number: "205." on most benches, and "205 C.P. (IB)/…" — no full stop,
# the case number right after it — on Chennai's. Missed, two matters read as one.
_ITEM = re.compile(
    r"(?:^|\n)\s*(\d{1,3})(?:\s*\.\s|\s+(?=(?:R?C\.?\s?P|T\.?C\.?P|I\.?A|C\.?A|M\.?A|"
    r"Comp\.?\s?App|Co\.?\s?P)\b[.\s]*[(/-]))", re.M)
_PURPOSE = re.compile(
    r"\b(admission|for orders?|pronouncement|hearing|final hearing|liquidation|"
    r"approval of (?:the )?resolution plan|resolution plan|withdrawal|settlement|"
    r"mentioning|compliance|clarification|first motion|second motion)\b", re.I)


def index_rows(page_html: str) -> list[dict[str, str]]:
    """The index's rows: court, title, date (YYYYMMDD) and the PDF's absolute URL."""
    out = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page_html or "", re.S):
        pdf = re.findall(r'href="([^"]+\.pdf)"', row, re.I)
        cells = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if not pdf or len(cells) < 3:
            continue
        day = ""
        with contextlib.suppress(ValueError):
            day = datetime.strptime(cells[2], "%d/%m/%Y").strftime("%Y%m%d")
        out.append({"court": cells[0], "title": cells[1], "date": day,
                    "url": urllib.parse.urljoin(BASE, pdf[0])})
    return out


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader  # imported here: only this reader needs it

    reader = PdfReader(io.BytesIO(data))
    return "\n".join((p.extract_text() or "") for p in reader.pages)


def _norm(text: str) -> str:
    return " " + " ".join(re.findall(r"[a-z0-9&]+", (text or "").lower())) + " "


def keys_of(firm: dict[str, Any]) -> list[tuple[str, str]]:
    """(normalised key, the name as the desk has it) for each of the firm's names that
    is distinct enough to find in a list: two words, or one of six letters or more."""
    names = [firm.get("legal_name"), firm.get("name"), *(firm.get("aliases") or [])]
    out: list[tuple[str, str]] = []
    for n in names:
        if not n or not str(n).strip():
            continue
        key = norm_company(str(n))
        if key and (len(key.split()) >= 2 or len(key) >= 6) and all(k != key for k, _ in out):
            out.append((key, str(n)))
    return out


_FORM_AFTER = re.compile(r"\s+(?:private|pvt|limited|ltd|llp|opc|india)\b")
_VS_AFTER = re.compile(r"\s+(?:vs|v s|versus)\b")
# A coined one-word brand ("Solvanta") is listed by its registered name ("Solvanta Energy
# Private Limited"): words of trade may stand between it and the company-form word.
_TRADE_AFTER = re.compile(r"(?:\s+(?:" + "|".join(sorted(nm.GENERIC)) + r")){1,3}"
                          + _FORM_AFTER.pattern)


def _brand(key: str) -> bool:
    """Whether a name is one coined word, which no other company is likely to carry."""
    return " " not in key and nm.short_name(key.capitalize() + " Energy") is not None


def items_of(text: str) -> list[tuple[str, str]]:
    """A list's matters, each as printed and normalised: (chunk, flat). Done once per list
    and shared by every firm — normalising a 50 KB list again for each of 600 firms froze
    the service's loop for a minute and more."""
    starts = [m.start() for m in _ITEM.finditer(text)] + [len(text)]
    return [(text[starts[i]:starts[i + 1]], _norm(text[starts[i]:starts[i + 1]]))
            for i in range(len(starts) - 1)]


def find_matters(text: str, firm: dict[str, Any],
                 items: list[tuple[str, str]] | None = None) -> list[dict[str, Any]]:
    """The listed matters naming this firm: case number, section, purpose, role.
    ``items``: the list already split (``items_of``), when many firms are matched."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    keys = keys_of(firm)
    for chunk, flat in (items if items is not None else items_of(text)):
        for key, name in keys:
            needle = f" {key} "
            at = flat.find(needle)
            while at != -1:
                after = flat[at + len(needle) - 1:]
                before = flat[:at].split()
                ok_after = bool(_FORM_AFTER.match(after) or _VS_AFTER.match(after)
                                or _brand(key) and _TRADE_AFTER.match(after))
                ok_before = not before or before[-1] in _BEFORE or before[-1].isdigit()
                if ok_after and ok_before:
                    break
                at = flat.find(needle, at + 1)
            if at == -1:
                continue
            case = _CASE.search(chunk)
            case_no = re.sub(r"\s+", "", case.group(1)) if case else ""
            ident = case_no or flat[:80]
            if ident in seen:
                continue
            seen.add(ident)
            respondent = bool(re.search(r"\b(vs|v s|versus)\b", flat[:at]))
            sections = re.findall(r"\bsec(?:tion)?\.?\s*(\d{1,3}(?:\s*\(\d+\))?)", chunk, re.I)
            purpose = _PURPOSE.search(chunk)
            parties = _parties(chunk)
            out.append({"case_no": case_no, "matched": name, "respondent": respondent,
                        "ibc": bool(re.search(r"\bIB\b|I\.B|IBC", chunk)),
                        "scheme": bool(re.search(r"\bCAA\b|230\s*-\s*232", chunk)),
                        "oppression": bool(re.search(r"\b24[12]\b", chunk)),
                        "sections": [re.sub(r"\s+", "", s) for s in sections][:4],
                        "purpose": purpose.group(1).lower() if purpose else "",
                        "parties": parties})
    return out


_FORM_END = re.compile(r"^(?:limited|ltd\.?|llp|\(?opc\)?)$", re.I)
_SKIP = {"sec", "section", "under", "ibc", "for", "order", "orders", "admission", "hearing",
         "main", "case", "motion", "second", "first", "new", "cp", "m/s", "m/s.", "mentioning",
         "clarification", "pronouncement", "admitted", "on"}


def _parties(chunk: str) -> str:
    """The "X Vs Y" of the item, as printed: the names either side of "Vs", each cut at
    the list's own column words and at the company-form word that ends a name."""
    words = re.sub(r"\s+", " ", chunk).split(" ")
    vs = next((i for i, w in enumerate(words) if w.lower().rstrip(".") in ("vs", "v/s",
                                                                          "versus")), None)
    if vs is None:
        return ""
    left: list[str] = []
    for w in reversed(words[max(0, vs - 10):vs]):
        if w.lower() in _SKIP or re.fullmatch(r"[\d().,/-]+", w) or "/" in w and "(" in w:
            break
        left.insert(0, w)
    right: list[str] = []
    for w in words[vs + 1:vs + 14]:
        right.append(w)
        if _FORM_END.match(w):
            break
    if not left or not right:
        return ""
    return f"{' '.join(left)} Vs {' '.join(right)}"[:200]


def meaning(m: dict[str, Any]) -> tuple[str, str]:
    """(severity, the plain reading) — never more than the list says."""
    sec = ", ".join(m["sections"])
    if m["scheme"]:
        return "GOOD", "a scheme of arrangement (sections 230-232): restructuring, not insolvency"
    if m["ibc"]:
        if "10" in m["sections"] and not m["respondent"]:
            return "UGLY", "its own insolvency application (IBC section 10)"
        if m["respondent"]:
            stage = f" — listed: {m['purpose']}" if m["purpose"] else ""
            return ("UGLY" if m["purpose"] == "liquidation" else "BAD",
                    f"respondent in an insolvency petition (IBC {sec or 'section n.s.'}): "
                    f"a creditor says it is owed money; a petition, not an admission{stage}")
        return "BAD", ("petitioner in an insolvency matter: it is owed money by a company "
                       "in or near insolvency")
    if m["oppression"]:
        return "BAD", "an oppression and mismanagement matter (sections 241-242)"
    return "BAD", "a matter listed before the tribunal" + (f" (section {sec})" if sec else "")


def records_for(text: str, firm: dict[str, Any], listing: dict[str, str],
                items: list[tuple[str, str]] | None = None) -> list[dict[str, Any]]:
    """The firm's matters in one cause list, as official records to file."""
    out = []
    bench = re.sub(r"\s*Court.*$", "", listing.get("court") or "").strip() or "NCLT"
    for m in find_matters(text, firm, items):
        sev, said = meaning(m)
        what = m["parties"] or m["matched"]
        title = (f"NCLT {bench}: {m['case_no'] or 'matter'} — {what} "
                 f"({said.split(':')[0]}{'; ' + m['purpose'] if m['purpose'] else ''})")
        out.append({"title": title[:400], "url": listing["url"], "source": "NCLT",
                    "via": "NCLT cause list", "when": listing.get("date") or "",
                    "snippet": f"Listed before {listing.get('court') or 'the tribunal'} on "
                               f"{_day(listing.get('date') or '')}: {said}."[:400],
                    "official": True, "record_type": "cause list", "severity": sev,
                    "category": "nclt", "matched": m["matched"]})
    return out


def _day(ymd: str) -> str:
    try:
        return datetime.strptime(ymd, "%Y%m%d").strftime("%d %b %Y")
    except ValueError:
        return "the list's date"


async def fetch_index(client: httpx.AsyncClient, pages: int = 2, *,
                      timeout: float = 30.0) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for p in range(max(1, pages)):
        resp = await client.get(INDEX + (f"?page={p}" if p else ""), headers=HEADERS,
                                timeout=timeout, follow_redirects=True)
        resp.raise_for_status()
        rows = index_rows(resp.text)
        if not rows:
            break
        out.extend(r for r in rows if all(r["url"] != o["url"] for o in out))
    return out


async def fetch_list(client: httpx.AsyncClient, url: str, *,
                     timeout: float = 60.0) -> str:
    """One cause list's text. A file too large, or not a PDF, is an error the caller names."""
    resp = await client.get(url, headers=HEADERS, timeout=timeout, follow_redirects=True)
    resp.raise_for_status()
    data = resp.content
    if len(data) > MAX_PDF_BYTES:
        raise ValueError(f"cause list larger than {MAX_PDF_BYTES // 1_000_000} MB")
    if data[:5] != b"%PDF-":
        raise ValueError("not a PDF")
    return await asyncio.to_thread(pdf_text, data)

