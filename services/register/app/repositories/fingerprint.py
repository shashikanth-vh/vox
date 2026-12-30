"""What a file SAYS, not how its bytes happen to be laid out — so one document is kept once.

The register already keeps one copy of the same BYTES (SHA-256). But the same document
very often arrives with different bytes: downloaded again as "… (2).xlsx", re-saved by
Excel, attached to a mail by one person and dropped into Drive by another, compressed
for e-mail. Release 401 (Dec 2026) adds three things, all pure functions of the bytes:

* :func:`repair` — two kinds of damaged PDF seen in the field are put right first:
  a PDF wrapped in a Java serialisation envelope (header ``AC ED 00 05``; the real PDF
  sits inside, complete — some portals deliver ITRs this way) and a PDF padded with
  zero bytes after its end (viewers that look for the trailer at the end refuse it).
* :func:`content_key` — a fingerprint of the CONTENT, by format: an Excel workbook's
  cell values, a Word/PowerPoint file's text, a PDF's text, a text file's text. Two
  files of one company with the same key say the same thing: one is a copy. Formats
  are never mixed (a Word file and its PDF are both kept), and a file with too little
  to go on (an empty template, a scanned PDF with no text) has no key at all.
* :func:`scan_print` / :func:`scan_alike` — a scanned PDF has no text, so PRISM keeps
  a small picture of a few of its pages. Two scans whose pages ALL match closely are
  probably one scan saved twice — only ever a SUGGESTION for a person: different years'
  audited accounts share whole pages of boilerplate, and only a page or two differs.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import re
import zipfile
from typing import Any

# 2: + sketch, saved date; 3: 16 pages; 4: rendered pages + OCR numbers; 5: download stamps left out
FINGERPRINT_VERSION = 5
MAX_BYTES = 80 * 1024 * 1024          # bigger files are left alone (no key, no print)
MIN_TEXT = 30                         # characters of text a key needs (letters/digits)
MIN_PDF_TEXT = 200                    # a PDF with less text than this is treated as a scan
MIN_CELLS = 2                         # filled cells a workbook needs
MAX_CELLS = 400_000
MAX_PAGES = 400
SCAN_W, SCAN_H = 24, 32               # the picture kept of each sampled page
SCAN_PAGES = 16                       # pages sampled from a scan (first and last included)
SAME_SCAN = 0.985                     # every sampled page at least this alike: suggested
SAME_NUMBERS = 0.80                   # …and the numbers read off each page agree this much: the same scan
MIN_NUMBERS = 8                       # (from at least this many numbers)


# --------------------------------------------------------------------------- repair
_JAVA_MAGIC = b"\xac\xed\x00\x05"


def repair(data: bytes) -> tuple[bytes, str | None]:
    """``(bytes, how)`` — the file put right, and how (``None`` when nothing was wrong)."""
    if data.startswith(_JAVA_MAGIC):
        start = data.find(b"%PDF-")
        end = data.rfind(b"%%EOF")
        if 0 < start < 4096 and end > start:
            return data[start:end + 5] + b"\n", "unwrapped"
        return data, None
    if data.startswith(b"%PDF-") and data.endswith(b"\x00"):
        body = data.rstrip(b"\x00")
        if body.rstrip().endswith(b"%%EOF") and len(data) - len(body) >= 16:
            return body + (b"" if body.endswith(b"\n") else b"\n"), "padding removed"
    return data, None


# --------------------------------------------------------------------------- families
def family(filename: str | None, data: bytes) -> str | None:
    ext = (filename or "").rsplit(".", 1)[-1].lower() if "." in (filename or "") else ""
    if ext in ("xlsx", "xlsm"):
        return "xlsx"
    if ext in ("xls", "docx", "pptx", "pdf"):
        return ext
    if ext in ("txt", "csv", "tsv"):
        return "txt"
    if data.startswith(b"%PDF-"):
        return "pdf"
    return None


def _norm(text: str) -> str:
    return " ".join(text.split())


def _cell(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float):
        if v != v:                               # NaN
            return None
        if v == int(v) and abs(v) < 1e15:
            return str(int(v))
        return repr(round(v, 6))
    if isinstance(v, int):
        return str(v)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    s = _norm(str(v))
    return s or None


def _xlsx_cells(data: bytes) -> list[str]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out: list[str] = []
    try:
        for si, ws in enumerate(wb.worksheets):
            for ri, row in enumerate(ws.iter_rows(values_only=True)):
                for ci, v in enumerate(row):
                    c = _cell(v)
                    if c is not None:
                        out.append(f"{si}|{ri}|{ci}|{c}")
                        if len(out) > MAX_CELLS:
                            return []
    finally:
        wb.close()
    return out


def _xls_cells(data: bytes) -> list[str]:
    try:
        import xlrd  # type: ignore[import-untyped]
    except ImportError:                          # pragma: no cover - optional
        return []
    book = xlrd.open_workbook(file_contents=data, on_demand=True)
    out: list[str] = []
    for si in range(book.nsheets):
        sh = book.sheet_by_index(si)
        for ri in range(sh.nrows):
            for ci, v in enumerate(sh.row_values(ri)):
                c = _cell(v if v != "" else None)
                if c is not None:
                    out.append(f"{si}|{ri}|{ci}|{c}")
                    if len(out) > MAX_CELLS:
                        return []
    return out


_TAG = re.compile(r"<[^>]+>")


def _xml_text(xml: str) -> str:
    xml = re.sub(r"</w:p>|</a:p>|<w:br/>|<w:tab/>", " \n", xml)
    return _TAG.sub("", xml).replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")


def _media(z: zipfile.ZipFile, folder: str) -> str:
    """The pictures inside, by content: the same words with different charts or
    photos are two documents, not one."""
    digests = sorted(hashlib.sha256(z.read(n)).hexdigest()[:16] for n in z.namelist()
                     if n.startswith(folder) and not n.endswith("/"))
    return "\n#media " + " ".join(digests) if digests else ""


def _docx_text(data: bytes) -> tuple[str, str]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return _xml_text(z.read("word/document.xml").decode("utf-8", "ignore")), _media(z, "word/media/")


def _pptx_text(data: bytes) -> tuple[str, str]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
        names.sort(key=lambda n: int(re.sub(r"\D", "", n.rsplit("/", 1)[-1]) or 0))
        text = "\n".join(_xml_text(z.read(n).decode("utf-8", "ignore")) for n in names)
        return text, _media(z, "ppt/media/")


def _pdf_reader(data: bytes) -> Any:
    from pypdf import PdfReader

    return PdfReader(io.BytesIO(data))


def _pdf_text(reader: Any) -> str:
    parts = []
    for page in list(reader.pages)[:MAX_PAGES]:
        try:
            parts.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 - one unreadable page reads as empty
            parts.append("")
    return "\n".join(parts)


def _pdf_head(reader: Any, raw: str) -> str:
    """The first page's words in the order they LOOK. A PDF stores its text in the order
    it was drawn, and many store the heading last ("BALANCE SHEET AS ON MARCH 31, 2023"
    after the whole table), so the page read in file order starts with table rows and
    cannot be named. Laid out by position, the heading is where a reader sees it. Falls
    back to the file's own order when a page cannot be laid out."""
    try:
        laid = reader.pages[0].extract_text(extraction_mode="layout") or ""
        laid = "\n".join(" ".join(ln.split()) for ln in laid.splitlines() if ln.strip())
    except Exception:  # noqa: BLE001 - an odd page: the file's own order will do
        laid = ""
    return (laid if _enough(laid, MIN_TEXT) else raw.lstrip())[:HEAD_CHARS]


