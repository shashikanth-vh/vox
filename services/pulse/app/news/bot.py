"""The bridge to an outside search agent (Grok Bot on a monthly seat).

The analyst's own search desk (``analyst.discover``) is paid per call. A Grok Bot routine
on a monthly seat can do the same searching for a flat price; this module is PULSE's side
of that arrangement. The Bot never touches the Register and is never trusted with the
desk's judgement of record:

- it asks PULSE for tonight's firms (``worklist``): each firm's PUBLIC identity only (the
  same ``public_profile`` door as the API path), the window to search — a month on a
  firm's first search, then from its last good one — and the events already known;
- it reports what it found per firm in the analyst's own form (``NEWS_SCHEMA``);
- PULSE opens every link itself (``check_link``): a public page or document that names the
  firm (or the linked company the story is about), or an official site's document. A link
  that fails is held as VERIFY, saying why — the Bot's word alone never files a finding
  as established;
- the verdicts then take the same road as the analyst's: event memory, repeat or update,
  dedupe, filing as the radar's own rows.

Nothing here spends money: the Bot's searching is billed to its seat.
"""

from __future__ import annotations

import asyncio
import html
import io
import ipaddress
import re
import socket
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from app.news import analyst as ana
from app.news import names as nm
from app.news import reading as rd

# A document on these sites is the source itself (a filing, an order, a rationale); for
# these it checks only that the document opens. A document anywhere else is read.
OFFICIAL_SITES = ("bseindia.com", "nseindia.com", "sebi.gov.in", "nclt.gov.in", "ibbi.gov.in",
                  "crisilratings.com", "crisil.com", "icra.in", "careratings.com",
                  "careedge.in", "indiaratings.co.in", "acuite.in", "mca.gov.in",
                  "ecourts.gov.in")
# A report is checked inside one request, and the edge gives a request 60 s: at most 15
# links, six opened at once, 12 s each.
# The outside search agents PULSE knows, by the name each sends in ``X-Bot-Agent``, and
# the label its finds carry ("<label> search" in ``via``). A caller that names none is
# the Grok Bot, as before the second agent existed.
AGENTS = {"grok": "Grok Bot", "claude": "Claude"}


# Sites behind a sign-in wall. PULSE does not open them (they answer a server with a
# login page, and their terms forbid scraping); an agent reads them through its own
# search engine's index. A find there is filed on the agent's verbatim quote, worded as
# a claim (``accept``): the desk's rule is that nothing is presented as established
# unless a source that was read says it.
SOCIAL_SITES = {"linkedin.com": "LinkedIn", "x.com": "X", "twitter.com": "X",
                "facebook.com": "Facebook", "instagram.com": "Instagram"}
QUOTE_MAX = 600


def social_of(url: str) -> str:
    """The social site a link is on ("LinkedIn", "X" …), or ""."""
    host = (urlparse(url).hostname or "").lower()
    return next((label for site, label in SOCIAL_SITES.items()
                 if host == site or host.endswith("." + site)), "")


def agent_key(name: str | None) -> str:
    """Which agent is calling (its X-Bot-Agent); an unknown or missing name is Grok."""
    key = str(name or "").strip().lower()
    return key if key in AGENTS else "grok"


def agent_source(name: str | None) -> str:
    """The label for an agent's finds; an unknown or missing name is the Grok Bot."""
    return AGENTS[agent_key(name)]


# What a FULL sweep covers. PULSE's own monitor already runs the firm's name through the
# news search every hour; an agent earns its place by what that cannot do — settle who
# the firm is, read the rating agencies' rationales, the exchanges', tribunals' and
# insolvency board's records, the local-language press and the promoters' own trouble —
# by BREADTH: many searches from many angles. Titles and snippets are enough to judge
# by (the desk's decision, 11 Dec 2026); opening a page is for confirming, not required.
# A report is measured against this for the record (the run ledger) and told what it
# skipped; nothing is held back for it.
FULL_MIN_QUERIES = 10
# A DEEP check (``worklist_entry(deep=True)``) is the full method READ, not skimmed: the
# firms that matter most to the desk, once a week each, with the pages opened and the
# natural sources searched. Unlike the full sweep it is held to a floor of pages opened —
# the desk's call of 18 Dec 2026, after the agents were found judging on snippets alone.
DEEP_MIN_QUERIES = 15
DEEP_MIN_PAGES = 5
_NATURAL = ("the natural sources: LinkedIn posts, employee reviews, tenders, the firm's own "
            "website", re.compile(
                r"linkedin|glassdoor|ambitionbox|indeed\.|justdial|gem\.gov|eprocure|"
                r"tender|youtube|complaint|review", re.I))
# Only a guard against a runaway report. Agents list their queries first and the pages they
# opened last, so a low cap cut the pages and called a thorough check short (60 did).
SEARCHED_MAX = 1000
_STRANDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("who the firm is: the company registry (MCA, the CIN, a registry mirror)", re.compile(
        r"\bmca\b|ministry of corporate|\bcin\b|registered office|zaubacorp|tofler|"
        r"instafinancials|thecompanycheck|falconebiz|\b[ul]\d{5}[a-z]{2}\d{4}[a-z]{3}\d{6}\b",
        re.I)),
    ("the rating agencies' own sites (CRISIL, ICRA, CARE, India Ratings, Acuite)",
     re.compile(r"crisil|icra|careratings|care ratings|careedge|india ?ratings|"
                r"acuit[eé]|brickwork|infomerics", re.I)),
    ("the exchanges, SEBI, NCLT, IBBI and the courts", re.compile(
        r"ibbi|nclt|nclat|bseindia|nseindia|\bbse\b|\bnse\b|sebi|ecourts|e-courts|\bdrt\b|"
        r"sarfaesi|high court|supreme court", re.I)),
)


