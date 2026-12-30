"""Where a found document goes: its Data Register folder AND its checklist row.

New documents (every reader's door, ``place_fields``): the folder the reader chose from
the name and folders stands; the row within it is chosen the same way; when the name and
folders said nothing, the document's own words decide (``app.docs.content``).

Documents filed before (once, at start-up, ``place_found``): every document a reader
filed — never a person's upload — is placed again by the same rules: onto its row, and,
when it sits in "From email" / "From Drive" because its name said nothing, into a folder
by what it says. Nothing is deleted; only its folder and row change (audited).

What is placed (by name and folders, or by reading it) is ON FILE — "placed by PRISM",
not in review. A file from the team's own Drive folder is on file even when nothing
places it (it lands in "From Drive"); only a found MAIL document nothing places waits
for a person (Kannan / Prateek, Dec 2026).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from app.docs.classify import ROWS, _clean, folder_hints, folders_say, placement, row_for, sure_for
from app.docs.content import place_by_content, text_of
from app.docs.period import COVERAGE_ROWS, period_of
from app.docs.resort import _is_company_folder

log = logging.getLogger("pulse.docs")

# bump when the rows or the rules change enough to place again (391: periods; 416: the new
# folders, and scans read from the Register's OCR of their first page)
PLACE_VERSION = 426
UNSORTED = {None, "", "From email", "From Drive"}


def _hints(meta: dict[str, Any], company: list[str] | None = None) -> list[str]:
    """The folders a document sat in: Drive's (without the root and the company's own
    folder), then its folders inside a zip, then the zip's name."""
    out: list[str] = []
    if meta.get("path") and not meta.get("via"):
        segs = [s for s in str(meta["path"]).split("/") if s.strip()][1:]
        out += [s for s in segs if not _is_company_folder(s, company or [])]
    if meta.get("path_in_zip"):
        out += [s for s in str(meta["path_in_zip"]).split("/")[:-1] if s.strip()]
    if meta.get("from_zip"):
        out = [re.sub(r"\.zip$", "", str(meta["from_zip"]), flags=re.I), *out]
    return out


_NOISE_RX = re.compile(r"\b(copy|final|signed|new|updated?|latest|revised|v\d*|ver(sion)?|draft|scan(ned)?|"
                       r"document|doc|file|img|image|pdf|xlsx?|docx?|page|pages|of|the|and|for|to|"
                       r"fy|ay|q[1-4]|h[12]|jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|june?|july?|"
                       r"aug(ust)?|sept?(ember)?|oct(ober)?|nov(ember)?|dec(ember)?|as ?of|asof)\b")


def name_signature(filename: str) -> str | None:
    """A file name with its dates, numbers and noise taken out ("Stock_AsOf_20251231 (2).xlsx"
    → "stock"): what a person's correction is remembered by. None when nothing is left
    that means anything ("scan_0012.pdf")."""
    stem = _clean(re.sub(r"\.[a-z0-9]{1,6}$", "", filename or "", flags=re.I))
    stem = re.sub(r"[^a-z ]+", " ", stem)
    stem = _NOISE_RX.sub(" ", stem)
    words = [w for w in stem.split() if len(w) > 1]
    sig = " ".join(words)
    return sig if len(sig) >= 3 else None


def period_for(row: str | None, filename: str, hints: list[str], text: str = "") -> dict[str, str] | None:
    """The months a document covers: its name, its folders (innermost first), its words."""
    for src in [filename, *reversed(hints)]:
        p = period_of(src, row=row)
        if p:
            return p
    return period_of(text, row=row) if text else None


