"""Whose paper it is, from the file's own name (release 426).

A promoter's papers are filed under that person in Promoter KYC. Until now the person was
only the name READ off the page — so "AJAY_KUMAR_TALWAR_PAN_CARD_new.pdf", whose scan reads
badly, sat loose beside the folder "Ajay Kumar Talwar", and "GCSR ITR Computation" sat with
the company's financial statements. A review of two companies on staging (Dec 2026) found
about fifty such files. People name their files after the person; this reads that name.

Three things, none of which stores anything — the folder is worked out when it is shown:

* :func:`same` — two spellings of one person ("Ajay K Talwar", "Ajay Kumar Talwar";
  "Gadi Chandra Sekhar Reddy", "Chandra Sekhar Reddy Gadi"), so one person has one folder;
* :func:`match` — the one KNOWN person a file's name means: the name spelt out, misspelt
  ("CHHARBA"), run together ("Chandrasekhar"), one name with initials ("M Srinivas",
  "PV Ravindra"), or initials alone ("GCSR", "MSC", "PVR");
* :func:`from_name` — a person's name spelt out in a file's name when nobody is known yet.

A name that could mean two people means nobody: the file stays where it is.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from difflib import SequenceMatcher

# Words of a file's name that are not a person's name.
NOISE = frozenset("""
pan card cards pancard aadhaar aadhar adhaar adhar aadharcard uid itr itrs it ack acknowledgement
acknowledgment return returns computation computations income tax net worth networth nw certificate
cert statement statements kyc cibil bureau report passport voter id dl driving licence license
photo photos profile resume cv din new old copy final signed sign scan scanned updated revised
latest dt dated date as on of the and for with from to by in at mr mrs ms miss shri smt sri dr
madam sir mam fy ay year assessment financial data details detail sheet format formats document
documents docs doc proof proofs self attested front back page pdf jpg jpeg png docx xlsx xls
director directors promoter promoters guarantor guarantors family tree personal individual
required requirement company firm ltd limited pvt private llp india list form forms letter
jan feb mar apr may jun jul aug sep sept oct nov dec january february march april june july august
september october november december
microsoft excel worksheet workbook spreadsheet word office powerpoint presentation untitled adobe
acrobat camscanner scanner whatsapp whats app image img screenshot screen shot google sheets slides
notepad text book
""".split())
_INITIALS = re.compile(r"[a-z]{1,5}")


def tokens(name: str | None) -> list[str]:
    """The words of a file's name, lower case: split at anything that is not a letter and
    where a small letter meets a capital ("NamrataTalwar")."""
    stem = re.sub(r"\.[A-Za-z0-9]{1,6}$", "", name or "")
    stem = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", stem)
    stem = re.sub(r"'s\b", " ", stem)
    return [w.lower() for w in re.findall(r"[A-Za-z]+", stem)]


def _alike(a: str, b: str) -> bool:
    if a == b:
        return True
    if min(len(a), len(b)) < 5:
        return False
    return SequenceMatcher(None, a, b).ratio() >= 0.84


def _person_tokens(person: str) -> list[str]:
    return [w.lower() for w in re.findall(r"[A-Za-z]+", person or "")]


def same(a: str, b: str) -> bool:
    """Are ``a`` and ``b`` one person written two ways? Every word of one is a word of the
    other — the same, nearly the same, or its initial — and they share a real name."""
    ta, tb = _person_tokens(a), _person_tokens(b)
    if not ta or not tb:
        return False
    if len(ta) == len(tb):
        return _within(ta, tb) or _within(tb, ta)
    return _within(ta, tb) if len(ta) < len(tb) else _within(tb, ta)


def _within(short: list[str], long_: list[str]) -> bool:
    left = list(long_)
    shared = 0
    for w in short:
        hit = next((x for x in left if _alike(w, x)), None)
        if hit is not None and len(w) >= 3:
            shared += 1
        if hit is None and len(w) == 1:
            hit = next((x for x in left if x.startswith(w)), None)
        if hit is None:
            # "chandrasekhar" for "chandra sekhar"
            joined = next((x + y for x, y in zip(left, left[1:], strict=False) if _alike(w, x + y)), None)
            if joined is None:
                return False
            shared += 1
            continue
        left.remove(hit)
    return shared >= 1 and (shared >= 2 or len(short) == 1 or len(left) <= 2) and len(left) <= 2


def canonical(names: Iterable[str]) -> dict[str, str]:
    """``{name as written: the one name its person goes by}`` — the fullest spelling, and of
    equally full ones the commonest."""
    seen: dict[str, int] = {}
    for n in names:
        n = " ".join((n or "").split())
        if n:
            seen[n] = seen.get(n, 0) + 1
    groups: list[list[str]] = []
    for n in sorted(seen, key=lambda x: (-len(_person_tokens(x)), -len(x))):
        for g in groups:
            if same(g[0], n):
                g.append(n)
                break
        else:
            groups.append([n])
    out: dict[str, str] = {}
    for g in groups:
        best = max(g, key=lambda x: (sum(len(t) > 1 for t in _person_tokens(x)), seen[x], len(x)))
        for n in g:
            out[n] = best
    return out


def _company_words(company: Iterable[str]) -> set[str]:
    words: set[str] = set()
    for c in company or ():
        words |= {w for w in _person_tokens(c) if len(w) >= 3}
    return words


def match(name: str | None, known: Iterable[str], company: Iterable[str] = ()) -> str | None:
    """The one known person the file's name means, or None (nobody, or more than one)."""
    co = _company_words(company)
    words = [w for w in tokens(name) if w not in NOISE and w not in co]
    if not words:
        return None
    scores: dict[str, int] = {}
    for person in known:
        full = [w for w in _person_tokens(person) if len(w) >= 3]
        every = _person_tokens(person)
        if not full:
            continue
        initials = sorted(w[0] for w in every)
        hits = 0
        longest = 0
        for w in full:
            if any(_alike(w, t) for t in words):
                hits += 1
                longest = max(longest, len(w))
        for x, y in zip(every, every[1:], strict=False):
            if any(_alike(x + y, t) for t in words) and not any(_alike(x, t) or _alike(y, t) for t in words):
                hits += 2
                longest = max(longest, len(x + y))
        short = [t for t in words if len(t) <= 5 and not any(_alike(t, w) for w in full)]
        acronym = any(len(t) >= 3 and len(every) >= 3 and sorted(t) == initials for t in short)
        beside = any(len(t) <= 2 and all(c in initials for c in t) for t in short)
        score = 3 if (acronym or hits >= 2) else 2 if (hits == 1 and beside) else 1 if (
            hits == 1 and longest >= 6) else 0
        if score:
            scores[person] = score
    if not scores:
        return None
    best = max(scores.values())
    top = [p for p, s in scores.items() if s == best]
    return top[0] if len(top) == 1 else None


def from_name(name: str | None, company: Iterable[str] = ()) -> str | None:
    """A person's name spelt out in a file's name ("AJAY_KUMAR_TALWAR_PAN_CARD_new.pdf" →
    "Ajay Kumar Talwar"), or None: two or three real names, perhaps with an initial between
    them. Initials alone ("MSC PAN") and a single name ("Aadhaar - Ravindra") name nobody."""
    co = _company_words(company)
    words = [w for w in tokens(name) if w not in NOISE and w not in co]
    real = [w for w in words if len(w) >= 3]
    if not (2 <= len(real) <= 3) or len(words) - len(real) > 1 or len(words) > 4:
        return None
    if max(len(w) for w in real) < 5:           # "Yrs Raj": initials and scraps, not a name
        return None
    if any(len(w) == 2 for w in words):
        return None
    return " ".join(w.upper() if len(w) == 1 else w.capitalize() for w in words)