def _enough(text: str, least: int = MIN_TEXT) -> bool:
    return sum(ch.isalnum() for ch in text) >= least


# The day a copy was MADE is not part of what a paper says. A bank statement downloaded by
# one analyst in April and by another in October is the same statement; the only words that
# differ are "Statement Request/Download Date: 15/04/2026". Those stamps — a word that says
# the copy was downloaded, generated or printed, then a date and perhaps a time — are left
# out of the content key (release 425; found on staging, where both copies were kept).
# A date that stands for anything else ("Date: 12/04/2026" on a letter, a period, a value
# date) is content and stays.
_MON = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_DATE = (r"(?:\d{1,2}\s?[/.\-]\s?\d{1,2}\s?[/.\-]\s?\d{2,4}|\d{4}-\d{2}-\d{2}|"
         r"\d{1,2}[\s\-]?" + _MON + r"[\s\-,]*\d{2,4}|" + _MON + r"\s\d{1,2},?\s\d{4})")
_STAMP_RX = re.compile(
    r"(?:\b(?:statement\s+)?request\s?/\s?download|\bdownload(?:ed)?|\bgenerat(?:ed|ion)|\bprint(?:ed)?|"
    r"\bextract(?:ed|ion)?|\bexport(?:ed)?)"
    r"\s*(?:date\s*(?:&|and)\s*time|date|time|on|at)?\s*[:\-]?\s*" + _DATE +
    r"(?:[\s,T]*(?:at\s*)?\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AaPp]\.?[Mm]\.?)?(?:\s*(?:IST|GMT|UTC))?)?", re.I)