# The press of the state a firm is in carries a district-level raid, strike or default
# days before English does, so a full or deep check is held to that state's own language
# as well as Hindi. Both were always asked for; until 19 Dec 2026 either one passed, and
# a Karnataka firm searched only in Hindi was marked complete.
# state: (its language, the language's script, the names and cities it is written by,
# its code in a CIN and on the desk's records).
_STATE_LANGUAGES: tuple[tuple[str, str, str, str], ...] = (
    ("Kannada", "\u0c80-\u0cff", "karnataka|bengaluru|bangalore|mysuru|mysore|hubli|hubballi|"
     "mangaluru|mangalore|belagavi|belgaum", "ka"),
    ("Tamil", "\u0b80-\u0bff", "tamil ?nadu|chennai|coimbatore|madurai|tiruppur|tirupur|"
     "hosur|puducherry|pondicherry", "tn|tz|py"),
    ("Telugu", "\u0c00-\u0c7f", "telangana|andhra(?: pradesh)?|hyderabad|secunderabad|"
     "visakhapatnam|vizag|vijayawada", "tg|ts|tl|ap"),
    ("Gujarati", "\u0a80-\u0aff", "gujarat|ahmedabad|surat|vadodara|rajkot|gandhinagar", "gj"),
    ("Marathi", "\u0900-\u097f", "maharashtra|mumbai|pune|nagpur|nashik|thane", "mh"),
    ("Bengali", "\u0980-\u09ff", "west bengal|kolkata|howrah|tripura", "wb|tr"),
    ("Assamese", "\u0980-\u09ff", "assam|guwahati", "as"),
    ("Malayalam", "\u0d00-\u0d7f", "kerala|kochi|cochin|thiruvananthapuram|kozhikode", "kl"),
    ("Punjabi", "\u0a00-\u0a7f", "punjab|ludhiana|mohali|amritsar|jalandhar", "pb"),
    ("Odia", "\u0b00-\u0b7f", "odisha|orissa|bhubaneswar|cuttack", "od|or"),
    ("Hindi", "\u0900-\u097f", "delhi|haryana|rajasthan|uttar pradesh|madhya pradesh|bihar|"
     "jharkhand|chhattisgarh|uttarakhand|himachal|chandigarh|gurgaon|gurugram|noida|jaipur|"
     "lucknow|indore|bhopal", "dl|ncr|hr|rj|up|ur|mp|br|jh|cg|ct|uk|ut|hp|ch"),
)
_SCRIPT = {lang: re.compile(f"[{span}]") for lang, span, _, _ in _STATE_LANGUAGES}
# Marathi and Hindi share a script. Marathi is told by the letters Hindi does not write
# (ळ, ऱ, the ॅ of बॅटरी, the व्ह of एन्व्हायरो) and by words and endings of its own.
_MARATHI = re.compile("[\u0933\u0931\u0945\u0972]|व्ह|मराठी|बातमी|बातम्या|फसवणूक|गुन्हा|थकीत|थकबाकी|अपघात|"
                      "पगार|तक्रार|गुंतवणूक|प्रकल्प|आणि|आहे|नाही|च्या|मध्ये")
_CIN_STATE = re.compile(r"\b[LU]\d{5}([A-Z]{2})\d{4}[A-Z]{3}\d{6}\b", re.I)


def _language_of(text: str) -> str:
    """The language of the state a place is written in: the LAST state or city named (an
    address ends with its state), or a bare state code; "" when none is."""
    low = text.strip().lower()
    last, found = -1, ""
    for lang, _, places, codes in _STATE_LANGUAGES:
        if re.fullmatch(codes, low):
            return lang
        for m in re.finditer(rf"\b(?:{places})\b", low):
            if m.start() > last:
                last, found = m.start(), lang
    return found


def _cin_language(cin: Any) -> str:
    """The language of the state a CIN was issued in; "" for anything that is not one."""
    m = _CIN_STATE.search(str(cin or ""))
    return _language_of(m.group(1)) if m else ""


def state_language(firm: dict[str, Any], card: dict[str, Any] | None = None) -> str:
    """The language of the firm's own state, or "" when PULSE does not know where it is.
    From the identity card (``card``: the one a report brings; else the one on file) —
    the state inside the CIN, then the registered office up to its first bracket or
    semicolon (agents note branches and older addresses after it) — and then the desk's
    record.
    A card marked unconfirmed may be another company's, so it settles nothing."""
    for c in (card, firm.get("card")):
        if not isinstance(c, dict) or _UNSETTLED.search(str(c.get("legal_name") or "")):
            continue
        office = re.split(r"[(;]", str(c.get("registered_office") or ""))[0]
        if lang := _cin_language(c.get("cin")) or _language_of(office):
            return lang
    return (_cin_language(firm.get("cin")) or _language_of(str(firm.get("state") or ""))
            or _language_of(str(firm.get("city") or "")))


def languages_missing(searched: list[str], language: str) -> list[str]:
    """What the searches lack of Hindi and the state's ``language``, in words the agent
    can act on. With no state known, any one Indian language is enough."""
    ran = [s for s in searched if not is_page(s)]
    if not language:
        return [] if any(re.search("[\u0900-\u0dff]", s) for s in ran) else [
            "a search in Hindi or the state's own language"]
    out = []
    # Only where Marathi is asked for beside it must Hindi be told from it: elsewhere a
    # brand spelt the Marathi way is still a Hindi search.
    if not any(_SCRIPT["Hindi"].search(s) and not (language == "Marathi" and _MARATHI.search(s))
               for s in ran):
        out.append("a search in Hindi (written in Devanagari)")
    if language == "Marathi":
        if not any(_MARATHI.search(s) for s in ran):
            out.append("a search in Marathi, the state's own language, in Marathi words "
                       "(दिवाळखोरी, फसवणूक, बातम्या)")
    elif language != "Hindi" and not any(_SCRIPT[language].search(s) for s in ran):
        out.append(f"a search in {language}, the state's own language, in its script")
    return out


