"""The password a mail gives for the file it carries (release 440).

"Password for the statement is Hdfc@4521", "PWD: 12041986", "Passcode - ABCDE1234F".
The reader hands what it finds to the Register together with the file; the Register
tries each on a locked file, keeps the unlocked copy, and keeps the password nowhere.
Here too: the candidates live for one filing and are never stored, logged or put in a
note (the timeline's own masking already removes passwords from what the model writes).

Only a password the mail WRITES is found. One it describes ("your PAN in capitals and
your date of birth") is not worked out: a person types that one on the file.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

MAX_CANDIDATES = 8
_KEY_RX = re.compile(r"(?i)\b(?:pass[\s-]?word|pass[\s-]?code|pwd|pswd)\b"
                     r"([^\n]{0,90})(?:\n\s*([^\n]{0,60}))?")
# "… for the attached file is", ":", "-", "=" — what stands between the word and the password
_LEAD_RX = re.compile(r"(?i)^\s*(?:(?:for|to|of)\b[^:=\u2013\u2014-]{0,60}?)?\s*"
                      r"(?:\bis\b|\bare\b|\bwill be\b|\bwould be\b|[:=\u2013\u2014>-])"
                      r"(?:\s*(?:\bis\b|[:=\u2013\u2014>-]))*\s*")
_QUOTED_RX = re.compile(r"^[\"'\u201c\u2018`]([^\"'\u201d\u2019`\n]{3,40})[\"'\u201d\u2019`]")
_TOKEN_RX = re.compile(r"^(\S{3,40})")
# words that follow "password is" when the mail DESCRIBES the password instead of giving it
_NOT = set("""your the a an is as same first last pan dob date mentioned given shared sent below above
attached protected required not will to of for in and combination customer account mobile registered
name being separately follows under with that this which what case sensitive available provided
enclosed needed kindly please there their our his her its""".split())


def _one(tail: str) -> list[str]:
    lead = _LEAD_RX.match(tail)
    if lead is None:
        return []
    rest = tail[lead.end():]
    quoted = _QUOTED_RX.match(rest)
    if quoted:
        return [quoted.group(1).strip()]
    m = _TOKEN_RX.match(rest)
    if m is None:
        return []
    raw = m.group(1).strip("\"'\u201c\u201d\u2018\u2019`")
    cut = raw.rstrip(".,;:)>]")
    if not cut or cut.lower() in _NOT:
        return []
    # "Abc@123." at a sentence's end: without the full stop first, then as written
    return [cut] if cut == raw else [cut, raw]


def passwords_in(texts: Iterable[str]) -> list[str]:
    """The passwords a conversation's mails write out, most recent mail's first."""
    found: list[str] = []
    for text in reversed([t for t in texts if t]):
        for m in _KEY_RX.finditer(text):
            same_line, next_line = m.group(1) or "", m.group(2) or ""
            got = _one(same_line)
            if not got and not same_line.strip(" :=-\u2013\u2014") and next_line:
                got = _one(": " + next_line)          # the password on the line below
            for p in got:
                if 3 <= len(p) <= 64 and p not in found:
                    found.append(p)
    return found[:MAX_CANDIDATES]