def _stable(body: str) -> str:
    """``body`` without the stamps that say when this copy was made."""
    return _STAMP_RX.sub(" ", " ".join(body.split(" "))) if body else body


def _key(fam: str, body: str) -> str:
    # spaces and line breaks around a stamp differ between two copies too: the key is of the
    # words, whatever white space sat between them
    body = _norm(_stable(_norm(body))) if _STAMP_RX.search(_norm(body)) else body
    return f"{fam}:{hashlib.sha256(body.encode('utf-8', 'ignore')).hexdigest()[:40]}"


# --------------------------------------------------------------------------- scans
def _print_of(im: Any) -> list[int] | None:
    """A rendered page as a small, blurred, contrast-normalised picture."""
    from PIL import ImageFilter

    im = im.convert("L")
    im = im.filter(ImageFilter.GaussianBlur(max(1.0, im.width / (SCAN_W * 2))))
    px = list(im.resize((SCAN_W, SCAN_H)).getdata())
    mean = sum(px) / len(px)
    sd = (sum((p - mean) ** 2 for p in px) / len(px)) ** 0.5
    if sd < 1:
        return None                              # a blank page says nothing
    return [max(-127, min(127, round((p - mean) / sd * 32))) for p in px]


def _picks(n: int) -> list[int]:
    if n <= SCAN_PAGES:
        return list(range(n))
    return sorted({round(i * (n - 1) / (SCAN_PAGES - 1)) for i in range(SCAN_PAGES)})


def _pdfium(data: bytes) -> Any:
    import pypdfium2 as pdfium  # type: ignore[import-untyped]

    return pdfium.PdfDocument(data)


def _pdfium_text(doc: Any) -> str:
    """The text as PDFium reads it — it reads fonts pypdf cannot (some portal PDFs)."""
    parts = []
    for i in range(min(len(doc), MAX_PAGES)):
        try:
            parts.append(doc[i].get_textpage().get_text_range() or "")
        except Exception:  # noqa: BLE001 - one unreadable page reads as empty
            parts.append("")
    return "\n".join(parts)


OCR_PAGES = 3                         # pages of a scan whose numbers are read (first, middle, last)
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _ocr_env() -> dict[str, str]:
    """OCR on ONE processor thread. Left to itself tesseract starts a thread per core for
    each page, and two files read at once took every core of the box for hours after an
    upgrade (release 422) — while being no quicker for it."""
    import os

    return {**os.environ, "OMP_THREAD_LIMIT": "1"}


def _ocr(image_bytes: bytes) -> str | None:
    """The words OCR reads off one picture; ``None`` where no OCR engine is installed."""
    import shutil
    import subprocess

    exe = shutil.which("tesseract")
    if not exe:
        return None
    try:
        return subprocess.run([exe, "stdin", "stdout", "--psm", "6", "-l", "eng"], input=image_bytes,  # noqa: S603 - fixed argv, the bytes go in on stdin
                              capture_output=True, timeout=90, check=False,
                              env=_ocr_env()).stdout.decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001 - a picture OCR cannot read has no words
        return ""


