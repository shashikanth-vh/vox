"""Which company a conversation is about.

Rules, strongest first; the best rule's score is the confidence:
  0.95  an outside party writes from a domain on the company's ``email_domains``
  0.90  an outside party's address is a contact e-mail the Register knows
  0.85  an outside party's domain looks like ONE company's name or code
        (inframat.in → Inframat Alloys); the domain is then learned
  0.70  the company's name (or a news alias) is in the subject
  0.65  the company's distinctive first word is in the subject ("Lithina :- documents"),
        when no other company starts with that word
  0.55  the company's name is in the conversation's text
Public mail domains (gmail.com, …) never count as a domain match. A match below
the configured confidence goes to the review queue with the best guess attached.

A name found only in the TEXT is not offered as a guess when the conversation is plainly
about someone else (release 409): the subject writes out a company PRISM does not have
("Funding Proposal | Dexler Energy Private Limited"), or the text names several of
PRISM's companies (a lender's list of cases, a credit-committee agenda). ``hints`` says
which, for the review queue to show.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any

from app.mail.threads import PUBLIC_DOMAINS, Thread

_CORP_RX = re.compile(r"\b(private|pvt|limited|ltd|llp|inc|corp|corporation|company|co|plc|"
                      r"industries|enterprises?|solutions|services|technologies|india)\b\.?", re.I)
_WS_RX = re.compile(r"[^a-z0-9]+")


@dataclass
class Firm:
    id: str
    name: str
    legal_name: str = ""
    aliases: list[str] = field(default_factory=list)
    domains: list[str] = field(default_factory=list)
    contacts: set[str] = field(default_factory=set)   # known e-mail addresses
    watch: bool = True
    code: str = ""                                    # the client master's code


@dataclass
class Match:
    firm: Firm
    confidence: float
    how: str


def _norm(s: str) -> str:
    return _WS_RX.sub(" ", s.lower()).strip()


def _short_names(firm: Firm) -> list[str]:
    """The names worth searching for: the display name, the legal name without the
    corporate tail, every alias — each at least two words or six characters so
    'Land' or 'Sun' does not match every mail."""
    out: list[str] = []
    for raw in (firm.name, _CORP_RX.sub("", firm.legal_name)):
        n = _norm(raw)
        if n and (len(n) >= 6 or len(n.split()) >= 2):
            out.append(n)
    # An alias is the desk's deliberate choice ("BetaP"): trusted from four characters.
    for raw in firm.aliases:
        n = _norm(raw)
        if len(n) >= 4:
            out.append(n)
    return list(dict.fromkeys(out))


def _domain_index(firms: list[Firm]) -> dict[str, Firm]:
    idx: dict[str, Firm] = {}
    for f in firms:
        for d in f.domains:
            d = d.strip().lower()
            if d and d not in PUBLIC_DOMAINS:
                idx.setdefault(d, f)
    return idx


def _contact_index(firms: list[Firm]) -> dict[str, Firm]:
    idx: dict[str, Firm] = {}
    for f in firms:
        for e in f.contacts:
            idx.setdefault(e.lower(), f)
    return idx


# First words too common to stand for one company on their own.
_COMMON_FIRST = set("""green solar power energy energies india indian shree shri sri sree global united
national
new bharat smart super prime royal star sun renewable renewables infra tech techno capital finance tata adani
reliance jindal hindustan asian eastern western northern southern first future blue clean urban rural digital
enviro agro steel steels metal metals auto motors electric electricals systems ventures holdings group the
great golden silver diamond universal international modern standard premier supreme classic sai om maa jai
shiva ganesh lakshmi balaji krishna sunrise vision mega micro unique perfect total power urja hydro
wind""".split())


def _first_words(firms: list[Firm]) -> dict[str, Firm]:
    """Each company's distinctive first word, kept only when no other company starts
    with it (Inframat, Lithina, Sunvik — not Srichakra when two Srichakras exist)."""
    seen: dict[str, list[Firm]] = {}
    for f in firms:
        words = {(_norm(n).split() or [""])[0] for n in (f.name, f.legal_name) if n}
        for w in words:
            if len(w) >= 5 and w not in _COMMON_FIRST and not w.isdigit():
                seen.setdefault(w, [])
                if f not in seen[w]:
                    seen[w].append(f)
    return {w: fs[0] for w, fs in seen.items() if len(fs) == 1}


def _compact(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _domain_lookalike(domain: str, firms: list[Firm]) -> Firm | None:
    """inframat.in → Inframat Alloys; vibrantsolar.in → Ultravibrant Solar. Only when
    exactly one company fits."""
    label = domain.split(".", 1)[0]
    if len(label) < 5 or label in _COMMON_FIRST:
        return None
    hits: list[Firm] = []
    for f in firms:
        names = [_compact(f.name), _compact(_CORP_RX.sub("", f.legal_name)),
                 *(_compact(a) for a in f.aliases)]
        code = _compact(f.code)
        if (label == code or any(n and n.startswith(label) for n in names)
                or (len(label) >= 8 and any(label in n for n in names))):
            hits.append(f)
    return hits[0] if len(hits) == 1 else None


def match_thread(t: Thread, firms: list[Firm], internal_domains: set[str], *,
                 skip_domains: set[str] | None = None) -> Match | None:
    """``skip_domains``: service providers and lenders' platforms whose domain says
    nothing about the customer (never used for a domain look-alike)."""
    if t.is_meeting_notes:
        return match_meeting(t, firms, internal_domains)
    return _match(t, firms, t.outsiders(internal_domains), t.subject, skip_domains=skip_domains or set(),
                  internal_domains=internal_domains)


def meeting_outsiders(t: Thread, internal_domains: set[str]) -> list:
    """A meeting's outside invitees, as Gemini's notes name them (never Google itself)."""
    return [p for p in t.mentioned_parties()
            if p.domain and p.domain not in internal_domains and p.domain != "google.com"]


MEETING_NAMED_MAX = 6      # more companies than this in one meeting's notes is a list, not a discussion


def named_in_meeting(t: Thread, firms: list[Firm]) -> list[tuple[Firm, str]]:
    """PRISM's companies that the notes of a meeting name, each with the name as it was
    found. The WHOLE notes are searched (a company may come up an hour in), by the names
    the client master holds and by a company's own first word ("Inframat") — that one
    only where the notes write it with a capital, as a name."""
    raw = " ".join(m.text for m in t.messages)
    body = f" {_norm(raw)} "
    found: dict[str, tuple[Firm, str]] = {}
    for f in firms:
        n = next((n for n in _short_names(f) if f" {n} " in body), None)
        if n:
            found[f.id] = (f, n)
    for w, f in _first_words(firms).items():
        if f.id not in found and f" {w} " in body and re.search(
                rf"(?<![A-Za-z0-9]){re.escape(w[0].upper())}(?i:{re.escape(w[1:])})(?![A-Za-z0-9])", raw):
            found[f.id] = (f, w)
    return list(found.values())


def match_meeting(t: Thread, firms: list[Firm], internal_domains: set[str]) -> Match | None:
    """Gemini's notes of a meeting: the outside invitees' addresses written in the
    notes, then the company's name in the meeting's TITLE (as strong as a subject),
    then a name in the notes' text (weak: below the filing bar, a guess for the queue)."""
    return _match(t, firms, meeting_outsiders(t, internal_domains), t.meeting_title,
                  internal_domains=internal_domains)


