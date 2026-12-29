"""A smaller copy of a document, for sending (release 418).

A bank's upload page or mailbox takes files up to a size. The desk asks for a document
"under 2 MB" and gets a COPY made to fit; the file on record is never changed and the copy
is not kept.

What can be made smaller is pictures, so:

* **a PDF** — every picture in it (a scanned page is one) is drawn smaller and saved again
  as JPEG, a step at a time until the file fits. Text and drawings stay as they are, so a
  PDF that is mostly text hardly changes. A scan whose pictures cannot be re-saved that way
  is, as a last step, drawn page by page as pictures;
* **a picture** (JPG, PNG, …) — made smaller the same way; it comes back as a JPG;
* **a Word, PowerPoint or Excel file** — the pictures inside it, in place;
* anything else (a zip, an old .xls, a text file) comes back as it is.

The answer says whether the size was reached. Lowering resolution is a trade: at the
smallest steps small print gets hard to read, so the steps stop where a page is still
legible and a file that cannot fit is returned at its smallest, marked as not reaching.
"""

from __future__ import annotations

import contextlib
import io
import re
import zipfile
from typing import Any

# (longest side of a picture in pixels, JPEG quality), gentlest first
STEPS = [(2200, 75), (1800, 65), (1500, 55), (1250, 48), (1050, 40), (900, 34), (760, 30)]
# drawing whole pages (the last step, for a scan): (dots per inch, JPEG quality)
PAGE_STEPS = [(110, 50), (90, 42), (72, 36), (60, 32)]
MAX_PAGES_DRAWN = 400
SMALL_PICTURE = 12_000                 # bytes: a logo, a stamp — not worth touching
_PICTURE_EXT = (".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp", ".gif")
_OFFICE_EXT = (".docx", ".pptx", ".xlsx", ".xlsm")
_MEDIA_RX = re.compile(r"^(word|ppt|xl)/media/[^/]+\.(jpe?g|png)$", re.I)


def _ext(name: str | None) -> str:
    m = re.search(r"\.[A-Za-z0-9]{1,6}$", name or "")
    return m.group(0).lower() if m else ""


def _fit(img: Any, side: int) -> Any:
    """The picture no larger than ``side`` on its longest side, in a mode JPEG can hold."""
    from PIL import Image

    if img.mode in ("RGBA", "LA", "P"):
        rgba = img.convert("RGBA")
        white = Image.new("RGB", rgba.size, (255, 255, 255))
        white.paste(rgba, mask=rgba.split()[-1])
        img = white
    elif img.mode not in ("RGB", "L"):
        img = img.convert("L" if img.mode in ("1", "I", "I;16", "F") else "RGB")
    if max(img.size) > side:
        scale = side / max(img.size)
        img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))),
                         Image.Resampling.LANCZOS)
    return img


def _start(size: int, want: int, steps: int) -> int:
    """Which step to begin at: a file ten times too big does not try the gentlest first."""
    ratio = want / max(1, size)
    return 0 if ratio > 0.25 else min(steps - 1, 1 if ratio > 0.12 else 2)


# --------------------------------------------------------------------------- PDF
def _pdf_pictures(data: bytes, side: int, quality: int) -> bytes | None:
    """The PDF with its pictures drawn smaller. None when nothing could be changed."""
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
    done: set[int] = set()
    changed = 0
    for page in writer.pages:
        try:
            images = list(page.images)
        except Exception:  # noqa: BLE001, S112 - a page whose pictures cannot be listed is left as it is
            continue
        for im in images:
            ref = im.indirect_reference
            if ref is None or ref.idnum in done:
                continue
            done.add(ref.idnum)
            try:
                obj: Any = ref.get_object()
                # The bytes the picture takes IN the file (im.data is pypdf's own re-saving of
                # it, not that). A picture with a see-through part would lose it: left alone.
                stored = len(getattr(obj, "_data", b"") or b"")
                if "/SMask" in obj or "/Mask" in obj or stored < SMALL_PICTURE:
                    continue
                pil = im.image
                if pil is None or pil.mode == "1":      # black-and-white fax pages are small already
                    continue
                im.replace(_fit(pil, side), quality=quality)
                changed += 1
            except Exception:  # noqa: BLE001, S112 - one picture that cannot be re-saved: the rest go on
                continue
        try:
            page.compress_content_streams()
        except Exception:  # noqa: BLE001, S112 - the page keeps its content as it was
            continue
    if not changed:
        return None
    with contextlib.suppress(Exception):       # tidying only
        writer.compress_identical_objects(remove_identicals=True, remove_orphans=True)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _is_scan(data: bytes) -> bool:
    """Pages that are pictures: almost no words in the first few."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        words = sum(len((p.extract_text() or "").split()) for p in reader.pages[:3])
        return words < 40
    except Exception:  # noqa: BLE001 - not sure: not drawn as pictures
        return False


def _pdf_pages(data: bytes, dpi: int, quality: int) -> bytes | None:
    """Every page drawn as a grey picture and bound again — a scan's last step."""
    import pypdfium2 as pdfium  # type: ignore[import-untyped]

    doc = pdfium.PdfDocument(data)
    try:
        if len(doc) > MAX_PAGES_DRAWN:
            return None
        pages = []
        for i in range(len(doc)):
            page = doc[i]
            pages.append(page.render(scale=dpi / 72).to_pil().convert("L"))
            page.close()
    finally:
        doc.close()
    if not pages:
        return None
    out = io.BytesIO()
    pages[0].save(out, "PDF", save_all=True, append_images=pages[1:], quality=quality, resolution=dpi)
    return out.getvalue()


