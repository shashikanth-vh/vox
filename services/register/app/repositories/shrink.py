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
import time
import zipfile
from typing import Any

# (longest side of a picture in pixels, JPEG quality), gentlest first
STEPS = [(2200, 75), (1800, 65), (1500, 55), (1250, 48), (1050, 40), (900, 34), (760, 30)]
# drawing whole pages (the last step, for a scan): (dots per inch, JPEG quality)
PAGE_STEPS = [(110, 50), (90, 42), (72, 36), (60, 32)]
MAX_PAGES_DRAWN = 400
BUDGET_S = 40.0                        # seconds one file may take; the gateway waits longer than this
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
def _picture_of(obj: Any, raw: bytes, side: int) -> Any | None:
    """The picture a PDF image object holds, when it is one this can re-save: a JPEG
    (grey or colour), or an 8-bit grey / RGB bitmap. Anything else — a fax page, a CMYK
    print, a picture with a mask or its colours mapped — is left as it is."""
    from PIL import Image

    filt = obj.get("/Filter")
    if isinstance(filt, list):
        filt = filt[0] if len(filt) == 1 else None
    if "/SMask" in obj or "/Mask" in obj or "/Decode" in obj or obj.get("/ImageMask"):
        return None
    if filt == "/DCTDecode":
        img = Image.open(io.BytesIO(raw))
        if img.mode not in ("RGB", "L"):
            return None
        img.draft(img.mode, (side, side))          # a JPEG read at a smaller scale: much quicker
        return img
    if filt == "/FlateDecode" and int(obj.get("/BitsPerComponent", 0)) == 8 and "/DecodeParms" not in obj:
        mode = {"/DeviceRGB": "RGB", "/DeviceGray": "L"}.get(str(obj.get("/ColorSpace")))
        w, h = int(obj.get("/Width", 0)), int(obj.get("/Height", 0))
        if mode and w and h:
            pixels = obj.get_data()
            if len(pixels) == w * h * (3 if mode == "RGB" else 1):
                return Image.frombytes(mode, (w, h), pixels)
    return None


def _images(page: Any, depth: int = 0) -> list[Any]:
    """The image objects a page draws, those inside its forms too."""
    out: list[Any] = []
    try:
        res = page.get("/Resources")
        xobjects = res.get_object().get("/XObject") if res is not None else None
        items = list(xobjects.get_object().values()) if xobjects is not None else []
    except Exception:  # noqa: BLE001 - a page whose resources cannot be read is left as it is
        return out
    for ref in items:
        try:
            obj = ref.get_object()
            kind = obj.get("/Subtype")
        except Exception:  # noqa: BLE001, S112 - an object that cannot be read: the rest go on
            continue
        if kind == "/Image":
            out.append(ref)
        elif kind == "/Form" and depth < 2:
            out += _images(obj, depth + 1)
    return out