def _match(t: Thread, firms: list[Firm], outsiders: list, subject_text: str, *,
           skip_domains: set[str] | None = None, internal_domains: set[str] | None = None) -> Match | None:
    by_domain = _domain_index(firms)
    by_contact = _contact_index(firms)
    for p in outsiders:
        d = p.domain
        if d in by_domain:
            return Match(by_domain[d], 0.95, f"domain {d}")
        # a sub-domain of a listed one (mail.acmesolar.in)
        for listed, f in by_domain.items():
            if d.endswith("." + listed):
                return Match(f, 0.95, f"domain {d}")
    for p in outsiders:
        if p.email in by_contact:
            return Match(by_contact[p.email], 0.90, f"contact {p.email}")
    for p in outsiders:
        d = p.domain
        if d and d not in PUBLIC_DOMAINS and d not in (skip_domains or set()):
            look = _domain_lookalike(d, firms)
            if look is not None:
                return Match(look, 0.85, f"domain looks like the name: {d}")
    subject = _norm(subject_text)
    body = _norm(t.text(6000))
    best: Match | None = None
    named = {(w, f.id): f for w, f in _first_words(firms).items() if f" {w} " in f" {subject} "}
    if named:
        (w, _), f = next(iter(named.items()))
        # two companies' first words in one subject: a guess for a person, not a filing
        best = Match(f, 0.65 if len({k[1] for k in named}) == 1 else 0.55, f"first word in subject: {w}")
    for f in firms:
        for n in _short_names(f):
            if f" {n} " in f" {subject} ":
                cand = Match(f, 0.70, f"name in subject: {n}")
            elif f" {n} " in f" {body} ":
                cand = Match(f, 0.55, f"name in text: {n}")
            else:
                continue
            if best is None or cand.confidence > best.confidence or (
                    cand.confidence == best.confidence and len(n) > len(best.how)):
                best = cand
    if best is not None and best.how.startswith("name in text"):
        # A name in the text alone is a guess. It is not offered when the conversation is
        # plainly about someone else: the subject writes out a company PRISM does not
        # have, or the text names several of PRISM's companies.
        own = internal_domains or set()
        if any(not _own(n, own) and not _knows(n, firms) for n in written_names(subject_text)):
            return None
        if len(_named_in_text(body, firms)) > 1:
            return None
    return best


