"""Where a found document goes: its Data Register folder AND its checklist row.

New documents (every reader's door, ``place_fields``): the folder the reader chose from
the name and folders stands; the row within it is chosen the same way; when the name and
folders said nothing, the document's own words decide (``app.docs.content``).

Documents filed before (once, at start-up, ``place_found``): every document a reader
filed — never a person's upload — is placed again by the same rules: onto its row, and,
when it sits in "From email" / "From Drive" because its name said nothing, into a folder
by what it says. Nothing is deleted; only its folder and row change (audited).

What is placed (by name and folders, or by reading it) is ON FILE — "placed by PRISM",
not in review; only what neither places waits for a person (Kannan / Prateek, Dec 2026).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from app.docs.classify import placement, row_for
from app.docs.content import place_by_content, text_of
from app.docs.resort import _is_company_folder

log = logging.getLogger("pulse.docs")

PLACE_VERSION = 390        # bump when the rows or the rules change enough to place again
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


async def place_fields(fields: dict[str, Any], content: bytes, filename: str, mime: str,
                       extractor: Any) -> dict[str, Any]:
    """The ingest fields with ``section`` / ``row`` filled in where the rules can."""
    f = dict(fields)
    meta = dict(f.get("meta") or {})
    hints = _hints(meta)
    sec = f.get("section") or None
    if sec:
        # the name and folders placed it: on file, not in review
        if not f.get("row"):
            f["row"] = row_for(sec, filename, hints)
        meta.update({"placed": "name", "placed_by": "its name and folders"})
        f["meta"] = meta
        return f
    placed = await place_by_content(extractor, filename, hints, text_of(content, filename, mime))
    if placed:
        f["section"], f["row"] = placed["section"], placed["row"]
        meta.update({"placed": "content", "placed_by": placed["how"],
                     **({"what": placed["what"]} if placed.get("what") else {})})
    else:
        # neither its name nor what it says places it: a person decides — even from the
        # team's own Drive
        meta["team_folder"] = False
    f["meta"] = meta
    return f


FoundFn = Callable[[str, str | None], Awaitable[dict[str, Any]]]
ContentFn = Callable[[str, str], Awaitable[bytes]]
MoveFn = Callable[[str, list[dict[str, Any]]], Awaitable[dict[str, Any]]]


async def place_found(tenant: str, found: FoundFn, content: ContentFn, move: MoveFn, extractor: Any,
                      *, memo: dict[str, Any] | None = None, read_limit: int = 600,
                      batch: int = 300) -> dict[str, int]:
    """Put what the readers filed before onto its rows, and sort the unsorted by what
    they say. ``memo`` remembers documents already read (by id) so a later run never
    asks the model about them again; ``read_limit`` caps the documents read per run."""
    memo = memo if memo is not None else {}
    stats = {"seen": 0, "rows": 0, "sorted": 0, "on_file": 0, "read": 0, "unread": 0, "kept": 0, "errors": 0}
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
        sec, row = placement(name, hints)
        how = "name"
        if sec is None and cur_sec in UNSORTED:
            if it["id"] in memo:
                sec, row = memo[it["id"]] or (None, None)
            elif stats["read"] >= read_limit:
                stats["unread"] += 1
                continue
            else:
                try:
                    data = await content(tenant, it["id"])
                    placed = await place_by_content(extractor, name, hints, text_of(data, name),
                                                    company=", ".join(it.get("company") or []))
                except Exception as exc:  # noqa: BLE001 - one document never stops the rest
                    stats["errors"] += 1
                    log.warning("pulse_place_read_failed", extra={"tenant": tenant, "document": it["id"],
                                                                   "error": f"{type(exc).__name__}: {exc}"[:300]})
                    continue
                stats["read"] += 1
                sec, row = (placed["section"], placed["row"]) if placed else (None, None)
                memo[it["id"]] = [sec, row] if sec else None
                how = "content"
        if sec is None:
            sec = cur_sec if cur_sec not in UNSORTED else None
            row = row_for(sec, name, hints) if sec else None
        if sec is None:
            stats["kept"] += 1
            continue
        if sec != cur_sec and cur_sec not in UNSORTED and how == "name":
            # the folder is the re-sort's business (and a person may have moved it):
            # only the row is added here
            sec, row = cur_sec, row_for(cur_sec, name, hints)
        placed = "its name and folders" if how == "name" else "read the document"
        if sec == cur_sec and (row or None) == (cur_row or None) and it.get("review"):
            stats["kept"] += 1
            continue
        moves.append({"id": it["id"], "section": sec, "row": row, "placed": placed})
        stats["sorted" if sec != cur_sec else "rows" if (row or None) != (cur_row or None) else "on_file"] += 1
        if len(moves) >= batch:
            await flush()
    await flush()
    log.info("pulse_documents_placed", extra={"tenant": tenant, **stats})
    return stats
