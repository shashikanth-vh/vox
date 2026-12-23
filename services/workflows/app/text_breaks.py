"""Text as it reads, whatever broke it: lines, pages, columns, cells.

WHY. A document's layout cuts its words and figures where the paper ended, not where the
meaning did: "2,73,\\n60,000" is one amount, "hypothe-\\ncation" one word, a sentence starts on
page 4 and ends on page 5 under a running header, a table goes on overleaf without its column
names. Read literally, a figure is halved or a proof that is there is not found. Everything
that searches or compares document text goes through here, so a break is handled once.

Nothing here changes the text a document is stored or quoted with.
"""

from __future__ import annotations

import re
from collections import Counter

# Every character that ends a line, a column or a page; a spreadsheet's or HTML's line in a cell.
_LINE = re.compile(r"\r\n|[\r\v\f\x1c-\x1e\x85\u2028\u2029]|<br\s*/?>|_x000[dD]_", re.I)
_SPACE = re.compile(r"[\t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]")
_UNSEEN = re.compile(r"[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_LIGATURE = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
             "\ufb05": "st", "\ufb06": "st"}
_DASH = re.compile(r"[\u2010-\u2015\u2212]")
# A figure broken after a comma or its decimal point, and only where the whole is a figure as
# written in India or abroad. Never joined: a figure glued to letters ("FY25,\n100 units"), one
# that follows another in a list ("120, 135,\n150"), and a sentence's last amount before a
# line that opens with a number ("Rs. 1,25,000.\n3. Security", "2,50,00,000.\n12 monthly"):
# each would make one figure that is in no document. "Rs"/"INR" may touch the figure.
_OPEN = r"(?<![\d.,_])(?:(?<=Rs)|(?<=INR)|(?<![^\W\d_]))(?<!\d, )"
_SPLIT_FIGURE = re.compile(
    _OPEN + r"(\d{1,3}(?:,\d{2,3})*,)[ ]*\n[ ]*((?:\d{2,3},)*\d{3}(?:\.\d+)?)(?![\d,])")
_SPLIT_BEFORE = re.compile(_OPEN + r"(\d{1,3}(?:,\d{2,3})*)[ ]*\n[ ]*(,(?:\d{2,3},)*\d{3}"
                           r"(?:\.\d+)?)(?![\d,])")
# The paise of a split decimal end their line or cell (a balance may add Dr/Cr): "1,25,000.\n50".
_SPLIT_DECIMAL = re.compile(_OPEN + r"(\d{1,3}(?:,\d{2,3})+\.)[ ]*\n[ ]*(\d{1,2})"
                            r"(?=[ ]*(?:(?:Dr|Cr)\b\.?)?[ ]*(?:\n|\||<br|$))")
_SPLIT_WORD = re.compile(r"(?<=[A-Za-z])-[ ]*\n[ ]*(?=[a-z])")


def plain(text: str) -> str:
    """One kind of line end, space and dash; unseen characters and ligatures undone."""
    text = _UNSEEN.sub("", _SPACE.sub(" ", _LINE.sub("\n", text or "")))
    for mark, letters in _LIGATURE.items():
        text = text.replace(mark, letters)
    return _DASH.sub("-", text)


_CELL_BREAK = r"[ ]*(?:\n|<br\s*/?>)[ ]*"
_IN_PLACE = [(re.compile(rx.pattern.replace(r"[ ]*\n[ ]*", _CELL_BREAK), re.I), by) for rx, by in (
    (_SPLIT_FIGURE, r"\1\2"), (_SPLIT_BEFORE, r"\1\2"), (_SPLIT_DECIMAL, r"\1\2"))]
_ODD_BREAK = re.compile(r"[\v\f\x1c-\x1e\x85\u2028\u2029]")


def rejoin(text: str) -> str:
    """A document as it enters the CAM: its broken figures whole and its lines ended one way,
    everything else as read. A break inside a table's cell stays inside the cell: turned into
    a new line it would split the row."""
    return rejoined(text)[0]


