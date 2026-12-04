"""Sort again, once, every document the readers filed — when the folders change.

The Data Register's folders changed (Dec 2026: the nine folders, then Kannan's thirteen),
and the reader learnt more folder names. Documents filed before were sorted
by the rules of their day, and many sit in "From email" / "From Drive". This goes over
every document a READER filed (its own ``x_…`` slot — never a file a person put on a
checklist row), works out its folder by today's rules from its file name and the Drive
folders it came from (leaving out the folder named after the company, so "Aapaavani
Environmental" does not read as an environmental clearance), and moves the ones whose
folder changes. A document whose name and folders say nothing stays where it is.
Nothing is deleted; the file, its status and its history are unchanged.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from app.docs.classify import section_for

log = logging.getLogger("pulse.docs")

RESORT_VERSION = 385      # bump when the folders or the rules change enough to sort again (385: Kannan's 13)

FoundFn = Callable[[str, str | None], Awaitable[dict[str, Any]]]     # (tenant, after) -> page
MoveFn = Callable[[str, list[dict[str, str]]], Awaitable[dict[str, Any]]]


def _compact(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _is_company_folder(seg: str, names: list[str]) -> bool:
    c = _compact(seg)
    if len(c) < 4:
        return False
    for n in names:
        nc = _compact(re.sub(r"\b(private|pvt|limited|ltd|llp|india)\b\.?", "", n, flags=re.I))
        first = _compact((n.split() or [""])[0])
        if nc and (nc in c or c in nc or (len(first) >= 5 and first in c)):
            return True
    return False


def target_section(item: dict[str, Any]) -> str | None:
    """Today's folder for one found document, or None when nothing says."""
    folders: list[str] = []
    if item.get("path") and not item.get("via"):
        segs = [s for s in str(item["path"]).split("/") if s.strip()]
        names = [n for n in item.get("company") or [] if n]
        folders = [s for s in segs[1:] if not _is_company_folder(s, names)]   # [0] is the root chosen
    return section_for(str(item.get("name") or ""), folders)


async def resort(tenant: str, found: FoundFn, move: MoveFn, *, batch: int = 500) -> dict[str, int]:
    stats = {"seen": 0, "moved": 0, "kept": 0}
    after: str | None = None
    moves: list[dict[str, str]] = []

    async def flush() -> None:
        if moves:
            ans = await move(tenant, list(moves))
            stats["moved"] += int(ans.get("moved") or 0)
            moves.clear()

    while True:
        page = await found(tenant, after)
        for it in page.get("items") or []:
            stats["seen"] += 1
            to = target_section(it)
            if to and to != it.get("section"):
                moves.append({"id": it["id"], "section": to})
            else:
                stats["kept"] += 1
            if len(moves) >= batch:
                await flush()
        after = page.get("next")
        if not after:
            break
    await flush()
    log.info("pulse_documents_resorted", extra={"tenant": tenant, **stats})
    return stats
