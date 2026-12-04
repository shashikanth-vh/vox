"""Open, once, the zips the readers filed before zips were opened.

Since release 380 a zip found in mail or Drive is opened and each document inside filed
on its own. Zips filed BEFORE that sit in the Data Register as one file ("Stock
Statements.zip", needing review). This goes over every document a reader filed (its own
``x_…`` slot — never a file a person put on a checklist row) whose name ends in .zip,
and files what is inside exactly as a new zip would be filed:

- each document goes to the folder its name, its folders inside the zip, the Drive
  folders it came from, or else the zip's own name point to;
- what the company already holds (same bytes) is linked, not copied;
- a document whose folder cannot be told waits for review ("From email" / "From Drive"),
  even when it came from the team's Drive;
- the zip itself is then marked *Superseded* by its contents — kept with its history,
  never deleted — so it leaves the folder and the review list.

A zip that cannot be opened (password, damaged, too big) stays as it is, waiting for
review, with the reason noted. Safe to repeat: every document inside has its own
identity (``unzip:<zip id>#<path>``), so a second run finds them as *seen*.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from app.docs.archive import ArchiveError, IngestFn, ingest_file, is_zip, unpack
from app.docs.resort import _is_company_folder

log = logging.getLogger("pulse.docs")

UNZIP_VERSION = 389      # bump to look for unopened zips again

FoundFn = Callable[[str, str | None], Awaitable[dict[str, Any]]]
ContentFn = Callable[[str, str], Awaitable[bytes]]
MarkFn = Callable[[str, list[dict[str, Any]]], Awaitable[dict[str, Any]]]


def _hints(item: dict[str, Any]) -> list[str]:
    """The Drive folders the zip came from, leaving out the root and the company's own."""
    if not item.get("path") or item.get("via"):
        return []
    segs = [s for s in str(item["path"]).split("/") if s.strip()]
    names = [n for n in item.get("company") or [] if n]
    return [s for s in segs[1:] if not _is_company_folder(s, names)]


async def unzip_found(tenant: str, found: FoundFn, content: ContentFn, ingest: IngestFn,
                      mark: MarkFn, *, batch: int = 50) -> dict[str, int]:
    stats = {"zips": 0, "opened": 0, "kept": 0, "documents": 0, "duplicates": 0,
             "left_out": 0, "errors": 0}
    marks: list[dict[str, Any]] = []

    async def flush() -> None:
        if marks:
            await mark(tenant, list(marks))
            marks.clear()

    zips: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        page = await found(tenant, after)
        zips += [it for it in page.get("items") or []
                 if str(it.get("name") or "").lower().endswith(".zip") and it.get("entity_id")
                 and it.get("kind")                  # found by a reader, not a person's upload
                 and it.get("status") != "Superseded"]
        after = page.get("next")
        if not after:
            break
    for it in zips:
        stats["zips"] += 1
        name = str(it["name"])
        try:
            data = await content(tenant, it["id"])
            if not is_zip(name, data):
                marks.append({"id": it["id"], "kept": "not a readable zip file"})
                stats["kept"] += 1
                continue
            try:
                unpack(data)
            except ArchiveError as exc:
                marks.append({"id": it["id"], "kept": str(exc)[:200]})
                stats["kept"] += 1
                continue
            kind = str(it.get("kind") or "email")
            team = kind == "drive" and bool(it.get("path")) and not it.get("via")
            answers, left = await ingest_file(ingest, tenant, it["entity_id"], data, name,
                                              "application/zip", {
                "kind": kind, "source_ref": f"unzip:{it['id']}",
                "item_key": None, "section": None,
                "meta": {"path": it.get("path"), "team_folder": team, "unzipped_from": it["id"],
                         **({"via": it["via"]} if it.get("via") else {})}}, folders=_hints(it))
            docs = [str((a.get("document") or {}).get("id")) for a in answers
                    if (a.get("document") or {}).get("id")]
            stats["documents"] += len(docs)
            stats["duplicates"] += sum(1 for a in answers if a.get("outcome") == "duplicate")
            stats["left_out"] += left
            if docs:
                marks.append({"id": it["id"], "documents": list(dict.fromkeys(docs)), "left_out": left})
                stats["opened"] += 1
            else:
                marks.append({"id": it["id"], "kept": "nothing inside is a document to file"})
                stats["kept"] += 1
        except Exception as exc:  # noqa: BLE001 - one zip never stops the rest; tried again next start
            stats["errors"] += 1
            log.warning("pulse_unzip_old_failed", extra={"tenant": tenant, "document": it.get("id"),
                                                          "error": f"{type(exc).__name__}: {exc}"[:300]})
        if len(marks) >= batch:
            await flush()
    await flush()
    log.info("pulse_old_zips_opened", extra={"tenant": tenant, **stats})
    return stats
