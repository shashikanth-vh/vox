"""A file a browser cannot show, as something it can (release 411, Dec 2026).

**View** in the Data Register used to download every file. A PDF, a picture and a text
file open in the browser as they are; Word, Excel and PowerPoint files do not — so the
Register reads them and answers with their CONTENT as plain structure the screen draws:

* a workbook → its sheets as tables (the values Excel last calculated, not formulas);
* a Word document → its headings, paragraphs, list items and tables, in order;
* a presentation → each slide's text.

It is a reading view, not the file: fonts, colours, charts, pictures and page layout are
not reproduced (the screen says so, with Download beside it). Only text is returned —
never HTML — so nothing in a file can run in the browser. Sizes are capped (rows, columns,
blocks) and the answer says when something was left out.
"""

from __future__ import annotations

import contextlib
import io
import re
import zipfile
from datetime import date, datetime, time
from typing import Any
from xml.etree import (
    ElementTree as ET,  # noqa: S405 - the files are parsed for text only, entities are not expanded
)

MAX_BYTES = 40 * 1024 * 1024
MAX_SHEETS = 15
MAX_ROWS = 500
MAX_COLS = 40
MAX_BLOCKS = 1500
MAX_SLIDES = 120
MAX_CELL = 400

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def kind_of(filename: str | None, data: bytes) -> str | None:
    ext = (filename or "").rsplit(".", 1)[-1].lower() if "." in (filename or "") else ""
    if data[:2] == b"PK":
        if ext in ("xlsx", "xlsm"):
            return "xlsx"
        if ext in ("docx", "pptx"):
            return ext
    if ext == "xls" and data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "xls"
    return None


