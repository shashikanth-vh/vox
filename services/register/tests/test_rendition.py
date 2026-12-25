"""Release 411: View shows a file in place. A browser shows a PDF or a picture itself; a
Word / Excel / PowerPoint file is answered as what it SAYS — text and tables, never HTML."""

from __future__ import annotations

import io
import zipfile
from datetime import datetime

from httpx import AsyncClient
from openpyxl import Workbook

from app.repositories import rendition
from tests.test_duplicates import ADMIN, XLSX, _entity, _ingest, _text_pdf

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Debt"
    ws.append(["Lender", "Sanctioned", "Outstanding", "As on"])
    ws.append(["HDFC Bank", 250000000, 187500000.5, datetime(2026, 3, 31)])
    ws.append(["<script>alert(1)</script>", 12, None, None])
    ws.append([None, None, None, None])
    hidden = wb.create_sheet("Working")
    hidden.sheet_state = "hidden"
    hidden.append(["not for the reader"])
    wb.create_sheet("Notes").append(["Rates are per annum"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _docx() -> bytes:
    def p(text: str, style: str = "", lst: bool = False) -> str:
        ppr = (f'<w:pStyle w:val="{style}"/>' if style else "") + ("<w:numPr/>" if lst else "")
        return f"<w:p><w:pPr>{ppr}</w:pPr><w:r><w:t>{text}</w:t></w:r></w:p>"

    def cell(text: str) -> str:
        return f"<w:tc>{p(text)}</w:tc>"

    body = (p("Indicative Term Sheet", "Heading1") + p("Pulze Batteries Private Limited seeks a term loan.")
            + p("Tenor: 36 months", lst=True) + p("")
            + f"<w:tbl><w:tr>{cell('Facility')}{cell('Amount')}</w:tr>"
              f"<w:tr>{cell('Term loan')}{cell('Rs 5 crore')}</w:tr></w:tbl>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml",
                   f'<?xml version="1.0"?><w:document {W}><w:body>{body}</w:body></w:document>')
    return buf.getvalue()


def _pptx() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, lines in ((2, ["Financials", "Revenue Rs 177 crore"]), (1, ["Company overview"])):
            ps = "".join(f"<a:p><a:r><a:t>{ln}</a:t></a:r></a:p>" for ln in lines)
            z.writestr(f"ppt/slides/slide{n}.xml",
                       f'<?xml version="1.0"?><p:sld xmlns:p="p" {A}>{ps}</p:sld>')
    return buf.getvalue()


def test_a_workbook_is_its_visible_sheets_as_tables():
    r = rendition.render(_xlsx(), "Debt Profile.xlsx")
    assert r["kind"] == "sheets" and [s["name"] for s in r["sheets"]] == ["Debt", "Notes"], \
        "a hidden sheet is not shown"
    rows = r["sheets"][0]["rows"]
    assert rows[0] == ["Lender", "Sanctioned", "Outstanding", "As on"]
    assert rows[1] == ["HDFC Bank", "250,000,000", "187,500,000.50", "31 Mar 2026"]
    # text only: whatever a cell holds is shown as characters, and the empty tail is dropped
    assert rows[2][0] == "<script>alert(1)</script>" and len(rows) == 3


def test_a_word_document_is_its_headings_paragraphs_lists_and_tables():
    r = rendition.render(_docx(), "IP Term Sheet_Pulze Batteries.docx")
    assert r["kind"] == "doc" and [b["t"] for b in r["blocks"]] == ["h", "p", "li", "table"]
    assert r["blocks"][0] == {"t": "h", "level": 1, "text": "Indicative Term Sheet"}
    assert r["blocks"][3]["rows"] == [["Facility", "Amount"], ["Term loan", "Rs 5 crore"]]


def test_a_deck_is_its_slides_in_order():
    r = rendition.render(_pptx(), "Deck.pptx")
    assert r["kind"] == "slides" and [s["lines"][0] for s in r["slides"]] == ["Company overview",
                                                                             "Financials"]


def test_what_cannot_be_read_says_so_instead_of_failing():
    assert rendition.render(b"PK\x03\x04 not really a workbook", "Broken.xlsx")["kind"] == "none"
    assert rendition.render(_text_pdf(["a pdf is shown by the browser itself"]), "A.pdf")["kind"] == "none"
    assert rendition.render(b"", "Empty.docx")["kind"] == "none"
    assert "too large" in rendition.render(b"PK" + b"0" * (rendition.MAX_BYTES + 1), "Huge.xlsx")["why"]


async def test_view_answers_with_the_files_content_and_follows_the_companys_scope(client: AsyncClient):
    eid = await _entity(client)
    a = await _ingest(client, eid, _xlsx(), "Debt Profile.xlsx", kind="drive", ref="v-1", section="bank",
                      ctype=XLSX)
    b = await _ingest(client, eid, _docx(), "IP Term Sheet_Pulze Batteries.docx", kind="drive", ref="v-2",
                      section="deal", ctype=DOCX)
    r = await client.get(f"/v1/documents/{a['document']['id']}/rendition", headers=ADMIN)
    assert (r.status_code == 200 and r.json()["kind"] == "sheets"
            and r.json()["name"] == "Debt Profile.xlsx"), r.text
    assert r.json()["sheets"][0]["rows"][1][0] == "HDFC Bank"
    r = await client.get(f"/v1/documents/{b['document']['id']}/rendition", headers=ADMIN)
    assert r.json()["kind"] == "doc" and r.json()["blocks"][0]["text"] == "Indicative Term Sheet"
    # the content is as private as the bytes: someone who may not read the company's file gets neither
    analyst = {"X-User-Email": "an@evamfinance.com", "X-User-Roles": "Analyst"}
    for path in ("rendition", "content"):
        assert (await client.get(f"/v1/documents/{a['document']['id']}/{path}",
                                 headers=analyst)).status_code == 403, path