def _ocr_numbers(doc: Any, picks: list[int], texts: list[str] | None = None) -> list[list[str]] | None:
    """The numbers (amounts, dates, IDs — two digits or more) OCR reads off a few pages:
    what tells one month's statement, or one person's card, from another's. ``None``
    where no OCR engine is installed."""
    import shutil
    import subprocess

    exe = shutil.which("tesseract")
    if not exe:
        return None
    out: list[list[str]] = []
    for i in picks:
        try:
            im = doc[i].render(scale=150 / 72, grayscale=True).to_pil()
            buf = io.BytesIO()
            im.save(buf, "PNG")
            text = subprocess.run([exe, "stdin", "stdout", "--psm", "6", "-l", "eng"], input=buf.getvalue(),  # noqa: S603 - fixed argv, the page goes in on stdin
                                  capture_output=True, timeout=90, check=False,
                                  env=_ocr_env()).stdout.decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001 - a page OCR cannot read: no numbers for it
            text = ""
        if texts is not None:
            texts.append(text)                   # the page's words: what names a nameless scan
        nums = [x.replace(",", "") for x in _NUMBER.findall(text)]
        out.append(sorted(x for x in nums if sum(c.isdigit() for c in x) >= 2))
    return out


def _scan_print(doc: Any, *, ocr: bool = True, texts: list[str] | None = None) -> dict[str, Any] | None:
    """Pictures of up to 16 pages AS THEY LOOK (rendered — not a logo or watermark that
    happens to be embedded), and the numbers read off three of them."""
    n = len(doc)
    if not n:
        return None
    picks = _picks(n)
    prints: list[str] = []
    for i in picks:
        try:
            p = _print_of(doc[i].render(scale=40 / 72, grayscale=True).to_pil())
        except Exception:  # noqa: BLE001 - a page that will not render: no print for it
            p = None
        prints.append("" if p is None else bytes(v & 0xFF for v in p).hex())
    if not any(prints):
        return None
    out: dict[str, Any] = {"pages": n, "picks": picks, "p": prints}
    if ocr:
        ocr_picks = sorted({0, n // 2, n - 1})[:OCR_PAGES]
        nums = _ocr_numbers(doc, ocr_picks, texts)
        if nums is not None:
            out["ocr"] = {"picks": ocr_picks, "nums": nums}
    return out


def numbers_alike(a: dict[str, Any] | None, b: dict[str, Any] | None) -> tuple[float, int] | None:
    """How many of the numbers read off two scans' pages agree: the LEAST agreeing page
    (0–1), and how many numbers were read in all. ``None`` when either was not read."""
    oa, ob = (a or {}).get("ocr"), (b or {}).get("ocr")
    if not oa or not ob or oa.get("picks") != ob.get("picks"):
        return None
    from collections import Counter

    worst, total = 1.0, 0
    for x, y in zip(oa.get("nums") or [], ob.get("nums") or [], strict=False):
        cx, cy = Counter(x), Counter(y)
        union = sum((cx | cy).values())
        total += union
        if union:
            worst = min(worst, sum((cx & cy).values()) / union)
    return round(worst, 3), total


def _unhex(h: str) -> list[int]:
    return [b - 256 if b > 127 else b for b in bytes.fromhex(h)]


def scan_alike(a: dict[str, Any] | None, b: dict[str, Any] | None) -> float | None:
    """How alike two scans are: the LEAST alike sampled page (1.0 = the same picture).
    ``None`` when they cannot be compared (no prints, different page counts)."""
    if not a or not b or a.get("pages") != b.get("pages") or a.get("picks") != b.get("picks"):
        return None
    worst: float | None = None
    for x, y in zip(a.get("p") or [], b.get("p") or [], strict=False):
        if not x or not y or len(x) != len(y):
            continue
        u, v = _unhex(x), _unhex(y)
        den = (sum(p * p for p in u) * sum(q * q for q in v)) ** 0.5
        c = sum(p * q for p, q in zip(u, v, strict=True)) / den if den else 0.0
        worst = c if worst is None else min(worst, c)
    return None if worst is None else round(worst, 3)


# --------------------------------------------------------------------------- versions
SKETCH = 64                           # the smallest SKETCH item hashes are kept


def _sketch(items: Any) -> list[int] | None:
    """A bottom-k sketch of a file's cells or word runs: two files' sketches estimate how
    much of their content they share (see :func:`similarity`), without keeping it."""
    hs: set[int] = set()
    for it in items:
        hs.add(int.from_bytes(hashlib.blake2b(it.encode("utf-8", "ignore"), digest_size=8).digest(),
                              "big") >> 1)
    return sorted(hs)[:SKETCH] if hs else None


def _shingles(text: str, n: int = 4) -> list[str]:
    words = text.split()[:60_000]
    return [" ".join(words[i:i + n]) for i in range(max(1, len(words) - n + 1))]


def similarity(a: list[int] | None, b: list[int] | None) -> float | None:
    """How much of their content two files share, 0–1 (from their sketches)."""
    if not a or not b:
        return None
    sa, sb = set(a), set(b)
    union = sorted(sa | sb)[:SKETCH]
    return round(sum(1 for h in union if h in sa and h in sb) / len(union), 3)


_MODIFIED = re.compile(rb"<dcterms:modified[^>]*>([^<]+)</dcterms:modified>")


def _ooxml_modified(data: bytes) -> str | None:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        try:
            m = _MODIFIED.search(z.read("docProps/core.xml"))
        except KeyError:
            return None
    return m.group(1).decode().strip()[:25] if m else None


def _pdf_modified(reader: Any) -> str | None:
    try:
        meta = reader.metadata
        when = meta and (meta.modification_date or meta.creation_date)
    except Exception:  # noqa: BLE001 - odd dates in odd PDFs
        return None
    return when.isoformat()[:25] if when else None


# --------------------------------------------------------------------------- analyse
HEAD_CHARS = 3000                     # of the first page kept as ``head``
MAX_PICTURE = 15 * 1024 * 1024


def _cells_head(cells: list[str]) -> str | None:
    """The first sheet's first rows as lines of text: a workbook's own title is there."""
    rows: dict[int, list[str]] = {}
    for c in cells[:400]:
        si, ri, _, v = c.split("|", 3)
        if si != "0" or int(ri) > 30:
            continue
        rows.setdefault(int(ri), []).append(v)
    return "\n".join(" ".join(v) for _, v in sorted(rows.items()))[:HEAD_CHARS] or None


def _is_picture(filename: str | None, data: bytes) -> bool:
    ext = (filename or "").rsplit(".", 1)[-1].lower() if "." in (filename or "") else ""
    return (ext in ("jpg", "jpeg", "png", "tif", "tiff", "bmp") and len(data) <= MAX_PICTURE
            and (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"
                 or data[:2] in (b"II", b"MM", b"BM")))


def analyse(data: bytes, filename: str | None, *, nameless: bool = False) -> dict[str, Any]:
    """Everything above at once: ``{"data", "repaired", "content_key", "scan", "sig",
    "modified", "prints", "head"}`` — ``prints`` is what is stored (the scan's page pictures
    and the sketch), ``modified`` the date the file itself says it was last saved, ``head``
    the words of its first page (a scan's by OCR), which name a file whose name says nothing.

    Never raises: a file PRISM cannot read is simply kept as it is, with no key."""
    out: dict[str, Any] = {"data": data, "repaired": None, "content_key": None, "scan": None,
                           "sig": None, "modified": None, "prints": None, "head": None}
    if not data or len(data) > MAX_BYTES:
        return out
    fixed, how = repair(data)
    if how:
        out["data"], out["repaired"] = fixed, how
    data = out["data"]
    fam = family(filename, data)
    try:
        if fam in ("xlsx", "docx", "pptx"):
            with contextlib.suppress(Exception):  # no date: versions are then asked about
                out["modified"] = _ooxml_modified(data)
        if fam == "xlsx":
            cells = _xlsx_cells(data)
            out["head"] = _cells_head(cells)
            if len(cells) >= MIN_CELLS:
                out["content_key"] = _key(fam, "\n".join(cells))
                out["sig"] = _sketch(cells)
        elif fam == "xls":
            cells = _xls_cells(data)
            out["head"] = _cells_head(cells)
            if len(cells) >= MIN_CELLS:
                out["content_key"] = _key(fam, "\n".join(cells))
                out["sig"] = _sketch(cells)
        elif fam in ("docx", "pptx"):
            raw, media = _docx_text(data) if fam == "docx" else _pptx_text(data)
            out["head"] = raw[:HEAD_CHARS]
            text = _norm(raw)
            if _enough(text):
                out["content_key"] = _key(fam, text + media)
                out["sig"] = _sketch(_shingles(text))
        elif fam == "txt":
            out["head"] = data[:HEAD_CHARS * 2].decode("utf-8", "ignore")[:HEAD_CHARS]
            text = _norm(data.decode("utf-8", "ignore"))
            if _enough(text):
                out["content_key"] = _key(fam, text)
                out["sig"] = _sketch(_shingles(text))
        elif fam == "pdf":
            reader = _pdf_reader(data)
            if reader.is_encrypted:
                return out                       # a password-protected statement: as it is
            out["modified"] = _pdf_modified(reader)
            raw = _pdf_text(reader)
            text = _norm(raw)
            doc = None
            if not _enough(text, MIN_PDF_TEXT):
                try:
                    doc = _pdfium(data)
                    raw = _pdfium_text(doc)           # fonts pypdf could not read
                    text = _norm(raw)
                except Exception:  # noqa: BLE001 - PDFium could not open it either
                    doc = None
            if _enough(text, MIN_PDF_TEXT):
                out["content_key"] = _key(fam, text)
                out["sig"] = _sketch(_shingles(text))
                out["head"] = _pdf_head(reader, raw)
            elif doc is not None:
                pages: list[str] = []
                out["scan"] = _scan_print(doc, texts=pages)
                out["head"] = (pages[0] if pages else "")[:HEAD_CHARS] or None
        elif fam is None and _is_picture(filename, data) and nameless:
            # a photo of a paper ("IMG-20240312-WA0007.jpg"): read only to name it
            out["head"] = (_ocr(data) or "")[:HEAD_CHARS] or None
    except Exception:  # noqa: BLE001, S110 - unreadable: kept, compared by bytes only
        pass
    prints = {**(out["scan"] or {}), **({"sig": out["sig"]} if out["sig"] else {})}
    out["prints"] = prints or None
    return out


# --------------------------------------------------------------------------- names
_COPY_MARKS = re.compile(
    r"\(\s*\d+\s*\)|\bcopy\s+of\b|\bcopy\b|\bcompressed\b|\bduplicate\b|\bfinal\b|\brevised\b",
    re.IGNORECASE)
_GENERIC = {"document", "doc", "docs", "scan", "scanned", "image", "img", "file", "files", "download",
            "attachment", "untitled", "book", "book1", "sheet", "new microsoft excel worksheet",
            "new microsoft word document", "new document", "pdf", "print", "printout"}


def name_key(filename: str | None) -> str | None:
    """A file's name without its copy marks — "Debt Profile 31.03.2026 (2).xlsx" and
    "Debt Profile 31.03.2026.xlsx" share one. ``None`` for names that say nothing."""
    stem = (filename or "").rsplit("/", 1)[-1]
    if "." in stem:
        stem = stem.rsplit(".", 1)[0]
    stem = _COPY_MARKS.sub(" ", stem.replace("_", " "))
    key = " ".join(re.sub(r"[^a-z0-9]+", " ", stem.lower()).split())
    bare = re.sub(r"\d+", "", key).strip()
    if len(key) < 4 or key in _GENERIC or bare in _GENERIC or not bare:
        return None
    return key


def pack_scan(scan: dict[str, Any] | None) -> bytes | None:
    import json
    import zlib

    return zlib.compress(json.dumps(scan, separators=(",", ":")).encode()) if scan else None


def unpack_scan(blob: bytes | None) -> dict[str, Any] | None:
    import json
    import zlib

    if not blob:
        return None
    try:
        return json.loads(zlib.decompress(blob))
    except Exception:  # noqa: BLE001 - a damaged print is no print
        return None
