"""Zip archives on the Data Register, opened when a report reads them.

Borrowers send their papers as folders — "Bank Statements.zip", "ITR Reports.zip",
"CIBIL Scores.zip" — and the desk uploads them as they came. The Register keeps the
archive as one document; every reader (the CAM, the risk grade and IRG, the Company 360
index) opens it HERE at read time and treats each file inside as a document of its own,
named "<archive> / <path inside>".

Every file comes back whatever its type — PDF, workbook, scan, HTML bureau report,
Word, CSV — and the reader decides what it can read, naming anything it cannot. The
archive itself is never trusted:

* a member's path is only a LABEL (never a filesystem path); "..", empty and "."
  segments are dropped so a crafted name cannot even look like one;
* bounds on member count, per-file and total size (sizes from the zip's own header,
  which ``zipfile`` enforces while inflating — a member cannot grow past it);
* a zip inside the archive is opened too (borrowers' folders nest one level), but one
  inside THAT is refused with its reason — two levels down is a bomb's shape. A caller
  that takes whole folder trees (Studio's CAM, where an Admin drops one zip of zips)
  may open deeper with ``max_depth``; the member-count and size budget still spans
  every level, so depth never buys an archive more than those bounds;
* a password-protected member is named, not guessed at;
* OS packaging (``__MACOSX/``, ``._`` forks, ``.DS_Store``, ``Thumbs.db``) is left out:
  it is how the archive was made, not a document anyone sent.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath

# A borrower's folder: a year of monthly GST returns and statements per bank fits with
# room; past these the archive is a mistake or a bomb, and is refused with the reason.
MAX_MEMBERS = 200
MAX_MEMBER_BYTES = 50 * 1024 * 1024
MAX_TOTAL_BYTES = 250 * 1024 * 1024

# What a file inside is, by its extension — the archive carries no content type, and
# the readers route on it (".xls" only reaches DocRAG with the ms-excel type).
MEMBER_CTYPE = {
    ".pdf": "application/pdf", ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword", ".html": "text/html", ".htm": "text/html",
    ".csv": "text/csv", ".txt": "text/plain", ".md": "text/markdown",
    ".json": "application/json", ".xml": "application/xml",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".tif": "image/tiff", ".tiff": "image/tiff",
}

_PACKAGING = {".ds_store", "thumbs.db", "desktop.ini"}


@dataclass(frozen=True)
class Member:
    """One file inside an archive. ``name`` is its path inside, with " / " between a
    nested archive and its own files ("2025.zip / Kotak/April.pdf")."""

    name: str
    data: bytes
    suffix: str
    ctype: str


def is_zip(name: str, ctype: str, blob: bytes) -> bool:
    """A zip ARCHIVE of documents — not an .xlsx/.docx/.pptx, which are zips too and
    carry [Content_Types].xml at their root. (Sniffing for "xl/" in the first bytes
    mistook an archive holding an uncompressed .xlsx for a workbook.)"""
    if not blob.startswith(b"PK"):
        return False
    try:
        names = zipfile.ZipFile(io.BytesIO(blob)).namelist()
    except zipfile.BadZipFile:
        return False
    return "[Content_Types].xml" not in names


def _label(path: str) -> str:
    parts = [p for p in path.replace("\\", "/").split("/") if p not in ("", ".", "..")]
    return "/".join(parts)


def _packaging(path: str) -> bool:
    leaf = PurePosixPath(path).name
    return (path.startswith("__MACOSX/") or "/__MACOSX/" in path
            or leaf.startswith("._") or leaf.lower() in _PACKAGING)


class _Budget:
    def __init__(self) -> None:
        self.members = 0
        self.total = 0


def unpack_zip(blob: bytes, zip_name: str,
               max_depth: int = 1) -> tuple[list[Member], list[dict[str, str]]]:
    """Every file in the archive, plus the ones that could not be taken out — each
    skip as {"file": "<archive> / <path>", "member": "<path>", "reason": …}.
    ``max_depth`` = how many levels of zips inside zips are opened (1: one nested
    level, as the Register's readers take it)."""
    files: list[Member] = []
    skipped: list[dict[str, str]] = []
    _open(blob, zip_name, "", 0, _Budget(), files, skipped, max_depth)
    return files, skipped


def _open(blob: bytes, zip_name: str, prefix: str, depth: int, budget: _Budget,
          files: list[Member], skipped: list[dict[str, str]], max_depth: int = 1) -> None:
    def skip(member: str, reason: str) -> None:
        skipped.append({"file": f"{zip_name} / {member}" if member else zip_name,
                        "member": member, "reason": reason})

    try:
        zf = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile:
        skip(prefix.rstrip(" /"), "not a readable zip archive")
        return
    members = [m for m in zf.infolist() if not m.is_dir() and not _packaging(m.filename)]
    if budget.members + len(members) > MAX_MEMBERS:
        skip(prefix.rstrip(" /"),
             f"holds {len(members)} files — more than the {MAX_MEMBERS} an archive of "
             f"documents has; split it before uploading")
        return
    budget.members += len(members)
    for m in members:
        path = _label(m.filename) or "unnamed"
        name = f"{prefix}{path}"
        suffix = PurePosixPath(path).suffix.lower()
        if m.flag_bits & 0x1:
            skip(name, "password-protected — PRISM cannot open it")
            continue
        if m.file_size > MAX_MEMBER_BYTES:
            skip(name, f"larger than {MAX_MEMBER_BYTES // (1024 * 1024)} MB")
            continue
        if budget.total + m.file_size > MAX_TOTAL_BYTES:
            skip(name, f"past the {MAX_TOTAL_BYTES // (1024 * 1024)} MB this archive "
                       f"may unpack to")
            continue
        try:
            data = zf.read(m)
        except Exception:  # noqa: BLE001 - one corrupt member must not cost the rest
            skip(name, "could not be read from the zip (corrupt)")
            continue
        budget.total += len(data)
        if suffix == ".zip" or is_zip(path, "", data):
            if depth >= max_depth:
                skip(name, ("a zip inside a zip inside the upload — unpack it before "
                            "uploading") if max_depth == 1 else
                     f"zips nested more than {max_depth} levels deep — unpack it before "
                     "uploading")
                continue
            _open(data, zip_name, f"{name} / ", depth + 1, budget, files, skipped,
                  max_depth)
            continue
        files.append(Member(name, data, suffix, MEMBER_CTYPE.get(suffix, "")))