# --------------------------------------------------------------------------- #
# A company written out in a subject, and what the text is about
# --------------------------------------------------------------------------- #
# "Dexler Energy Private Limited", "Cathode Power Pvt ltd", "Srichakra Polyplast (India)
# Pvt Limited": capitalised words ending in a corporate tail.
_TAIL = r"(?i:private\s+limited|pvt\.?\s*(?:ltd|limited)\.?|limited|ltd\.?|llp|industries)"
_WORD = r"\(?[A-Z0-9][\w&.'\-]*\)?"
_WRITTEN_RX = re.compile(r"(?<![\w&])((?:" + _WORD + r"\s+){1,6}" + _TAIL + r")(?![\w])")
# Words of the request, not of the name ("Documents Required Cathode Power Pvt Ltd").
_LEAD = set("""re fw fwd documents document docs required requirement requirements request requests proposal
proposals funding loan sanction facility opportunity transaction new urgent case update updates regarding reg
mandate application working capital term sheet kyc query queries pending data information details im ims
in principle for of the and to on from with checklist check list login onboarding docus reminder gentle
evaluation review final draft revised meeting call discussion note notes brief unsecured secured lease
leasing financing finance debt syndication""".split())


def written_names(subject: str) -> list[str]:
    """Companies written out in a subject, in order, without the request's own words."""
    text = re.sub(r"[_|:;,/<>\u2013\u2014]+|\s-\s|\s&\s", " . ", subject or "")
    out: list[str] = []
    for m in _WRITTEN_RX.finditer(text):
        words = m.group(1).split()
        while len(words) > 1 and words[0].strip("().").lower() in _LEAD:
            words.pop(0)
        name = " ".join(words).strip()
        if len(_key(name)) >= 3 and name not in out:
            out.append(name)
    return out


def _key(name: str) -> str:
    """A name without its corporate tail: "dexler energy"."""
    return _norm(_CORP_RX.sub(" ", name))


def _knows(name: str, firms: list[Firm]) -> bool:
    """PRISM has this company — the same name, or one a typing slip away ("KVGGN Synrgy")."""
    k = _compact(_key(name))
    if not k:
        return True
    for f in firms:
        for raw in (f.name, f.legal_name, *f.aliases):
            other = _compact(_key(raw))
            if other and (other == k or (min(len(k), len(other)) >= 6
                                         and difflib.SequenceMatcher(None, k, other).ratio() >= 0.88)):
                return True
    return False


def _own(name: str, internal_domains: set[str]) -> bool:
    """The firm itself ("Evam Finance Private Limited" at evamfinance.com)."""
    k = _compact(_key(name))
    return any(lab and (k.startswith(lab) or lab.startswith(k))
               for lab in (d.split(".", 1)[0].lower() for d in internal_domains))


@dataclass
class Hints:
    named: list[str] = field(default_factory=list)     # written in the subject, not in PRISM
    several: list[str] = field(default_factory=list)   # PRISM companies named in the text, if 2+

    def __bool__(self) -> bool:
        return bool(self.named or self.several)


def _named_in_text(body: str, firms: list[Firm]) -> list[Firm]:
    return [f for f in firms if any(f" {n} " in f" {body} " for n in _short_names(f))]


def hints(t: Thread, firms: list[Firm], internal_domains: set[str]) -> Hints:
    """What the review queue is told about a conversation nothing could place: the company
    its subject writes out that PRISM does not have, and whether it names several."""
    subject = t.meeting_title if t.is_meeting_notes else t.subject
    named = [n for n in written_names(subject) if not _own(n, internal_domains) and not _knows(n, firms)]
    in_text = _named_in_text(_norm(t.text(6000)), firms)
    in_subject = _named_in_text(_norm(subject), firms)
    return Hints(named=named[:3],
                 several=[f.name for f in in_text][:6] if len(in_text) > 1 and not in_subject else [])


def firm_from_row(row: dict[str, Any]) -> Firm | None:
    name = (row.get("display_name") or row.get("legal_name") or "").strip()
    if not name:
        return None
    return Firm(id=str(row["id"]), name=name, legal_name=row.get("legal_name") or "",
                aliases=[str(a) for a in (row.get("news_aliases") or [])],
                domains=[str(d) for d in (row.get("email_domains") or [])],
                watch=row.get("news_watch") is not False, code=str(row.get("code") or ""))
