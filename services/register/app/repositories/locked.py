"""Files that need a password to open (release 440).

A customer sends a bank statement, an ITR or a set of papers locked with a password,
and writes the password in the mail. PRISM cannot read a locked file — not to place
it, not to name it, not to show it. With the password it makes an UNLOCKED COPY, which
becomes the document people open; the file as it came is kept behind it (superseded,
nothing deleted). The password itself is used once and never stored, logged or shown.

What can be opened here: PDFs, Excel / Word / PowerPoint files (old and new formats)
and zips locked the ordinary way. A zip locked with AES cannot (said so, plainly).
"""

from __future__ import annotations

import io
import zipfile

OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"      # an old Office file, or the wrapper of a locked new one
MAX_TRIES = 12                                    # passwords tried on one file in one go


class CannotUnlockError(Exception):
    """This kind of lock is not one PRISM can open, whatever the password."""


def _is_pdf(data: bytes, filename: str | None) -> bool:
    return data[:5] == b"%PDF-" or (filename or "").lower().endswith(".pdf")


def _is_zip(data: bytes) -> bool:
    return data[:4] in (b"PK\x03\x04", b"PK\x05\x06")


def kind_of(data: bytes, filename: str | None) -> str | None:
    """``"pdf"`` / ``"office"`` / ``"zip"`` when the file needs a password to open, else
    None. A PDF that only forbids printing or copying opens without one: not locked."""
    try:
        if _is_pdf(data, filename):
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            if not reader.is_encrypted:
                return None
            return None if reader.decrypt("") else "pdf"
        if data[:8] == OLE:
            import msoffcrypto

            return "office" if msoffcrypto.OfficeFile(io.BytesIO(data)).is_encrypted() else None
        if _is_zip(data) and not _is_office_zip(data):
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                return "zip" if any(i.flag_bits & 0x1 for i in zf.infolist() if not i.is_dir()) else None
    except Exception:  # noqa: BLE001 - a file that cannot be parsed is damaged, not locked
        return None
    return None


def _is_office_zip(data: bytes) -> bool:
    """An .xlsx / .docx / .pptx is a zip too; a locked one is an OLE wrapper, never this."""
    return b"[Content_Types].xml" in data[:4000]


def open_with(data: bytes, filename: str | None, password: str) -> bytes | None:
    """The file unlocked with ``password``; None when the password does not open it."""
    if not password:
        return None
    if _is_pdf(data, filename):
        return _pdf(data, password)
    if data[:8] == OLE:
        return _office(data, password)
    if _is_zip(data):
        return _zip(data, password)
    return None


def _pdf(data: bytes, password: str) -> bytes | None:
    from pypdf import PdfReader, PdfWriter

    try:
        reader = PdfReader(io.BytesIO(data))
        if not reader.decrypt(password):
            return None
        writer = PdfWriter(clone_from=reader)
        out = io.BytesIO()
        writer.write(out)
    except Exception:  # noqa: BLE001 - a lock pypdf cannot undo: treated as "does not open"
        return None
    return out.getvalue()


def _office(data: bytes, password: str) -> bytes | None:
    import msoffcrypto

    try:
        f = msoffcrypto.OfficeFile(io.BytesIO(data))
        try:
            f.load_key(password=password, verify_password=True)
        except TypeError:                    # an old format: no check before decrypting
            f.load_key(password=password)
        out = io.BytesIO()
        f.decrypt(out)
    except Exception:  # noqa: BLE001 - a wrong password, in whichever way this format says it
        return None
    got = out.getvalue()
    # a wrong password on an old format can "decrypt" to rubbish: it must still be a file
    return got if got[:4] == b"PK\x03\x04" or got[:8] == OLE else None


def _zip(data: bytes, password: str) -> bytes | None:
    """The same zip, its files unlocked. Raises CannotUnlockError for an AES lock."""
    try:
        src = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError):
        return None
    out = io.BytesIO()
    with src, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            if info.is_dir():
                continue
            try:
                body = src.read(info, pwd=password.encode())
            except NotImplementedError as exc:
                raise CannotUnlockError(
                    "This zip is locked in a way PRISM cannot open (AES). Unzip it on your "
                    "computer and upload the files.") from exc
            except (RuntimeError, zipfile.BadZipFile, OSError, ValueError):
                return None                  # "Bad password for file", or its checksum fails
            dst.writestr(info.filename, body)
    return out.getvalue()