def grade(searched: list[str], people: list[str], *, deep: bool = False,
          language: str = "") -> dict[str, Any]:
    """Whether a report shows a FULL sweep (or, ``deep``, a deep check), from the agent's
    own list of what it ran and opened. ``missing`` says, in words the agent can act on,
    what was not done. ``language``: the firm's state's (``state_language``)."""
    searches, pages = searched_counts(searched)
    text = "\n".join(searched)
    strands = (*_STRANDS, _NATURAL) if deep else _STRANDS
    missing = [what for what, pattern in strands if not pattern.search(text)]
    missing += languages_missing(searched, language)
    names = [n.strip().lower() for n in people if len(n.strip()) >= 4]
    if names and not any(n in text.lower() for n in names):
        missing.append("the promoters and directors by name")
    least = DEEP_MIN_QUERIES if deep else FULL_MIN_QUERIES
    if searches < least:
        missing.insert(0, f"at least {least} searches (you ran {searches})")
    if deep and pages < DEEP_MIN_PAGES:
        missing.insert(0, f"at least {DEEP_MIN_PAGES} pages opened and read, their addresses "
                          f"in \"searched\" (you opened {pages})")
    return {"ok": not missing, "searches": searches, "pages": pages, "missing": missing}


def _named(name: str, queries: list[str]) -> bool:
    """Whether one of the searches was run under this person: the first and the last
    word of the name in the same query (a middle name is often left out)."""
    words = re.findall(r"\w+", name.lower())
    return bool(words) and any(words[0] in q and words[-1] in q for q in queries)


def grade_daily(searched: list[str], people: list[str], *, language: str = "") -> dict[str, Any]:
    """Whether a DAILY report shows the two things a short check must still do, from the
    agent's own list: the Indian-language searches, and a search under EVERY promoter
    and director on record. A daily check is short on purpose, so no number of searches
    is asked for — but a promoter's arrest is printed under the promoter's name, and a
    check that never searched it has not looked. ``missing`` names who was left out."""
    searches, pages = searched_counts(searched)
    ran = [s.lower() for s in searched if not is_page(s)]
    missing = languages_missing(searched, language)
    left = [n for n in people if len(n.strip()) >= 4 and not _named(n, ran)]
    if left:
        missing.append("a search under each promoter and director by name, with adverse "
                       "words (several names in one query is fine): " + "; ".join(left))
    return {"ok": not missing, "searches": searches, "pages": pages, "missing": missing}


def people_of(firm: dict[str, Any], card: dict[str, Any] | None) -> list[str]:
    """The public promoters and directors the agent was given or found."""
    given = [p["name"] for p in ana.public_profile(firm).get("directors_and_promoters", [])]
    found = list((card or {}).get("promoters_and_directors") or [])
    return list(dict.fromkeys(n for n in (_bare_name(str(x)) for x in [*given, *found])
                              if n))[:12]


def _bare_name(entry: str) -> str:
    """A person's name without the role an agent writes beside it ("Ravi Mehra
    (Chairman and MD)", "Ravi Menon - Director"): the searches carry the name alone."""
    name = re.sub(r"\s*[(\[].*?[)\]]", "", entry)
    return re.split(r"\s+[-–—|]\s+|,|;", name)[0].strip()


# An agent sometimes labels the pages it opened ("OPENED: https://…", "read - https://…").
# Such an entry is a page; one it says it could not read is not.
_PAGE_LABEL = re.compile(r"^\s*(?:opened|read|fetched|page)\b[^:\n]{0,20}[:\-–]\s*"
                         r"(?:https?://|www\.)", re.I)
_NOT_READ = re.compile(r"not read|unread|could ?n[o']?t|can ?not|cannot|failed|blocked|"
                       r"\b40[0-9]\b|\b50[0-9]\b|paywall|refused|timed? ?out|error", re.I)


def is_page(entry: str) -> bool:
    s = entry.strip()
    if s.lower().startswith(("http://", "https://", "www.")):
        return True
    return bool(_PAGE_LABEL.match(s)) and not _NOT_READ.search(s)


def searched_counts(searched: list[str]) -> tuple[int, int]:
    """(searches, pages) in an agent's ``searched`` list: an address (bare or labelled
    as opened) is a page it opened, anything else a query it ran. The agent's own
    account, counted as given."""
    pages = sum(1 for s in searched if is_page(s))
    return len(searched) - pages, pages


MAX_ITEMS = 15
_LINK_TIMEOUT_S = 12.0
_MAX_PAGE_BYTES = 3_000_000
_MAX_PDF_BYTES = 10_000_000
_PDF_PAGES = 12
_REDIRECTS = 4
# The whole fetch, redirects and body included: a server that drips a byte at a time
# answers inside each phase's timeout and would otherwise hold a link check open for good.
_FETCH_DEADLINE_S = 30.0
# NAT64 prefixes: an IPv6 address there IS an IPv4 address behind a translator — the
# box's own network included — though Python calls the well-known one global.
_NAT64 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))


def _global(addr: str) -> bool:
    ip = ipaddress.ip_address(addr.split("%")[0])
    return ip.is_global and not any(ip in net for net in _NAT64)


def _public_host(host: str) -> bool:
    """Whether every address the host resolves to is on the public internet. PULSE
    fetches what an outside agent names: it must never be steered at the box itself, the
    cloud's metadata service or the private network behind it."""
    if not host:
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError):
        return False
    addrs = {info[4][0] for info in infos}
    return bool(addrs) and all(_global(str(a)) for a in addrs)


_FORM_RX = re.compile(r"\b(private|pvt|limited|ltd|llp|india)\b\.?", re.I)
# The forms a foreign parent carries, at the end of its name only.
_ABROAD_RX = re.compile(r"[\s,]+(?:asa|as|plc|gmbh|ag|se|inc|corp|corporation|pte|llc|oy|bv|b\.v|"
                        r"co)\.?$", re.I)
# The other names an identity card gives in words: "(trades as ZE VO / ZEVO)", "(brand:
# Solvanta)", "(formerly Kestrel Enviro Engineers Limited)".
_AKA_RX = re.compile(r"\b(?:trad(?:es|ing) as|trade ?name|brand(?:ed)?(?: as| name)?|formerly|"
                     r"also known as|a\.?k\.?a\.?)\b\s*:?\s*([^;()]+)", re.I)