def rejoined(text: str) -> tuple[str, int]:
    """``rejoin`` and how many figures it made whole, so that a join is said on the document's
    row and never made in silence."""
    text = re.sub(r"_x000D_", "", (text or ""), flags=re.I).replace("\r\n", "\n").replace("\r", "\n")
    if _ODD_BREAK.search(text):
        text = "\n".join(_ODD_BREAK.sub(" " if ln.lstrip().startswith("|") else "\n", ln)
                         for ln in text.split("\n"))
    joins = 0
    for rx, by in _IN_PLACE:
        text, n = rx.subn(by, text)
        joins += n
    return text, joins


def mend(text: str) -> str:
    """``plain`` with the figures and words a line break cut put back together."""
    text = _SPLIT_FIGURE.sub(r"\1\2", plain(text))
    text = _SPLIT_DECIMAL.sub(r"\1\2", _SPLIT_BEFORE.sub(r"\1\2", text))
    return _SPLIT_WORD.sub("", text)


def flat(text: str) -> str:
    """For comparing words with a page: case, markup, table bars and every break set aside.
    Hyphens between letters go too, since a break leaves no telling whether one was the
    word's own ("pari-\\npassu"). Figures are never joined: "12 50" is not "1250"."""
    text = re.sub(r"[*`|]+|(?<!\w)_+|_+(?!\w)", " ", mend(text))
    text = re.sub(r"(?<=[A-Za-z])-(?=[A-Za-z])", "", text).replace("\u2019", "'").replace("\u2018", "'")
    return re.sub(r"\s+", " ", text.replace("\u201c", '"').replace("\u201d", '"')).strip().casefold()


_FOOT = re.compile(r"^\W*(?:page\s*)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?\W*$|^\W*page\s+\d+\b.{0,20}$", re.I)


def running_lines(pages: list[str]) -> set[str]:
    """The lines a document prints at the top or foot of its pages: the same words on three
    pages or more, figures aside ("Statement of account ... Page 3 of 12")."""
    seen: Counter[str] = Counter()
    for page in pages:
        lines = [ln.strip() for ln in plain(page).splitlines() if ln.strip()]
        seen.update({re.sub(r"\d+", "#", ln) for ln in [*lines[:4], *lines[-4:]]
                     if not ln.startswith("|")})
    return {ln for ln, n in seen.items() if n >= 3}


def body(page: str, running: set[str]) -> str:
    """A page without its running header, footer and page number."""
    lines = plain(page).splitlines()
    ends = [i for i, ln in enumerate(lines) if ln.strip()]
    edge = {*ends[:4], *ends[-4:]}
    return "\n".join(ln for i, ln in enumerate(lines) if i not in edge or not (
        _FOOT.match(ln.strip()) or re.sub(r"\d+", "#", ln.strip()) in running))


def _is_rule(line: str) -> bool:
    return bool(re.fullmatch(r"\s*\|[\s|:\-]+\|?\s*", line)) and "-" in line


def last_header(page: str) -> str:
    """The column names of the table a page ends in, "" when it does not end in one."""
    lines = [ln for ln in page.splitlines() if ln.strip()]
    if not lines or not lines[-1].lstrip().startswith("|"):
        return ""
    start = len(lines)
    while start and lines[start - 1].lstrip().startswith("|"):
        start -= 1
    table = lines[start:]
    return table[0] if len(table) > 1 and _is_rule(table[1]) else ""


def carries_on(page: str, header: str) -> bool:
    """The page opens with rows of as many columns as ``header`` and no names of its own."""
    lines = [ln for ln in page.splitlines() if ln.strip()]
    return bool(header and lines and lines[0].lstrip().startswith("|")
                and lines[0].count("|") == header.count("|")
                and not (len(lines) > 1 and _is_rule(lines[1]) and lines[0].strip() != header.strip()
                         and not re.search(r"\d", lines[0])))


def cut(text: str, size: int) -> int:
    """Where to cut ``text`` so that at most ``size`` characters come first and no line, or
    failing that no word or figure, is split."""
    if len(text) <= size:
        return len(text)
    for mark in ("\n", " "):
        at = text.rfind(mark, size // 2, size)
        if at > 0:
            return at + 1
    return size
