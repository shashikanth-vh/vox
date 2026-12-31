"""Zip files are opened and each document inside is filed on its own.

A zip sent by a customer ("KYC documents.zip", "FY25 financials.zip") is a parcel,
not a document: the Data Register files what is inside, each in its own folder and
each checked for duplicates against what is already on file. The zip's own name and
its inner folders count as folder hints: the inner folders and the file's own name
first, the zip's name when they say nothing ("KYC set.zip / scan_0012.pdf" → KYC).

A zip is kept AS ONE file when it cannot be opened safely: password-protected,
damaged, too many entries, or bigger unpacked than the limits below (a zip bomb).
A zip inside a zip is opened once more; deeper ones are kept as files. RAR and 7z
are kept as one file (no reader for them on the server).
"""

from __future__ import annotations

import hashlib
import io
import mimetypes
import posixpath
import re
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.docs.classify import MAX_BYTES, ext_of, keep_reason, section_for

MAX_ENTRIES = 300                       # files in one zip
MAX_TOTAL_BYTES = 300 * 1024 * 1024     # unpacked, all files together
MAX_DEPTH = 2                           # a zip, and a zip inside it
_JUNK_RX = re.compile(r"(^|/)(__MACOSX|\.DS_Store|Thumbs\.db|desktop\.ini)(/|$)|(^|/)(\.|~\$)[^/]*$", re.I)

IngestFn = Callable[[str, str, bytes, str, str, dict[str, Any]], Awaitable[dict[str, Any]]]


class ArchiveError(ValueError):
    """The zip cannot be opened safely: keep it as one file."""


@dataclass
class Inner:
    path: str            # inside the zip, outermost first ("KYC/PAN.pdf", "a.zip/b.pdf")
    name: str            # the file name alone
    dirs: list[str]      # its folders inside the zip (and an inner zip's stem)
    data: bytes
    mime: str


def is_zip(filename: str, content: bytes) -> bool:
    return ext_of(filename) == "zip" and content[:4] in (b"PK\x03\x04", b"PK\x05\x06")


def _mime(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _zip_password(zf: zipfile.ZipFile, infos: list[zipfile.ZipInfo], passwords: list[str]) -> bytes | None:
    """Which of the mail's passwords opens this zip: the smallest locked file inside is
    read whole (its checksum proves the password; the lock's own one-byte check does
    not). None: none of them, or a lock Python cannot open (AES)."""
    locked = sorted((i for i in infos if i.flag_bits & 0x1), key=lambda i: i.file_size)
    if not locked or locked[0].file_size > MAX_BYTES:
        return None
    for p in passwords:
        try:
            zf.read(locked[0], pwd=p.encode())
        except NotImplementedError:
            return None
        except Exception:  # noqa: BLE001, S112 - "Bad password", a failed checksum, bad data: not this one
            continue
        return p.encode()
    return None


def unpack(content: bytes, *, depth: int = 1, budget: list[int] | None = None,
           passwords: list[str] | None = None) -> tuple[list[Inner], int]:
    """The files inside a zip worth filing, and how many were left out. Raises
    ArchiveError when the zip cannot be opened safely. ``passwords``: what the mail says
    the password is, tried on a locked zip (release 440)."""
    budget = budget if budget is not None else [MAX_TOTAL_BYTES]
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise ArchiveError(f"not a readable zip ({exc})") from exc
    out: list[Inner] = []
    left_out = 0
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_ENTRIES:
            raise ArchiveError(f"{len(infos)} files inside (limit {MAX_ENTRIES})")
        pwd: bytes | None = None
        if any(i.flag_bits & 0x1 for i in infos):
            pwd = _zip_password(zf, infos, passwords or [])
            if pwd is None:
                raise ArchiveError("password-protected")
        for info in infos:
            path = info.filename.replace("\\", "/").lstrip("/")
            if _JUNK_RX.search(path):
                continue
            name = posixpath.basename(path)
            dirs = [d for d in posixpath.dirname(path).split("/") if d and d not in (".", "..")]
            if info.file_size > budget[0]:
                raise ArchiveError("too large unpacked")
            nested = ext_of(name) == "zip" and depth < MAX_DEPTH
            why = None if nested else keep_reason(name, _mime(name), info.file_size)
            if why:
                left_out += 1
                continue
            try:
                with zf.open(info, pwd=pwd) as fh:
                    data = fh.read(MAX_BYTES + 1)      # never trust the declared size
            except (zipfile.BadZipFile, OSError, RuntimeError, ValueError) as exc:
                raise ArchiveError(f"damaged entry {name} ({exc})") from exc
            if len(data) > MAX_BYTES:
                left_out += 1
                continue
            budget[0] -= len(data)
            if budget[0] < 0:
                raise ArchiveError("too large unpacked")
            if nested and is_zip(name, data):
                try:
                    inner, lo = unpack(data, depth=depth + 1, budget=budget, passwords=passwords)
                except ArchiveError:
                    inner, lo = [], 0
                    out.append(Inner(path, name, dirs, data, "application/zip"))
                stem = re.sub(r"\.zip$", "", name, flags=re.I)
                for x in inner:
                    out.append(Inner(f"{path}/{x.path}", x.name, [*dirs, stem, *x.dirs], x.data, x.mime))
                left_out += lo
                continue
            if nested and keep_reason(name, _mime(name), len(data)):   # named .zip, is not one
                left_out += 1
                continue
            out.append(Inner(path, name, dirs, data, _mime(name)))
    return out, left_out


def _h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:12]