def _pdf_pictures(data: bytes, side: int, quality: int) -> bytes | None:
    """The PDF with its pictures drawn smaller. None when nothing could be changed.

    The pictures are re-saved where they sit in the file (their own JPEG bytes read once,
    at a reduced scale), which is several times quicker than taking each out and putting
    it back — a 27-page scan in a second or two a pass, not ten."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import NameObject, NumberObject

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
    done: set[int] = set()
    changed = 0
    for page in writer.pages:
        for ref in _images(page):
            idnum = getattr(ref, "idnum", None)
            if idnum is None or idnum in done:
                continue
            done.add(idnum)
            try:
                obj: Any = ref.get_object()
                raw = bytes(getattr(obj, "_data", b"") or b"")     # the bytes it takes IN the file
                if len(raw) < SMALL_PICTURE:
                    continue
                img = _picture_of(obj, raw, side)
                if img is None:
                    continue
                small = _fit(img, side)
                out = io.BytesIO()
                small.save(out, "JPEG", quality=quality)
                if out.tell() >= len(raw):
                    continue
                obj._data = out.getvalue()
                if hasattr(obj, "decoded_self"):
                    obj.decoded_self = None
                obj[NameObject("/Filter")] = NameObject("/DCTDecode")
                obj[NameObject("/Width")] = NumberObject(small.width)
                obj[NameObject("/Height")] = NumberObject(small.height)
                obj[NameObject("/BitsPerComponent")] = NumberObject(8)
                if "/DecodeParms" in obj:
                    del obj["/DecodeParms"]
                # a picture that keeps its number of colours keeps its colour profile
                space = str(obj.get("/ColorSpace", ""))
                kept = space in ("/DeviceRGB", "/DeviceGray") or space.startswith("[")
                if small.mode != img.mode or not kept:
                    obj[NameObject("/ColorSpace")] = NameObject(
                        "/DeviceGray" if small.mode == "L" else "/DeviceRGB")
                changed += 1
            except Exception:  # noqa: BLE001, S112 - one picture that cannot be re-saved: the rest go on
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


def _first_step(data: bytes, want: int) -> int:
    """Which step to begin at, found on a few of the file's own pictures: the gentlest
    one that brings THEM down by what the whole file needs. (Trying every step on every
    page is what made a long scan take a minute; a sample takes a moment.)"""
    from pypdf import PdfReader

    start = _start(len(data), want, len(STEPS))
    try:
        reader = PdfReader(io.BytesIO(data))
        refs: list[Any] = []
        for page in reader.pages:
            refs += _images(page)
            if len(refs) >= 40:
                break
        raws = []
        for ref in refs:
            obj = ref.get_object()
            raw = bytes(getattr(obj, "_data", b"") or b"")
            if len(raw) >= SMALL_PICTURE and _picture_of(obj, raw, 10_000) is not None:
                raws.append((obj, raw))
        sample = raws[:: max(1, len(raws) // 3)][:3]
        if not sample:
            return start
        need = want / len(data) * 0.92               # a little under: the rest of the file does not shrink
        before = sum(len(raw) for _, raw in sample)
        for n in range(start, len(STEPS)):
            side, quality = STEPS[n]
            after = 0
            for obj, raw in sample:
                out = io.BytesIO()
                _fit(_picture_of(obj, raw, side), side).save(out, "JPEG", quality=quality)
                after += min(out.tell(), len(raw))
            if after <= before * need:
                return n
        return len(STEPS) - 1
    except Exception:  # noqa: BLE001 - no sample: begin where the sizes alone say
        return start


def _pdf(data: bytes, want: int, until: float) -> tuple[bytes, str]:
    best, how = data, ""
    for side, quality in STEPS[_first_step(data, want):]:
        if time.monotonic() > until:
            return best, how
        try:
            got = _pdf_pictures(data, side, quality)
        except Exception:  # noqa: BLE001 - a PDF pypdf cannot rewrite: try drawing its pages
            break
        if got is None:
            continue           # this step made no picture smaller (they are small already): the next may
        if len(got) < len(best):
            best, how = got, "its pictures were made smaller"
        if len(best) <= want:
            return best, how
    if _is_scan(data):
        for dpi, quality in PAGE_STEPS:
            if time.monotonic() > until:
                break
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


def _picture(data: bytes, want: int, until: float) -> tuple[bytes, str]:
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
def _office(data: bytes, want: int, until: float) -> tuple[bytes, str]:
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
        if time.monotonic() > until:
            break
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
def shrink(data: bytes, filename: str | None, max_bytes: int, *, seconds: float = BUDGET_S) -> dict[str, Any]:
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
    # No more steps are begun after this: the copy made so far is what comes back, so a
    # very large file answers in time (marked as not reaching the size if it did not).
    until = time.monotonic() + seconds
    try:
        if ext == ".pdf" or data[:5] == b"%PDF-":
            best, how = _pdf(data, max_bytes, until)
        elif ext in _PICTURE_EXT:
            best, how = _picture(data, max_bytes, until)
            if how and ext not in (".jpg", ".jpeg"):
                name = re.sub(r"\.[A-Za-z0-9]{1,6}$", "", name) + ".jpg"
        elif ext in _OFFICE_EXT and data[:2] == b"PK":
            best, how = _office(data, max_bytes, until)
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