def _pdf(data: bytes, want: int) -> tuple[bytes, str]:
    best, how = data, ""
    for side, quality in STEPS[_start(len(data), want, len(STEPS)):]:
        try:
            got = _pdf_pictures(data, side, quality)
        except Exception:  # noqa: BLE001 - a PDF pypdf cannot rewrite: try drawing its pages
            break
        if got is None:
            break
        if len(got) < len(best):
            best, how = got, "its pictures were made smaller"
        if len(best) <= want:
            return best, how
    if _is_scan(data):
        for dpi, quality in PAGE_STEPS:
            try:
                got = _pdf_pages(data, dpi, quality)
            except Exception:  # noqa: BLE001 - it keeps the best copy so far
                break
            if got is None:
                break
            if len(got) < len(best):
                best, how = got, "its pages were drawn again at a lower resolution"
            if len(best) <= want:
                break
    return best, how


# --------------------------------------------------------------------------- a picture
def _jpeg(img: Any, quality: int) -> bytes:
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality, optimize=True)
    return out.getvalue()


def _picture(data: bytes, want: int) -> tuple[bytes, str]:
    from PIL import Image

    src = Image.open(io.BytesIO(data))
    src.load()
    best, how = data, ""
    for side, quality in STEPS[_start(len(data), want, len(STEPS)):]:
        got = _jpeg(_fit(src, side), quality)
        if len(got) < len(best):
            best, how = got, "the picture was made smaller"
        if len(best) <= want:
            break
    return best, how


# --------------------------------------------------------------------------- Word / PowerPoint / Excel
def _office(data: bytes, want: int) -> tuple[bytes, str]:
    """The pictures inside the file made smaller, each kept in its own format and name."""
    from PIL import Image

    best, how = data, ""
    with zipfile.ZipFile(io.BytesIO(data)) as zin:
        infos = zin.infolist()
        media = [i for i in infos if _MEDIA_RX.match(i.filename) and i.file_size >= SMALL_PICTURE]
        if not media:
            return best, how
        blobs = {i.filename: zin.read(i.filename) for i in infos}
    for side, quality in STEPS[_start(len(data), want, len(STEPS)):]:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
            for info in infos:
                blob = blobs[info.filename]
                if info in media:
                    try:
                        img = Image.open(io.BytesIO(blob))
                        img.load()
                        buf = io.BytesIO()
                        if info.filename.lower().endswith(".png"):
                            small: Any = img
                            if max(img.size) > side:
                                scale = side / max(img.size)
                                small = img.resize((max(1, round(img.width * scale)),
                                                    max(1, round(img.height * scale))),
                                                   Image.Resampling.LANCZOS)
                            small.save(buf, "PNG", optimize=True)
                        else:
                            _fit(img, side).save(buf, "JPEG", quality=quality, optimize=True)
                        if buf.tell() < len(blob):
                            blob = buf.getvalue()
                    except Exception:  # noqa: BLE001, S110 - that picture stays as it is
                        pass
                # the first entry of an Office file must stay first and unchanged
                zout.writestr(info.filename, blob)
        got = out.getvalue()
        if len(got) < len(best):
            best, how = got, "the pictures inside it were made smaller"
        if len(best) <= want:
            break
    return best, how


# --------------------------------------------------------------------------- the door
def shrink(data: bytes, filename: str | None, max_bytes: int) -> dict[str, Any]:
    """``{"data", "name", "reached", "how", "original"}`` — a copy of ``data`` at most
    ``max_bytes`` where that can be done, else the smallest copy made (never larger than
    the original). ``name``: the file name to give the copy (a picture becomes a .jpg).
    Never raises: a file that cannot be read comes back as it is."""
    name = filename or "document"
    original = len(data)
    out: dict[str, Any] = {"data": data, "name": name, "reached": original <= max_bytes, "how": "",
                           "original": original}
    if original <= max_bytes:
        out["how"] = "it is already within the size"
        return out
    ext = _ext(name)
    try:
        if ext == ".pdf" or data[:5] == b"%PDF-":
            best, how = _pdf(data, max_bytes)
        elif ext in _PICTURE_EXT:
            best, how = _picture(data, max_bytes)
            if how and ext not in (".jpg", ".jpeg"):
                name = re.sub(r"\.[A-Za-z0-9]{1,6}$", "", name) + ".jpg"
        elif ext in _OFFICE_EXT and data[:2] == b"PK":
            best, how = _office(data, max_bytes)
        else:
            best, how = data, ""
    except Exception:  # noqa: BLE001 - whatever the file is, the original still downloads
        best, how = data, ""
    if not how or len(best) >= original:
        known = ext in (".pdf", *_PICTURE_EXT, *_OFFICE_EXT) or data[:5] == b"%PDF-"
        out["how"] = ("there was nothing in it that could be made smaller" if known
                      else "this kind of file cannot be made smaller")
        return out
    out.update(data=best, name=name, reached=len(best) <= max_bytes, how=how)
    return out