async def place_fields(fields: dict[str, Any], content: bytes, filename: str, mime: str,
                       extractor: Any, *, lessons: dict[str, Any] | None = None) -> dict[str, Any]:
    """The ingest fields with ``section`` / ``row`` / ``meta.period`` filled in where
    the rules can. ``lessons``: corrections people made, by name signature — they come
    first."""
    f = dict(fields)
    meta = dict(f.get("meta") or {})
    hints = _hints(meta)
    sec = f.get("section") or None
    text: str | None = None
    lesson = (lessons or {}).get(name_signature(filename) or "")
    if lesson and lesson.get("section"):
        f["section"], f["row"] = lesson["section"], lesson.get("row")
        meta.update({"placed": "lesson", "placed_by": f"what {lesson.get('by') or 'a person'} chose for "
                                                      f"“{lesson.get('example') or filename}”"})
    elif sec:
        # the name and folders placed it: on file, not in review
        if not f.get("row"):
            f["row"] = row_for(sec, filename, hints)
        meta.update({"placed": "name", "placed_by": "its name and folders"})
    else:
        text = text_of(content, filename, mime)
        placed = await place_by_content(extractor, filename, hints, text)
        if placed:
            f["section"], f["row"] = placed["section"], placed["row"]
            meta.update({"placed": "content", "placed_by": placed["how"],
                         **({"what": placed["what"]} if placed.get("what") else {})})
        # Neither its name nor what it says places it. From the team's own Drive folder
        # it is still the team's filing — on file, in "From Drive" (Dec 2026: review only
        # where PRISM is unsure of the COMPANY, never just of the folder). From mail it
        # waits for a person.
    # the team's own folders also say the year ("FY26") and whose paper it is (a person's
    # folder under Promoter KYC): the Register files it in that year's / person's folder
    meta.update({k: v for k, v in folder_hints(hints).items() if not meta.get(k)})
    if f.get("section"):
        row = f.get("row")
        period = period_for(row, filename, hints)
        if period is None and row in COVERAGE_ROWS:
            period = period_for(row, "", [], text if text is not None else text_of(content, filename, mime))
        if period:
            meta["period"] = period
    f["meta"] = meta
    return f


def learn(lessons: dict[str, Any], filename: str, section: str, row: str | None, *, by: str) -> str | None:
    """A person moved a document PRISM placed: the next file with the same kind of name
    goes where they put it. Returns the signature learnt, or None."""
    sig = name_signature(filename)
    from app.docs import folders

    if not sig or (section not in {*ROWS, "corr", "meet"} and not folders.is_folder(section)):
        return None
    old = lessons.get(sig) or {}
    lessons[sig] = {"section": section, "row": row, "by": by, "example": filename[:120],
                    "n": (int(old.get("n") or 0) + 1
                          if old.get("section") == section and old.get("row") == row else 1)}
    if len(lessons) > 2000:                     # keep the most recent
        for k in list(lessons)[: len(lessons) - 2000]:
            lessons.pop(k, None)
    return sig


FoundFn = Callable[[str, str | None], Awaitable[dict[str, Any]]]
ContentFn = Callable[[str, str], Awaitable[bytes]]
HeadFn = Callable[[str, str], Awaitable[dict[str, Any]]]      # (tenant, id) -> {"head", "place"}
MoveFn = Callable[[str, list[dict[str, Any]]], Awaitable[dict[str, Any]]]