async def ingest_file(ingest: IngestFn, tenant: str, entity_id: str, content: bytes,
                      fname: str, mime: str, fields: dict[str, Any], *,
                      folders: list[str] | None = None,
                      passwords: list[str] | None = None) -> tuple[list[dict[str, Any]], int]:
    """File one found file; a zip is opened and each document inside filed on its own.
    Returns the Register's answers and the number of inner files left out. Each inner
    file has its own source_ref (``<zip ref>#<path hash>``), so a retry after a
    half-done zip finds the filed ones as *seen*; for Drive the item_key carries the
    inner path, so a new version of the zip supersedes file by file."""
    if passwords:
        # what the mail says the file's password is goes with the file — and with each
        # file inside a zip: the Register tries it on a locked one and never keeps it
        fields = {**fields, "passwords": list(passwords)}
    if not is_zip(fname, content):
        return [await ingest(tenant, entity_id, content, fname, mime, fields)], 0
    try:
        inner, left_out = unpack(content, passwords=passwords)
    except ArchiveError as exc:
        meta = {**(fields.get("meta") or {}), "kept_as_zip": str(exc)[:200]}
        return [await ingest(tenant, entity_id, content, fname, mime, {**fields, "meta": meta})], 0
    stem = re.sub(r"\.zip$", "", fname, flags=re.I)
    answers: list[dict[str, Any]] = []
    for x in inner:
        f = dict(fields)
        f["source_ref"] = f"{fields['source_ref'][:280]}#{_h(x.path)}"
        if fields.get("item_key"):
            f["item_key"] = f"{fields['item_key'][:280]}#{_h(x.path)}"
        # The folders (Drive's, then the zip's own) and the file's name speak first;
        # the zip's name only when they say nothing ("KYC set.zip / scan_0012.pdf").
        f["section"] = (section_for(x.name, [*(folders or []), *x.dirs])
                        or section_for("", [stem]) or fields.get("section"))
        f["meta"] = {**(fields.get("meta") or {}), "from_zip": fname, "path_in_zip": x.path}
        answers.append(await ingest(tenant, entity_id, x.data, x.name, x.mime, f))
    return answers, left_out


def filed_as(outcomes: list[str], answers: list[dict[str, Any]]) -> dict[str, Any]:
    """What to remember of one found file: its outcome and document, or for a zip how
    many documents it gave."""
    if len(answers) == 1:
        return {"outcome": outcomes[0], "doc": (answers[0].get("document") or {}).get("id")}
    return {"outcome": f"zip: {len(answers)} file(s)" if answers else "left out", "doc": None}