# … and "Operating company behind the Zappo Electric brand".
_BRAND_RX = re.compile(r"\b(?:behind|under|operates|owns|runs) the ((?:[A-Z][\w&'-]*\s){1,3})brand\b")
# A card that says it did not settle which company this is gives no name to go by.
_UNSETTLED = re.compile(r"^\W*(?:unconfirmed|unresolved|not established|unknown|none)\b|"
                        r"unconfirmed|not confirmed|no registered company", re.I)
# Websites that are someone else's: the first label of the address names the host.
_HOSTED = ("linkedin", "facebook", "instagram", "indiamart", "google", "justdial", "wixsite",
           "wordpress", "blogspot", "tradeindia", "zaubacorp", "tofler", "github", "youtube")
# Links an agent may state between the firm and the company a story is about, where a
# page naming only that company is still the right page.
_LINKED = ("parent", "subsidiary", "sister", "shareholder", "guarantor", "promoter")
# Words that end a company's name without telling it apart, beyond ``names.GENERIC``.
_TAIL = frozenset("clean manufacturing businesses carbon sustainable transmission".split())


def _clean(name: Any) -> str:
    """A name without its brackets and company-form words; "" when too little is left to
    recognise a company by ("Land", "Green Energy")."""
    n = _FORM_RX.sub(" ", re.sub(r"\([^)]*\)?", " ", str(name or "")))
    n = re.sub(r"\s+", " ", n).strip(" .,-:'\"")
    while (bare := _ABROAD_RX.sub("", n)) != n:
        n = bare.strip(" .,-")
    coined = re.search(r"[a-z][A-Z]", n) is not None
    return n if len(n) >= 4 and (coined or not nm.too_common(n)) else ""


def _short(name: str) -> str:
    """The one coined word of a name ("Fabrikon" of "Fabrikon Manufacturing Businesses"),
    by the radar's own test of what is distinctive, or an acronym or a word with a capital
    inside it ("QRT Consultants", "SunWay Power"); "" when there is none."""
    words = name.split()
    while len(words) > 1 and words[-1].lower() in _TAIL | nm.GENERIC:
        words.pop()
    if len(words) != 1:
        return ""
    w = words[0]
    if re.search(r"[a-z][A-Z]", w) or (w.isupper() and w.isalpha() and len(w) == 4):
        return w
    return nm.short_name(w + " Energy") or ""


def _card(firm: dict[str, Any]) -> dict[str, Any]:
    card = firm.get("card")
    return card if isinstance(card, dict) else {}


def _names(firm: dict[str, Any]) -> list[str]:
    """What a page must print to be about the firm: any of its names, as the desk or the
    resolved identity card has them — the legal name, the names it trades under, the brand
    its website carries, and its one coined word. The press writes "MOVEV" and "Solvanta",
    never the registered name."""
    card = _card(firm)
    legal = str(card.get("legal_name") or "")
    if _UNSETTLED.search(legal):
        card, legal = {}, ""
    out = [_clean(n) for n in (firm.get("name"), firm.get("legal_name"),
                               *(firm.get("aliases") or []),
                               re.split(r"[;(\u2013\u2014]|\s-\s", legal)[0])]
    for said in _AKA_RX.findall(legal):
        out += [_clean(n) for n in re.split(r"\s*/\s*|\bor\b", said.split(",")[0])]
    out += [_clean(n) for n in _BRAND_RX.findall(str(card.get("parent_or_group") or ""))]
    if not re.search(r"\bgroup\b", str(firm.get("name") or ""), re.I):
        # A group is recognised whole: the word before it is a family, a deity or a place.
        out += [_short(n) for n in out if n]
    site = re.search(r"(?:https?://)?(?:www\.)?([a-z0-9-]+)\.[a-z]{2,}",
                     str(card.get("website") or "").lower())
    if site and site.group(1) not in _HOSTED:
        out.append(_clean(site.group(1)))
    if not any(out):
        # A firm called only by an everyday word is still recognised by it, as before.
        out = [re.sub(r"\s+", " ", _FORM_RX.sub(" ", str(n or ""))).strip(" .,-")
               for n in (firm.get("name"), firm.get("legal_name"))]
        out = [n for n in out if len(n) >= 4]
    return list(dict.fromkeys(n for n in out if n))


def _prints(text: str, name: str) -> bool:
    """Whether a text prints a name as a word of its own: "ZEVO" is "ZE VO", and "Pavo" is
    not in "Pavone"."""
    parts = re.findall(r"\w+", name)
    # "ReNew" is a company and "renew" a verb: such a name counts only as it is written.
    exact = len(parts) == 1 and re.search(r"[a-z][A-Z]", name) and nm.too_common(name)
    return bool(parts) and re.search(
        r"(?<!\w)" + r"[\W_]{0,3}".join(map(re.escape, parts)) + r"(?!\w)", text,
        0 if exact else re.I) is not None


def linked_names(firm: dict[str, Any], link: str, subject: str) -> list[str]:
    """The names of a parent, subsidiary, promoter … a story is about, when the firm's
    identity card (or the desk's note in brackets) already ties it to the firm. An agent's
    word alone ties nothing: a company the card does not know is not linked by one story."""
    if link not in _LINKED:
        return []
    full = _clean(re.split(r"[/,;]", re.sub(r"\([^)]*\)?", " ", subject or ""))[0])
    names = [n for n in (full, _short(full)) if n]
    card = _card(firm)
    people = card.get("promoters_and_directors")
    known = " ".join([str(firm.get("name") or ""), str(card.get("parent_or_group") or ""),
                      str(card.get("listed_as") or ""),
                      *(str(p) for p in (people if isinstance(people, list) else []))])
    return names if any(_prints(known, n) for n in names) else []