async def place_found(tenant: str, found: FoundFn, content: ContentFn, move: MoveFn, extractor: Any,
                      *, memo: dict[str, Any] | None = None, read_limit: int = 600,
                      batch: int = 300, lessons: dict[str, Any] | None = None,
                      head: HeadFn | None = None) -> dict[str, int]:
    """Put what the readers filed before onto its rows, and sort the unsorted by what
    they say. ``memo`` remembers documents already read (by id) so a later run never
    asks the model about them again; ``read_limit`` caps the documents read per run.

    An unsorted file is placed in this order (release 416): its name and folders; what its
    first page IS, by the Register's rules; the model's reading of its words — the
    Register's OCR of the first page when the file itself has no words (a scan, a photo).
    Only a file none of these can place stays in "To be sorted". ``head`` asks the
    Register for the first page."""
    memo = memo if memo is not None else {}
    stats = {"seen": 0, "rows": 0, "sorted": 0, "on_file": 0, "periods": 0, "read": 0, "unread": 0,
             "kept": 0, "errors": 0}
    moves: list[dict[str, Any]] = []

    async def flush() -> None:
        if moves:
            await move(tenant, list(moves))
            moves.clear()

    after: str | None = None
    items: list[dict[str, Any]] = []
    while True:
        page = await found(tenant, after)
        items += [i for i in page.get("items") or [] if i.get("kind")]   # a reader's, not a person's
        after = page.get("next")
        if not after:
            break
    for it in items:
        stats["seen"] += 1
        meta = {"path": it.get("path"), "via": it.get("via")}
        hints = _hints(meta, it.get("company"))
        name = str(it.get("name") or "")
        cur_sec, cur_row = it.get("section"), it.get("row")
        sec, row = placement(name, hints, it.get("company"))
        # what the name says outright moves a file a reader filed elsewhere (release 424) —
        # unless the team's own Drive folder placed it, or a person accepted it where it is
        sure = None if folders_say(hints) else sure_for(name, it.get("company"))
        how, page_how = "name", ""
        lesson = (lessons or {}).get(name_signature(name) or "")
        if lesson and lesson.get("section") and cur_sec in UNSORTED:
            sec, row, how = lesson["section"], lesson.get("row"), "lesson"
        if sec is None and cur_sec in UNSORTED:
            if it["id"] in memo:
                sec, row = memo[it["id"]] or (None, None)
            elif stats["read"] >= read_limit:
                stats["unread"] += 1
                continue
            else:
                try:
                    placed = None
                    first: dict[str, Any] = {}
                    if head is not None:
                        try:
                            first = await head(tenant, it["id"]) or {}
                        except Exception:  # noqa: BLE001 - an older Register: the file's own words only
                            first = {}
                    rule = first.get("place") or {}
                    if rule.get("section"):
                        placed = {"section": rule["section"], "row": rule.get("row"),
                                  "how": f"its first page ({rule.get('kind') or 'what it is'})"}
                    else:
                        words = text_of(await content(tenant, it["id"]), name)
                        placed = await place_by_content(
                            extractor, name, hints, words if words.strip() else str(first.get("head") or ""),
                            company=", ".join(it.get("company") or []))
                except Exception as exc:  # noqa: BLE001 - one document never stops the rest
                    stats["errors"] += 1
                    log.warning("pulse_place_read_failed",
                                extra={"tenant": tenant, "document": it["id"],
                                       "error": f"{type(exc).__name__}: {exc}"[:300]})
                    continue
                stats["read"] += 1
                sec, row = (placed["section"], placed["row"]) if placed else (None, None)
                memo[it["id"]] = [sec, row] if sec else None
                page_how = str(placed.get("how") or "") if placed else ""
                how = "page" if page_how.startswith("its first page") else "content"
        if sec is None:
            sec = cur_sec if cur_sec not in UNSORTED else None
            row = row_for(sec, name, hints) if sec else None
        if sec is None:
            stats["kept"] += 1
            continue
        if sec != cur_sec and cur_sec not in UNSORTED and how == "name":
            if sure and sure[0] == sec and it.get("status") != "Verified":
                how = "sure"
            else:
                # the folder is the re-sort's business (and a person may have moved it):
                # only the row is added here
                sec, row = cur_sec, row_for(cur_sec, name, hints)
        placed_by = {"name": "its name and folders", "sure": "what its name says it is",
                     "lesson": "a person's earlier choice",
                     "page": page_how}.get(how, "read the document")
        # the name's own dates come first: a period read off the page before may be the day
        # the paper was filed or printed (a March GSTR-3B is filed in April)
        period = period_of(name, row=row) or it.get("period") or period_for(row, name, hints)
        if period is None and row in COVERAGE_ROWS:
            key = f"p:{it['id']}"
            if key in memo:
                period = memo[key]
            elif stats["read"] < read_limit:
                try:
                    period = period_for(row, "", [], text_of(await content(tenant, it["id"]), name))
                    stats["read"] += 1
                except Exception:  # noqa: BLE001 - no period is fine; the rest carries on
                    stats["errors"] += 1
                    period = None
                memo[key] = period
        new_period = period if period and period != it.get("period") else None
        if sec == cur_sec and (row or None) == (cur_row or None) and it.get("review") and not new_period:
            stats["kept"] += 1
            continue
        moves.append({"id": it["id"], "section": sec, "row": row, "placed": placed_by,
                      **({"period": new_period} if new_period else {})})
        stats["periods"] += int(bool(new_period))
        stats["sorted" if sec != cur_sec
              else "rows" if (row or None) != (cur_row or None) else "on_file"] += 1
        if len(moves) >= batch:
            await flush()
    await flush()
    log.info("pulse_documents_placed", extra={"tenant": tenant, **stats})
    return stats