def _show(v: Any) -> str:
    """A cell as a person reads it."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        if v != v:
            return ""
        if v == int(v) and abs(v) < 1e15:
            return f"{int(v):,}" if abs(v) >= 10000 else str(int(v))
        return f"{v:,.2f}"
    if isinstance(v, int):
        return f"{v:,}" if abs(v) >= 10000 else str(v)
    if isinstance(v, datetime):
        return v.strftime("%d %b %Y") if v.time() == time(0, 0) else v.strftime("%d %b %Y %H:%M")
    if isinstance(v, date):
        return v.strftime("%d %b %Y")
    return " ".join(str(v).split())[:MAX_CELL]


def _trim(rows: list[list[str]]) -> list[list[str]]:
    """Without the empty rows at the end and the empty columns on the right."""
    while rows and not any(rows[-1]):
        rows.pop()
    width = max((max((i + 1 for i, c in enumerate(r) if c), default=0) for r in rows), default=0)
    return [r[:width] + [""] * (width - len(r)) for r in rows]


def _xlsx(data: bytes) -> dict[str, Any]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    sheets: list[dict[str, Any]] = []
    left_out = 0
    try:
        for ws in wb.worksheets:
            if ws.sheet_state != "visible":
                continue
            if len(sheets) >= MAX_SHEETS:
                left_out += 1
                continue
            rows: list[list[str]] = []
            more_rows = more_cols = False
            for r in ws.iter_rows(values_only=True):
                if len(rows) >= MAX_ROWS:
                    more_rows = True
                    break
                more_cols = more_cols or any(c is not None for c in r[MAX_COLS:])
                rows.append([_show(c) for c in r[:MAX_COLS]])
            sheets.append({"name": ws.title, "rows": _trim(rows), "more_rows": more_rows,
                           "more_cols": more_cols})
    finally:
        wb.close()
    return {"kind": "sheets", "sheets": sheets, "more_sheets": left_out}


def _xls(data: bytes) -> dict[str, Any]:
    import xlrd  # type: ignore[import-untyped]

    book = xlrd.open_workbook(file_contents=data, on_demand=True)
    sheets = []
    for si in range(min(book.nsheets, MAX_SHEETS)):
        sh = book.sheet_by_index(si)
        rows = []
        for ri in range(min(sh.nrows, MAX_ROWS)):
            out = []
            for ci in range(min(sh.ncols, MAX_COLS)):
                cell = sh.cell(ri, ci)
                v: Any = cell.value
                if cell.ctype == xlrd.XL_CELL_DATE:
                    with contextlib.suppress(Exception):  # not a date after all: the number as it is
                        v = xlrd.xldate_as_datetime(v, book.datemode)
                out.append(_show(v if v != "" else None))
            rows.append(out)
        sheets.append({"name": sh.name, "rows": _trim(rows), "more_rows": sh.nrows > MAX_ROWS,
                       "more_cols": sh.ncols > MAX_COLS})
    return {"kind": "sheets", "sheets": sheets, "more_sheets": max(0, book.nsheets - MAX_SHEETS)}


def _para_text(p: ET.Element) -> str:
    parts = []
    for el in p.iter():
        if el.tag == _W + "t":
            parts.append(el.text or "")
        elif el.tag in (_W + "tab",):
            parts.append("\t")
        elif el.tag in (_W + "br", _W + "cr"):
            parts.append("\n")
    return "".join(parts).strip()


def _docx(data: bytes) -> dict[str, Any]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        info = z.getinfo("word/document.xml")
        if info.file_size > MAX_BYTES:
            return {"kind": "none", "why": "The document is too large to show here."}
        root = ET.fromstring(z.read("word/document.xml"))  # noqa: S314 - text only; no entity expansion in ElementTree
    body = root.find(_W + "body")
    blocks: list[dict[str, Any]] = []
    truncated = False
    for el in list(body) if body is not None else []:
        if len(blocks) >= MAX_BLOCKS:
            truncated = True
            break
        if el.tag == _W + "p":
            text = _para_text(el)
            if not text:
                continue
            style = el.find(f"{_W}pPr/{_W}pStyle")
            name = (style.get(_W + "val") or "").lower() if style is not None else ""
            m = re.match(r"heading\s*(\d)", name)
            if m or name in ("title", "subtitle"):
                blocks.append({"t": "h", "level": min(3, int(m.group(1))) if m else 1, "text": text})
            elif el.find(f"{_W}pPr/{_W}numPr") is not None or name.startswith("list"):
                blocks.append({"t": "li", "text": text})
            else:
                blocks.append({"t": "p", "text": text})
        elif el.tag == _W + "tbl":
            rows: list[list[str]] = []
            for tr in el.iter(_W + "tr"):
                if len(rows) >= MAX_ROWS:
                    truncated = True
                    break
                rows.append([" ".join(filter(None, (_para_text(p) for p in tc.iter(_W + "p"))))[:MAX_CELL]
                             for tc in tr.findall(_W + "tc")][:MAX_COLS])
            if rows:
                blocks.append({"t": "table", "rows": rows})
    return {"kind": "doc", "blocks": blocks, "truncated": truncated}


def _pptx(data: bytes) -> dict[str, Any]:
    slides = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
        names.sort(key=lambda n: int(re.sub(r"\D", "", n.rsplit("/", 1)[-1]) or 0))
        for i, n in enumerate(names[:MAX_SLIDES], 1):
            root = ET.fromstring(z.read(n))  # noqa: S314 - text only
            lines = []
            for p in root.iter(_A + "p"):
                text = "".join(t.text or "" for t in p.iter(_A + "t")).strip()
                if text:
                    lines.append(text[:MAX_CELL * 2])
            slides.append({"n": i, "lines": lines})
    return {"kind": "slides", "slides": slides, "more_slides": max(0, len(names) - MAX_SLIDES)}


def render(data: bytes, filename: str | None) -> dict[str, Any]:
    """The file's content for the screen. Never raises: a file that cannot be read answers
    ``{"kind": "none", "why": …}`` and the screen offers the download."""
    if not data:
        return {"kind": "none", "why": "This document has no bytes on the register."}
    if len(data) > MAX_BYTES:
        return {"kind": "none", "why": "The file is too large to show here."}
    kind = kind_of(filename, data)
    try:
        if kind == "xlsx":
            return _xlsx(data)
        if kind == "xls":
            return _xls(data)
        if kind == "docx":
            return _docx(data)
        if kind == "pptx":
            return _pptx(data)
    except Exception as exc:  # noqa: BLE001 - password-protected, damaged, or not what its name says
        return {"kind": "none", "why": f"The file could not be read ({type(exc).__name__}): "
                                       "it may be password-protected or damaged."}
    return {"kind": "none", "why": "This kind of file cannot be shown in the browser."}
