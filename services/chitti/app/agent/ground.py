"""After the answer is written: is every checkable claim in what the tools returned?

The same idea as the CAM's checks (``cam_whole``), for chat: no model call, plain matching
against the Register's own results. It looks only at claims that can be matched without
judgement, so it seldom cries wolf:

* who holds the ball ("pending with X", "ball with X", "waiting on X") — X must be a
  pending-with value, an owner or a person in the results;
* "N days" — N must be a number the results hold;
* rupee amounts — the amount must be in the results, or a total of one list's amounts
  (all of it, or one product's);
* bold names written as names (every word capitalised) — their words must be in the
  results, the question or the instructions.

Anything unsupported is told to the user under the answer, never silently dropped: the
desk then knows which part to check (CLAUDE.md: no output that looks real but is not).
"""

from __future__ import annotations

import json
import re
from typing import Any

# The phrase in any case; the holder only when written as a name ("waiting on her" is not one).
_BALL = re.compile(r"(?i:pending with|ball(?: is)? with|ball:|waiting on)\s*\*{0,2}"
                   r"([A-Z][\w&'./-]*(?:\s+(?:/|&|and|[A-Z][\w&'./-]*))*)")
_DAYS = re.compile(r"(\d{1,4})\s*(?:days?|din)\b", re.I)
_RUPEES = re.compile(r"₹\s?([\d,]+(?:\.\d+)?)\s*(Cr|crore|lakhs?|L)\b", re.I)
_BOLD = re.compile(r"\*\*([^*\n]{3,80})\*\*")
# Indian grouping too ("₹6,93,150"), read as one number; "Rs.693,307" is a number after a
# dot, while the "5" of "2.5" is not a number of its own.
_NUMBER = re.compile(r"(?<!\w)(?<!\d\.)\d[\d,]*(?:\.\d+)?(?!\w)")
_CONNECTORS = {"of", "and", "&", "the", "for", "pvt", "pvt.", "ltd", "ltd.", "private", "limited", "llp",
               "-", "—"}
# Bold words that open a sentence or label a part, not names.
_COMMON = {"also", "note", "total", "pending", "next", "done", "flags", "lending", "platform", "summary",
           "status", "update", "updates", "today", "yesterday", "none", "yes", "no", "all", "key",
           "important", "overall", "recent", "recently", "waiting", "stuck", "live", "closed", "new", "open"}
_AMOUNT_KEYS = ("amount_cr", "live_amount_cr", "disbursed_amount_cr", "indicative_value_cr")


def _walk(value: Any, key: str = ""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _walk(v, k)
    elif isinstance(value, list):
        for v in value:
            yield from _walk(v, key)
    else:
        yield key, value


def _sums(value: Any, out: set[float]) -> None:
    """Totals the writer may fairly give: a list's amounts, all or per product."""
    if isinstance(value, dict):
        for v in value.values():
            _sums(v, out)
    elif isinstance(value, list):
        rows = [v for v in value if isinstance(v, dict)]
        for key in _AMOUNT_KEYS:
            total = 0.0
            by_kind: dict[str, float] = {}
            for row in rows:
                if isinstance(row.get(key), int | float):
                    total += row[key]
                    kind = str(row.get("kind") or "")
                    by_kind[kind] = by_kind.get(kind, 0.0) + row[key]
            if total:
                out.add(round(total, 2))
                out.update(round(v, 2) for v in by_kind.values())
        for v in value:
            _sums(v, out)


class Evidence:
    def __init__(self, results: list[Any], question: str, instructions: str) -> None:
        self.text = " ".join([json.dumps(results, ensure_ascii=False, default=str), question,
                              instructions]).lower()
        self.numbers: set[float] = set()
        self.holders: set[str] = {"client", "not recorded", "lender"}
        for key, v in _walk(results):
            if isinstance(v, bool):
                continue
            if isinstance(v, int | float):
                self.numbers.add(round(float(v), 2))
            elif isinstance(v, str):
                self.numbers.update(round(float(n.replace(",", "").rstrip(",") or 0), 2)
                                    for n in _NUMBER.findall(v) if n.replace(",", ""))
                if key in ("pending_with", "rm", "analyst", "name", "assigned_to", "owners", "who",
                           "handle", "performed_by", "lender", "lender_name"):
                    self.holders.add(v.strip().lower())
        _sums(results, self.numbers)

    def holder(self, who: str) -> bool:
        """Only values the Register gave for a holder or a person count — not the word
        anywhere in the results ("RM" is a role and a key, never who holds the ball)."""
        w = re.sub(r"\s+(?:and|&|/)$", "", who.strip(" *.,")).lower()
        if not w:
            return True
        return any(re.search(rf"\b{re.escape(h)}\b", w) or re.search(rf"\b{re.escape(w)}\b", h)
                   for h in self.holders if h)

    def number(self, v: float, decimals: int = 2) -> bool:
        """In the results, to the last digit written: 105.5 written as ₹106 Cr and
        4,192.68 as ₹4,192 Cr are rounding, not invention — 169 written as ₹170 is not."""
        if decimals >= 2:
            return any(abs(v - n) <= 0.011 for n in self.numbers)
        slack = 0.1 if decimals == 1 else 1.0
        return any(abs(v - n) < slack for n in self.numbers)


def _is_name(phrase: str) -> bool:
    words = [w for w in re.split(r"\s+", phrase.strip()) if w]
    return bool(words) and all(w.lower() in _CONNECTORS or w[:1].isupper() for w in words) \
        and not any(ch.isdigit() for ch in phrase) and phrase.isascii()


def unsupported(answer: str, results: list[Any], question: str, instructions: str) -> list[str]:
    """Claims in ``answer`` that nothing in ``results`` supports, in the desk's words."""
    ev = Evidence(results, question, instructions)
    flags: list[str] = []

    def flag(text: str) -> None:
        if text not in flags:
            flags.append(text)

    for m in _BALL.finditer(answer):
        if not ev.holder(m.group(1)):
            flag(f"“{m.group(1).strip(' *')}” as who holds the ball")
    for m in _DAYS.finditer(answer):
        if not ev.number(float(m.group(1))):
            flag(f"{m.group(1)} days")
    for m in _RUPEES.finditer(answer):
        raw = m.group(1).replace(",", "")
        v = float(raw)
        unit = m.group(2).lower()
        cr = v / 100 if unit.startswith("l") else v
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        rupees = v * (1e5 if unit.startswith("l") else 1e7)
        written = re.search(rf"(?<![\d.,]){re.escape(raw)}(?![\d,]|\.\d)", ev.text)
        if not (ev.number(cr, 2 if unit.startswith("l") else decimals) or ev.number(v) or written
                or any(abs(rupees - n) <= max(1000.0, rupees * 0.005) for n in ev.numbers)):
            flag(f"₹{m.group(1)} {m.group(2)}")
    for m in _BOLD.finditer(answer):
        phrase = m.group(1).strip(" :")
        if not _is_name(phrase) or phrase.lower() in ev.text or phrase.lower() in _COMMON:
            continue
        words = [w.lower().strip(".,()") for w in phrase.split() if w.lower() not in _CONNECTORS]
        if words and not all(w in ev.text for w in words if len(w) > 2):
            flag(f"“{phrase}”")
    return flags[:6]


def note(flags: list[str]) -> str:
    return ("\n\n_Not found in what PRISM returned for this answer — treat as unverified: "
            + "; ".join(flags) + "._")