def _pdf_words(data: bytes) -> str:
    """The words of a document's first pages; "" for a scan or a file that will not parse."""
    from pypdf import PdfReader

    try:
        pages = PdfReader(io.BytesIO(data)).pages
        return " ".join((pages[i].extract_text() or "")
                        for i in range(min(len(pages), _PDF_PAGES)))
    except Exception:  # noqa: BLE001 - a broken file from the web is "not read", never an error
        return ""


async def fetch_page(client: httpx.AsyncClient, url: str) -> tuple[bytes | None, str, str, str]:
    """(body, content type, final address, why not). Opened by PULSE: http(s) only, public
    hosts only, each redirect checked again, a few MB at most, ``_FETCH_DEADLINE_S`` in all."""
    try:
        return await asyncio.wait_for(_fetch_page(client, url), _FETCH_DEADLINE_S)
    except TimeoutError:
        return None, "", url, f"the page did not open within {int(_FETCH_DEADLINE_S)} s"


async def _fetch_page(client: httpx.AsyncClient, url: str) -> tuple[bytes | None, str, str, str]:
    for _ in range(_REDIRECTS + 1):
        parts = urlparse(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None, "", url, "not a web link"
        if not await asyncio.to_thread(_public_host, parts.hostname):
            return None, "", url, "the link does not point at a public web site"
        try:
            async with client.stream("GET", url, follow_redirects=False,
                                     timeout=_LINK_TIMEOUT_S) as resp:
                if resp.is_redirect and resp.headers.get("location"):
                    url = urljoin(url, resp.headers["location"])
                    continue
                if resp.status_code != 200:
                    return None, "", url, f"the page did not open (HTTP {resp.status_code})"
                kind = resp.headers.get("content-type", "").lower()
                most = _MAX_PDF_BYTES if "pdf" in kind else _MAX_PAGE_BYTES
                body = b""
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > most:
                        break
        except httpx.HTTPError as exc:
            return None, "", url, f"the page did not open ({type(exc).__name__})"
        return body, kind, url, ""
    return None, "", url, "too many redirects"


def is_pdf(body: bytes, kind: str) -> bool:
    return "pdf" in kind or body[:5] == b"%PDF-"


async def page_words(body: bytes, kind: str) -> str:
    """What a page or a document says, as one line of text; "" for a scan."""
    if is_pdf(body, kind):
        text = await asyncio.to_thread(_pdf_words, body)
    else:
        text = html.unescape(re.sub(r"<[^>]+>", " ", body.decode("utf-8", "replace")))
    return re.sub(r"\s+", " ", text).strip()


# The note a link carries when it is taken without being read: an official site's scan.
NOT_READ = "not read: "


async def check_link(client: httpx.AsyncClient, url: str, firm: dict[str, Any],
                     linked: list[str] | None = None) -> tuple[bool, str]:
    """(confirmed, why not). The page is opened by PULSE (``fetch_page``). A page that
    prints only one of ``linked`` (``linked_names``) is confirmed and says so, with the
    name: it is about that company.

    A document on an official site is read like any other: an ICRA rationale about a
    namesake, or a cause list that does not name the firm, is not the firm's record
    because the site is official. Only a document there that has no words to read (a
    scan) is taken on its address — and says so (``NOT_READ``), never "confirmed"."""
    body, kind, url, why = await fetch_page(client, url)
    if body is None:
        return False, why
    text = await page_words(body, kind)
    if is_pdf(body, kind) and not text:
        if ana._site(ana._host(url)) in OFFICIAL_SITES:
            return True, (NOT_READ + "a scanned document on an official site; PULSE could "
                                     "not read its words, so it is taken on its address alone")
        return False, ("a document PULSE cannot read (a scan, or too large), on a site "
                       "that is not an official source")
    if any(_prints(text, n) for n in _names(firm)):
        return True, ""
    other = next((n for n in linked or [] if _prints(text, n)), "")
    if other:
        return True, f"the page names {other}, not the firm"
    return False, "PULSE opened the page but it does not name the firm"


COVERED_WITHIN_S = 24 * 3600.0


def covered(st: dict[str, Any], official: dict[str, Any], now: float) -> dict[str, Any]:
    """What PULSE has read for a firm itself in the last day, so an agent does not spend a
    search on it. Only what really ran: a source that failed or is late is not claimed."""
    return {"name_search": now - float(st.get("last_ok") or 0) < COVERED_WITHIN_S,
            "official": sorted(k for k, v in official.items() if isinstance(v, dict)
                               and v.get("ok")
                               and now - float(v.get("at") or 0) < COVERED_WITHIN_S)}


def worklist_entry(firm: dict[str, Any], window: tuple[str, str], first_sweep: bool,
                   events: list[dict[str, Any]], *, daily_only: bool = False,
                   leads: list[dict[str, Any]] | None = None, deep: bool = False,
                   covers: dict[str, Any] | None = None) -> dict[str, Any]:
    """One firm as the Bot is given it: public facts, the window, what the desk has.
    ``daily_only``: the daily depth even for a firm whose identity is not settled.
    ``deep``: this firm's weekly deep check (over ``daily_only``; a lead still wins).
    ``leads``: adverse stories PULSE found itself and wants taken further — the firm is
    then given at the "lead" depth, whatever else it would have had.
    ``covers``: what PULSE has itself read for this firm today (``covered``)."""
    profile = ana.public_profile(firm)
    card = firm.get("card") if isinstance(firm.get("card"), dict) else None
    if card:
        profile["resolved_earlier"] = {k: card[k] for k in (
            "legal_name", "cin", "registered_office", "listed_as", "website", "business",
            "parent_or_group", "promoters_and_directors", "confidence") if card.get(k)}
    # A firm whose identity was settled on an earlier sweep gets the DAILY depth: a
    # search or two over its short window, not the identity work and the full desk
    # again — the whole book every day fits a flat seat's weekly usage only this way.
    daily = daily_only or (bool(card) and not first_sweep)
    own = state_language(firm)
    languages = ["English", "Hindi", *([own] if own and own != "Hindi" else [])]
    shown = [{k: ld.get(k) for k in ("title", "url", "when", "severity", "found_by")}
             for ld in (leads or [])]     # all of them: every lead handed is then cleared
    return {"firm": str(firm["id"]), "profile": profile,
            "window": {"from": window[0], "to": window[1]}, "first_sweep": first_sweep,
            "depth": "lead" if shown else "deep" if deep else "daily" if daily else "full",
            "languages": languages, **({"leads": shown} if shown else {}),
            **({"pulse_covers": covers} if covers else {}),
            "known_events": [{"key": e.get("key"), "type": e.get("type"),
                              "stage": e.get("stage"), "what": e.get("what"),
                              "date": e.get("date")}
                             for e in events[-ana.KNOWN_EVENTS_SHOWN:]]}


async def accept(client: httpx.AsyncClient, raw: dict[str, Any], firm: dict[str, Any],
                 *, source: str = "Grok Bot") -> dict[str, Any]:
    """The Bot's report for one firm, checked: ``items`` (articles with verdicts, ready to
    file), ``unlinked``, ``namesakes``, ``searched``, ``card``, ``checks``."""
    sent = raw.get("items")
    sent = [it for it in sent if isinstance(it, dict)] if isinstance(sent, list) else []
    items = sent[:MAX_ITEMS]
    urls = list(dict.fromkeys(str(it.get("url") or "").strip() for it in items))
    # The companies tied to the firm that each link's stories say they are about. The card
    # this report brings counts beside the one on file.
    if "identity_card" not in raw and isinstance(raw.get("card"), dict):
        raw = {**raw, "identity_card": raw["card"]}     # agents use the short name too
    given = raw.get("identity_card")
    carded = firm if _card(firm) or not isinstance(given, dict) else {**firm, "card": given}
    linked: dict[str, list[str]] = {}
    for it in items:
        linked.setdefault(str(it.get("url") or "").strip(), []).extend(linked_names(
            carded, str(it.get("link") or ""), str(it.get("subject_entity") or "")))
    gate = asyncio.Semaphore(6)

    async def one(u: str) -> tuple[str, tuple[bool, str]]:
        async with gate:
            return u, await check_link(client, u, carded, linked.get(u))

    # A post on a sign-in site is not fetched: it is judged on the agent's quote.
    quotes = {str(it.get("url") or "").strip(): re.sub(r"\s+", " ", str(it.get("quote") or ""))
              .strip()[:QUOTE_MAX] for it in items}
    checked = dict(await asyncio.gather(*(one(u) for u in urls if u and not social_of(u))))
    for u in urls:
        if u and social_of(u):
            names = _names(carded)
            quote = quotes.get(u, "")
            checked[u] = (True, "") if quote and any(_prints(quote, n) for n in names) \
                else (False, f"a {social_of(u)} post PULSE cannot open, and the agent's quote "
                             "of it does not name the firm" if quote else
                      f"a {social_of(u)} post PULSE cannot open, sent without a quote")
    sites = {ana._site(ana._host(u)) for u, (ok, _) in checked.items() if ok}
    reader = ana.Analyst(ana.AnalystConfig())       # cleaning only: no key, no calls
    found, unlinked = reader._items({"items": items}, sites, firm)
    kept: list[dict[str, Any]] = []
    refused_social: list[str] = []
    for art in found:
        v = art["verdict"]
        v["model"] = source
        art["via"] = f"{source} search"
        ok, why = checked.get(art["url"], (False, "not checked"))
        channel = social_of(art["url"])
        if channel:
            # Settled by the agents, not a person (the desk's decision, 18 Dec 2026). A
            # post whose quote names the firm is filed in its bucket, worded as a claim;
            # a red resting on one post is amber until a second source says it (the desk's
            # "potential UGLY, to verify"); and the other agent is handed it as a
            # lead to corroborate. A post with no quote naming the firm is not filed.
            if not ok:
                refused_social.append(why)
                continue
            art["channel"] = channel
            v["channel"] = channel
            art["snippet"] = v["quote"] = quotes[art["url"]]
            if v["bucket"] == "UGLY":
                v["bucket"] = "BAD"
                v["capped_from"] = "UGLY"
            v["evidence_note"] = (
                f"a {channel} post, read by {source} through a search index (PULSE cannot "
                f"open {channel}); its words are quoted. A claim, not a finding"
                + (" — red once a second source confirms it" if v.get("capped_from") else ""))
            kept.append(art)
            continue
        elif ok and why and not why.startswith(NOT_READ) and v.get("link") not in _LINKED:
            # The page names only a linked company, and this story says it is the firm's own.
            ana.hold(v, f"{source}'s link could not be confirmed: {why}")
        elif not ok:
            ana.hold(v, f"{source}'s link could not be confirmed: {why}")
        elif v.get("evidence_url") and ana._site(ana._host(v["evidence_url"])) not in sites:
            v["evidence_url"] = art["url"]
        if ok and why and v["bucket"] != "VERIFY":
            v["evidence_note"] = why
        kept.append(art)
    found = kept
    card = raw.get("identity_card")
    clean_card: dict[str, Any] | None = None
    if isinstance(card, dict) and str(card.get("legal_name") or "").strip():
        people = card.get("promoters_and_directors")
        clean_card = {k: str(card.get(k) or "").strip()[:300] for k in ana._CARD_PROPS}
        clean_card["promoters_and_directors"] = [
            str(p).strip()[:120] for p in (people if isinstance(people, list) else [])
            if str(p or "").strip()][:12]
        if clean_card["confidence"] not in ("high", "medium", "low"):
            clean_card["confidence"] = "low"
    ran = raw.get("searched")
    searched: list[Any] = ran if isinstance(ran, list) else []
    # What is kept of the agent's own account is bounded — and what was cut is counted
    # and answered, never dropped in silence.
    searched_cut = {"entries": max(0, len(searched) - SEARCHED_MAX),
                    "shortened": sum(1 for v in searched[:SEARCHED_MAX] if len(str(v)) > 400)}
    return {"items": found, "unlinked": unlinked, "card": clean_card,
            "not_taken": len(sent) - len(items),
            "social_refused": refused_social,
            "namesakes": ana._texts(raw.get("namesakes_seen")),
            "searched": [str(v)[:400] for v in searched][:SEARCHED_MAX],
            **({"searched_cut": searched_cut} if any(searched_cut.values()) else {}),
            "checks": {"opened": len(checked),
                       "confirmed": sum(1 for ok, why in checked.values()
                                        if ok and not why.startswith(NOT_READ)),
                       "not_read": sum(1 for ok, why in checked.values()
                                       if ok and why.startswith(NOT_READ))}}


# How deep each firm is searched, and what "searched" must hold — shared word for word
# by the HTTP skill and the MCP connector's instructions, so the agents never drift.
DEPTHS = """THE DEPTHS — each firm says which ("depth"):
- "full" (a firm's first sweep, or one whose identity is not settled): the whole method
  above. PULSE's own monitor already runs the firm's NAME through the news search every
  hour; you are here for what that cannot find. A full sweep MUST include:
  (a) who the firm is — the company registry: MCA or a registry mirror, by CIN or name;
  (b) adverse news in English under the legal name AND the trading name;
  (c) the same in Hindi AND in the state's own language, each written in its script:
      "languages" names them when PULSE knows the state; when it lists only English and
      Hindi, add the language of the state you find the firm in. Both are checked. For
      Maharashtra use Marathi words, not Hindi ones;
  (d) each promoter and director by name;
  (e) the rating agencies' own sites (CRISIL, ICRA, CARE, India Ratings, Acuite);
  (f) the exchanges, SEBI, NCLT, IBBI and the courts;
  (g) the parent or group, when there is one; and X;
  (h) anything else about the company: its plants and projects, customers and
      offtakers, products and brands, tenders, jobs, complaints and reviews.
  At least 10 searches, from all these angles — sweep everything about the company.
  You may judge a story from its title and snippet; open a page only when the snippet
  leaves the identity or the event unclear. Check your list against (a) to (h) before
  you report. PULSE files whatever you
  send, and answers "depth_ok": false with what is "missing" when the list falls short:
  then do the missing parts and report the firm again. Five firms searched properly
  are worth more than fifty skimmed.
- "daily" (what is new since yesterday; do NOT research MCA, the CIN or who the firm is —
  profile.resolved_earlier, when given, is the firm): do NOT repeat what
  PULSE does itself. Its feeds read some 50 publishers every few minutes, and
  "pulse_covers" says what else it read for this firm in the last day: "name_search" is the
  firm's name in the English news index; "official" lists the rating agencies, regulators
  and tribunal it read whole. Leave those out, and spend the run on what it cannot see:
  (1) the local and regional press, in English, Hindi and the state's language, under the
  firm's name with adverse words — use the search tool with the widest index you have;
  (2) each linked company its entry names (parent, group, main power buyer);
  (3) the firm's name used by others (fraud in its name, fake dealership);
  (4) the NATURAL SOURCES below; (5) EVERY promoter and director the entry names
  (profile.directors_and_promoters, resolved_earlier.promoters_and_directors), each by
  full name in quotes with adverse words (fraud, arrested, FIR, cheating, default,
  raid) — three names to a query joined by OR, all the queries in ONE search call, so
  the whole board costs one call. PULSE checks each name against "searched" and answers
  "depth_ok": false with who is "missing". When "name_search" is false, search its name with adverse
  words and its business news yourself as well. An official source that is missing from
  "official" is yours to check. Follow every lead, and report every story you find. A name
  too common to tell apart: add its sector, state or promoters. When "first_sweep" is
  true the window is the firm's backlog (weeks, not a day): always do BOTH — the adverse
  search, then its name with its business news (funding, orders, projects, results,
  rating) — and report every separate event in the window. Report only stories
  published inside the window. Open a page ONLY to confirm something you found. Nothing
  found: report it empty and move on; leave identity_card out.
- "deep" (the firm's weekly deep check — the firms that matter most to the desk): the
  full method (a) to (h) above, READ rather than skimmed, over the window given (up to
  three months). At least 15 searches, and OPEN AND READ at least 5 pages: the rating
  rationale, the court or tribunal record, the firm's own website and news page, the
  stories that matter — every address you opened goes in "searched". Then the NATURAL
  SOURCES below, each one: LinkedIn posts by and about the firm, employee reviews,
  tenders, YouTube or local TV. Read the promoters' and the group's own trouble too.
  A deep check that is short of this is answered "depth_ok": false with what is
  "missing" — do it and report the firm again; until then it is offered again. Take
  your time: one firm checked deeply is the point of the run.
- "lead" (the firm carries "leads": adverse stories PULSE itself caught minutes or hours
  ago — from a publisher's feed, its own search or an official record): TAKE EACH LEAD
  FURTHER, as the desk's own reader would. (1) Confirm who it is about and the firm's ROLE
  (accused, respondent, petitioner, victim, impersonated name, counterparty). (2) Find
  the PRIMARY record — the court order or cause list, the rating rationale, the exchange
  filing, the regulator's order — and the first report, in its own language. (3) State
  the STAGE in words that do not overstate it ("petition filed, not admitted"; "FIR
  alleges"; "signed, subject to approvals"), amounts as published, in crore, "amount
  under verification" when copies differ ten-fold. (4) What came before and after: is it
  NEW, a LATE FIND, or an UPDATE of a known event? (5) The same matter at the parent,
  group and promoters. (6) The NATURAL SOURCES below on the same matter. Report every
  separate fact you can source as its own item; do not report the lead's own link
  again — PULSE has it.
"searched" lists the EXACT queries you ran and the sites you opened, word for word — not
labels like "adverse checks". A firm you did not really search is not reported: leave it,
and it is offered again later. A report that says "looked" when you did not is worse than
no report."""


# Beyond the news: where trouble shows before a newspaper prints it. Each agent works
# the channels its own tools reach best (``FOCUS``); both may use any of them.
NATURAL_SOURCES = """NATURAL SOURCES — beyond the news. Trouble shows here first: salaries unpaid, a
plant gone quiet, a director gone, a customer cheated. At every depth, after the news
searches, spend a search or two here (more at "lead" and "full"):
- LinkedIn, through your search engine only: site:linkedin.com/posts "<firm>"; employees'
  posts about unpaid salaries, layoffs, closure, "open to work" waves; a CFO, director or
  company secretary leaving (site:linkedin.com/in "<firm>" former OR "ex-"); the firm's
  own page announcing orders, commissioning, funding.
- X: posts by and about the firm, its promoters, its customers; local reporters.
- The firm's own website: its news or press page; a site gone dark or a lapsed domain is
  itself a signal (say so as WATCH, with the date you checked).
- Employee and customer voices: AmbitionBox, Glassdoor, Indeed reviews ("salary not
  paid", "no salary"); consumer complaint sites; Google Maps or Justdial reviews of a plant.
- Tenders and procurement: GeM, state e-procurement and discom portals — blacklisting,
  debarment, LoA or contract cancelled, bank guarantee invoked.
- YouTube and local TV channels (Hindi and the state's language) for a raid, a protest,
  a fire at a plant.
RULES FOR THESE: public pages only — NEVER sign in, never use an account, never fetch
behind a login wall. For a LinkedIn, X, Facebook or Instagram post send "quote": the
post's words VERBATIM (up to 600 characters) as your search result shows them, naming
the firm. PULSE cannot open those sites: it files the post on your quote, and a post
sent without a quote that names the firm is NOT filed. A red resting on one post is
filed amber until a second source confirms it — so look for that second source (a
news report, a filing, another post) and report it as its own item. A post is a CLAIM,
not a finding: word it so ("an employee's post alleges salaries unpaid
since <month>"), and state who posted it in role terms (employee, former employee,
customer, the firm itself) — never a private person's name."""

FOCUS = {
    "grok": """YOUR FOCUS (Grok): X first — search X for each firm, its brands and promoters, in
English, Hindi and the state's language; then LinkedIn through web search; then the
regional press. You reach X live: a post from the last hours is exactly what PULSE
cannot see.""",
    "claude": """YOUR FOCUS (Claude): you are the desk's reader. Start every run with the reading
queue — open every story before you judge it — then the worklist: the leads first, taken
to the primary record; then the deep checks, read in full; then the daily firms. Depth
over speed on a lead and a deep check: a run that checks three firms properly beats one
that skims fifty.""",
}


def instructions(base_url: str, agent: str | None = None) -> str:
    """The Bot's skill, written from the analyst's own rules so the two never drift.
    The Bot fetches it at the start of every run."""
    return f"""PRISM NEWS SWEEP — instructions for the search agent (served by PULSE; fetch afresh each run)

{ana.RULES}

{ana.DISCOVER_TASK}

{DEPTHS}

{NATURAL_SOURCES}

{FOCUS.get(agent_key(agent), "") if agent else ""}

HOW TO RUN, every night (send header X-Bot-Agent with your name — "claude" or "grok" — on
every call, so your finds carry it)
1. GET {base_url}/worklist?limit=3 (limit=25 when they are "daily") with header X-Bot-Key.
   The firms come leads first, then deep checks, then the rest.
   You get up to that many firms, each with
   "firm" (an id to send back), "profile" (public facts only), "window" (from, to), whether it
   is the firm's first sweep, and "known_events" the desk already has.
2. For EACH firm, search inside its window at the depth it gives (above): at "full",
   every part (a) to (h). Judge from titles and snippets; open a page only when they
   leave who or what unclear.
3. POST {base_url}/findings with header X-Bot-Key and the JSON body
   {{"firm": "<id>", "identity_card": {{...}}, "items": [...], "namesakes_seen": [...],
   "searched": [...]}} — identity_card has legal_name, cin, registered_office, listed_as,
   website, business, parent_or_group, promoters_and_directors (a list of names),
   confidence (high/medium/low) and basis; each item has headline, url, publisher,
   published, language and every verdict field named in the rules (identity,
   identity_basis, subject_entity, link, link_note, role, event_type, matter_id, stage,
   outcome, bucket, reject_code, what, meaning, next, amount_as_published,
   amount_inr_crore, amount_status, india_perimeter, event_date, first_public_date,
   evidence_url, read, same_event, novelty, what_new, confidence, confidence_reason),
   plus "quote" for a social post. EVERY
   separate event is an item, the most serious first: {MAX_ITEMS} a report, and the rest
   in another report of the same firm. Never leave one out for length.
   Post a firm's report even when you found nothing: an empty items list says "looked,
   nothing new", which is different from not looking.
4. If the answer says "depth_ok": false, do what its "missing" names for that firm and
   report it again before taking more firms.
5. Repeat from step 1 until the worklist is empty. If your usage runs short, stop after a
   firm you finished — never skim the rest to get through them: PULSE offers them again.
Never send anything but what you read on public pages. PULSE opens every link you give
it; a link that does not open or does not name the company is held for a person to check.
If PULSE answers an error, report it in this conversation instead of retrying blindly.

{rd.READING}
R1. GET {base_url}/reading?limit=25 with header X-Bot-Key: up to 25 stories, each with
    "story" (an id to send back), "firm", "profile", "known_events", headline, url,
    publisher, published, snippet and "radar_grade" (the headline's colour).
R2. POST {base_url}/readings with header X-Bot-Key and the JSON body
    {{"readings": [{{"story": "<id>", <every verdict field named in step 3>}}, ...]}} — one
    reading per story you were given, up to 25 a call. The answer says, per story, what
    PULSE did: read, re-graded, or set aside.
Unless your focus says when, work the reading queue after the worklist is empty, until
it answers no stories or your usage runs short.
"""
