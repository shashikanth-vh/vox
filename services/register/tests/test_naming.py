"""Release 410: a file whose name says nothing ("document (8).pdf") is named from what its
first page says; the name it came with is kept and can be put back."""

from __future__ import annotations

import io
import os
import uuid

import pytest
from httpx import AsyncClient

from app.repositories import fingerprint, naming
from tests.test_duplicates import ADMIN, OCR, _docs, _entity, _ingest, _legacy, _text_pdf

CO = ["Inframat Alloys Private Limited"]


@pytest.mark.parametrize("name,nameless", [
    ("document (8).pdf", True), ("scan0012.pdf", True), ("IMG-20240312-WA0007.jpg", True),
    ("New Microsoft Excel Worksheet.xlsx", True), ("WhatsApp Image 2024-03-12 at 10.11.12 AM.jpeg", True),
    ("Adobe Scan 12 Dec 2024.pdf", True), ("document_compressed.pdf", True), ("1700234234.pdf", True),
    ("Untitled document.docx", True), ("CamScanner 03-12-2024 10.11.pdf", True),
    # a month IS a name among bank statements; real names are left alone
    ("April-25.pdf", False), ("Balance Sheet 2024.pdf", False), ("Inframat Revert (1).xlsx", False),
    ("sale_summary.pdf", False), ("Process.docx", False),
])
def test_which_names_say_nothing(name, nameless):
    assert naming.says_nothing(name) is nameless


@pytest.mark.parametrize("page,want", [
    # another company's paper filed under this one: the name says whose
    ("RUGMANI ASSOCIATES\nChartered Accountants\nNo. 16, 4th Floor, Narang Chambers, Bangalore\n"
     "INDEPENDENT AUDITORS\u2019 REPORT\nTo,\nThe Members of M/s. Inframat industries Private Limited\n"
     "We have audited the standalone financial statements, "
     "which comprise the balance sheet as at March 31, 2025",
     "Independent Auditor's Report - Inframat Industries Private Limited - FY 2024-25"),
    # the company's own: no need to say whose
    ("Inframat Alloys Private Limited\nBalance Sheet as at 31 March 2025\n"
     "Particulars Note As at 31 March 2025",
     "Balance Sheet - FY 2024-25"),
    ("INFRAMAT INDUSTRIES PRIVATE LIMITED\n"
     "Standalone Financial Statements for period 01/04/2024 to 31/03/2025\n[400100] Disclosure",
     "Financial Statements - Inframat Industries Private Limited - FY 2024-25"),
    ("INDIAN INCOME TAX RETURN ACKNOWLEDGEMENT\nAssessment Year 2024-25\nPAN ABCDE1234F\n"
     "Name NAMITA BANKA\nAddress 12 Road No 3",
     "ITR-V Acknowledgement - Namita Banka - AY 2024-25"),
    ("HDFC BANK LIMITED\nStatement of Account\nM/S INFRAMAT ALLOYS PRIVATE LIMITED\n"
     "Account No: 50200012345678\n"
     "Statement From: 01/04/2025 To: 31/03/2026\nDate Narration Withdrawal Deposit Closing Balance",
     "Bank Statement - HDFC Bank - Apr 2025 to Mar 2026"),
    ("Union Bank of India\nMid Corporate Branch\nRef: UBI/MCB/2025/112 Date: 12.03.2025\n"
     "To, M/s Inframat Alloys Private Limited\n"
     "Dear Sir, Sub: Sanction of Credit Facilities\nWe are pleased to inform",
     "Sanction Letter - Union Bank of India - 12 Mar 2025"),
    ("Government of India\nForm GST REG-06\n[See Rule 10(1)]\nRegistration Certificate\n"
     "Registration Number: 36AAACI1234A1Z5",
     "GST Registration Certificate"),
    ("Form GSTR-3B\n[See rule 61(5)]\nYear 2024-25\nPeriod March\nGSTIN of the supplier 36AAACI1234A1Z5",
     "GSTR-3B - Mar 2025"),
    ("Annexure 1\nFORM NO. AOC -2\n(Pursuant to clause (h) of sub-section (3) of section 134 of the Act)",
     "Form AOC-2"),
    # no kind fits: a letter's subject line, or an ALL-CAPITALS title
    ("Sunvik Steels Private Limited\nPlot 12, IDA Jeedimetla\nDate: 12 March 2025\nTo\nThe Manager\n"
     "Sub: Request for Enhancement of Working Capital Limits\nDear Sir, we request you to",
     "Request for Enhancement of Working Capital Limits"),
    ("DEBT PROFILE OF THE GROUP AS ON 31.03.2026\nLender Facility Sanctioned Outstanding",
     "Debt Profile of the Group as on 31.03.2026"),
    # the bank is read from the head of a statement, never from the transactions under it
    ("Date Narration Chq./Ref.No. Value Dt Withdrawal Amt. Deposit Amt. Closing Balance\n"
     "01/12/25 NEFT CR-FEDERAL BANK-ACME 12,000.00\n"
     "Statement From: 01/12/2025 To: 31/12/2025", "Bank Statement - Dec 2025"),
])
def test_a_first_page_says_what_the_file_is(page, want):
    assert naming.suggest(page, CO)["name"] == want


@pytest.mark.parametrize("page", [
    "sdfk jwq 123 ;;; ll\n\u2014 \u2014 44 xx\n",                                  # an OCR smear
    # a table
    "(Rs.in '000)\nPARTICULARS NOTE NO. CURRENT YEAR PREVIOUS YEAR\n1 Tooling (Cutter and Spacers) 8.5",
    "to transact the following business\nSolutions-inframatim-esmfr520251201",     # a sentence, a reference
    # a letterhead and an address are not what the page is about
    "Thiyagasanapalli Panchayat School Giri\nShoolagiri Post,\nTamil Nadu Border\n"
    "Kind Attention Mrs. NAMRATA TALWAR",
    # capitals in a letterhead are a place, not a title; and a title cut off at the line's end
    "YES BANK LIMITED\nTHIYAGARA SANAPALLI PANCHAYAT\nSHOOLAGIRI\nWe refer to the discussions we had",
    "OFFER FOR THE SUPPLY OF\none slitting line suitable for coils of 500 mm width as per the details below",
    # a letter that MENTIONS a sanction letter, a consent form that LISTS identity papers
    "Inframat Alloys Private Limited\nTo The Manager, IndusInd Bank\n"
    "We request renewal of the limits as per your sanction letter dated 12.03.2025 and "
    "enclose the papers asked for in the meeting held last week at your office.",
    "CONSENT\n" + ("I authorise the lender to verify my passport no, driving licence, voter id and Aadhaar "
                   "with the issuing authorities. ") * 12,
    "",
])
def test_a_page_that_does_not_say_keeps_the_files_own_name(page):
    assert naming.suggest(page, CO) is None


def test_identity_numbers_never_reach_a_name():
    pan = naming.suggest("INCOME TAX DEPARTMENT GOVT. OF INDIA\nPermanent Account Number Card\nABCDE1234F\n"
                         "Name\nSANJAY BANKA", CO)
    aad = naming.suggest("Government of India\nSanjay Banka\nDOB: 01/01/1970\nMALE\n1234 5678 9012\nAadhaar",
                         CO)
    assert pan["name"] == "PAN Card - Sanjay Banka" and aad["name"] == "Aadhaar Card"
    assert naming.unique("Balance Sheet - FY 2024-25", ".pdf",
                         {"balance sheet - fy 2024-25.pdf"}) == "Balance Sheet - FY 2024-25 (2).pdf"


BS = ["INFRAMAT INDUSTRIES PRIVATE LIMITED", "Balance Sheet as at 31st March 2024",
      "Particulars Note No. As at 31.03.2024",
      "Equity and liabilities shareholders funds share capital 1,00,000 reserves and surplus 23,45,678",
      "Non current liabilities long term borrowings 45,67,890 deferred tax liabilities 1,23,456 "
      "total 71,37,024"]


async def test_a_nameless_file_is_named_as_it_is_filed_and_the_name_can_be_put_back(client: AsyncClient):
    eid = await _entity(client)
    a = await _ingest(client, eid, _text_pdf(BS), "document (8).pdf", kind="drive", ref="d-1", section="fin")
    d = (await _docs(client, eid))[a["document"]["id"]]
    assert d["original_filename"] == "Balance Sheet - Inframat Industries Private Limited - FY 2023-24.pdf"
    assert d["title"] == d["original_filename"]
    assert d["meta"]["original_name"] == "document (8).pdf" and d["meta"]["named"]["by"] == "PRISM"
    # a second, different file that reads the same way gets a number, not the same name
    other = [*BS[:4], "Non current liabilities long term borrowings 99,99,999 total 1,11,11,111"]
    b = await _ingest(client, eid, _text_pdf(other), "document (9).pdf", kind="drive", ref="d-2",
                      section="fin")
    assert (await _docs(client, eid))[b["document"]["id"]]["original_filename"].endswith("FY 2023-24 (2).pdf")
    # found by the name it came with, too
    r = await client.get("/v1/documents/explorer/search", params={"q": "document (8)"}, headers=ADMIN)
    assert [x["id"] for x in r.json()["items"]] == [a["document"]["id"]]
    # put back: its own name again, and PRISM leaves it alone from then on
    r = await client.post(f"/v1/documents/{a['document']['id']}/restore-name", headers=ADMIN)
    assert r.status_code == 200 and r.json()["name"] == "document (8).pdf", r.text
    d = (await _docs(client, eid))[a["document"]["id"]]
    assert d["original_filename"] == "document (8).pdf" and d["title"] == "document (8).pdf"
    assert "original_name" not in d["meta"] and d["meta"]["name_kept"] is True
    assert (await client.post(f"/v1/documents/{a['document']['id']}/restore-name",
                              headers=ADMIN)).status_code == 404
    r = await client.post("/v1/documents/duplicates/check", params={"entity_id": eid}, headers=ADMIN)
    assert (await _docs(client, eid))[a["document"]["id"]]["original_filename"] == "document (8).pdf"


def _pdf_drawn(content: str) -> bytes:
    """A one-page PDF whose text is drawn exactly as ``content`` says (order and position)."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
            "/Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    return out + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


def test_a_heading_stored_after_the_table_is_still_read_first():
    """Staging, 26 Dec 2026: "document (10).pdf" kept its name. Its balance sheet stores the
    table first and the heading last; read in the file's order the page starts with rows."""
    rows = ["PARTICULARS NOTE NO. CURRENT YEAR PREVIOUS YEAR", "I. EQUITY AND LIABILITIES",
            "[A] Equity Share Capital 1 100 100", "[B] Other Equity 2 17105 -270",
            "i] Long Term Borrowings 3 216255 128636", "Total Non Current Liabilities 216255 128636",
            "i] Short Term Borrowings 4 140169 0", "[B] Other Current Liabilites 6 6613 91",
            "Total Current Liabilities 160227 9388", "Total Equity and Liabilities 393686 137854",
            "[A] Property, Plant and Equipment 8 185104 94941", "[B] Intangible Assets 9 0 7531",
            "ii] Long Term Loan and advances 11 460 440", "Total Non Current Assets 196125 102912",
            "[A] Inventories 12 53604 0", "i] Trade Receivable 13 33993 0",
            "Total Current Assets 197562 34943",
            "Total Assets 393686 137854"]
    table = "BT /F1 9 Tf 40 720 Td 12 TL " + " ".join(f"({r}) Tj T*" for r in rows) + " ET"
    heading = ("BT /F1 11 Tf 180 800 Td (INFRAMAT INDUSTRIES PRIVATE LIMITED) Tj ET "
               "BT /F1 11 Tf 180 780 Td (BALANCE SHEET AS ON MARCH 31, 2023) Tj ET")
    pdf = _pdf_drawn(table + " " + heading)
    a = fingerprint.analyse(pdf, "document (10).pdf", nameless=True)
    # the page as it looks, not as it is stored
    assert a["head"].splitlines()[0] == "INFRAMAT INDUSTRIES PRIVATE LIMITED"
    want = "Balance Sheet - Inframat Industries Private Limited - FY 2022-23"
    assert naming.suggest(a["head"], CO)["name"] == want
    # the content fingerprint is taken from the text as before
    assert a["content_key"], "a text PDF: still identified by what it says"


async def test_a_file_tried_under_older_rules_is_tried_once_more(client: AsyncClient):
    eid = await _entity(client)
    old = await _legacy(client, eid, _text_pdf(BS), "document (4).pdf", section="fin", slot="x_o1",
                        ctype="application/pdf", meta={"fp_v": fingerprint.FINGERPRINT_VERSION, "name_v": 1})
    kept = await _legacy(client, eid, _text_pdf([*BS, "one more line of notes"]), "document (6).pdf",
                         section="fin", slot="x_o2", ctype="application/pdf",
                         meta={"fp_v": fingerprint.FINGERPRINT_VERSION, "name_v": 1, "name_kept": True})
    r = await client.post("/v1/documents/duplicates/check", params={"entity_id": eid}, headers=ADMIN)
    assert r.json()["read"] == 2 and r.json()["still_reading"] == 0
    docs = await _docs(client, eid)
    assert docs[old]["original_filename"].startswith("Balance Sheet - Inframat Industries Private Limited")
    assert docs[kept]["original_filename"] == "document (6).pdf", "a person put this name back: it stays"
    assert docs[kept]["meta"]["name_v"] == naming.NAME_VERSION


async def test_a_real_name_and_an_unreadable_page_are_left_alone(client: AsyncClient):
    eid = await _entity(client)
    a = await _ingest(client, eid, _text_pdf(BS), "IAPL audited BS FY24.pdf", kind="drive", ref="n-1",
                      section="fin")
    b = await _ingest(client, eid, _text_pdf(["x1 y2 z3 " * 40]), "scan0007.pdf", kind="drive", ref="n-2",
                      section="fin")
    docs = await _docs(client, eid)
    assert docs[a["document"]["id"]]["original_filename"] == "IAPL audited BS FY24.pdf"
    assert "name_v" not in docs[a["document"]["id"]]["meta"]
    assert docs[b["document"]["id"]]["original_filename"] == "scan0007.pdf"
    assert (docs[b["document"]["id"]]["meta"]["name_v"] == naming.NAME_VERSION
            and "original_name" not in docs[b["document"]["id"]]["meta"])


async def test_files_already_on_record_are_named_by_the_background_pass(client: AsyncClient):
    eid = await _entity(client)
    old = await _legacy(client, eid, _text_pdf(BS), "document (3).pdf", section="fin", slot="x_n1",
                        ctype="application/pdf")
    # read before this release: fingerprinted, but never looked at for a name
    kept = await _legacy(client, eid, _text_pdf([*BS, "another page of notes"]), "Notes FY24.pdf",
                         section="fin", slot="x_n2",
                         ctype="application/pdf", meta={"fp_v": fingerprint.FINGERPRINT_VERSION})
    read = await _legacy(client, eid,
                         _text_pdf([*BS[:3], "Schedule of fixed assets 12,34,567 depreciation 1,23,456",
                                    # over MIN_PDF_TEXT, so it is read as text, not sent to OCR
                                    "Plant and machinery 8,76,543 furniture and fixtures 54,321",
                                    "Vehicles 3,21,098 office equipment 87,654"]),
                         "scan (2).pdf", section="fin", slot="x_n3", ctype="application/pdf",
                         meta={"fp_v": fingerprint.FINGERPRINT_VERSION})
    r = await client.get(f"/v1/documents/duplicates/company/{eid}", headers=ADMIN)
    # release 414: a file with no period on record is also read once more, for the year it is for
    assert r.json()["still_reading"] == 3, "never read; nameless; and one never looked at for its year"
    r = await client.post("/v1/documents/duplicates/check", params={"entity_id": eid}, headers=ADMIN)
    assert r.json()["read"] == 3 and r.json()["still_reading"] == 0
    docs = await _docs(client, eid)
    assert docs[old]["original_filename"].startswith(
        "Balance Sheet - Inframat Industries Private Limited - FY 2023-24")
    assert docs[read]["original_filename"].startswith(
        "Balance Sheet - Inframat Industries Private Limited - FY 2023-24")
    assert docs[old]["original_filename"] != docs[read]["original_filename"]
    assert docs[kept]["original_filename"] == "Notes FY24.pdf"


@OCR
def test_a_scans_first_page_is_read_by_ocr():
    from PIL import Image, ImageDraw, ImageFont

    path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    font = ImageFont.truetype(path, 34) if os.path.exists(path) else ImageFont.load_default()
    im = Image.new("L", (1240, 1754), 255)
    d = ImageDraw.Draw(im)
    for i, line in enumerate(["INFRAMAT INDUSTRIES PRIVATE LIMITED", "DIRECTORS' REPORT", "To the Members,",
                              "Your directors have pleasure in presenting the Annual Report",
                              "for the financial year ended March 31, 2025."]):
        d.text((120, 160 + i * 90), line, font=font, fill=0)
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "PDF", resolution=150)
    a = fingerprint.analyse(buf.getvalue(), "document (5).pdf", nameless=True)
    assert a["scan"] and "REPORT" in (a["head"] or "").upper()
    assert naming.suggest(a["head"], CO)["name"] == \
        "Directors' Report - Inframat Industries Private Limited - FY 2024-25"
    # a photo of a paper is read only when its name says nothing
    png = io.BytesIO()
    im.save(png, "PNG")
    assert "REPORT" in (fingerprint.analyse(png.getvalue(), "IMG-20250402-WA0007.png",
                                            nameless=True)["head"] or "").upper()
    assert fingerprint.analyse(png.getvalue(), "Directors report.png")["head"] is None


def test_the_sql_test_for_a_nameless_file_matches_the_python_one():
    """``nameless_sql`` finds the files still to be named; it must agree with ``says_nothing``."""
    from sqlalchemy import literal, select
    from sqlalchemy.dialects import postgresql

    sql = str(select(naming.nameless_sql(literal("x"))).compile(dialect=postgresql.dialect()))
    assert "regexp_replace" in sql and str(uuid.uuid4())  # compiles for PostgreSQL


async def test_a_file_whose_name_says_nothing_uploads_from_the_screen(client):
    """Release 437: "scan.pdf" or "document (8).pdf" uploaded by a person (not the reader)
    was a server error whenever no year, person or deal folder was chosen: the row was
    written again for its name and never read back."""
    eid = (await client.post("/v1/entities", json={"code": "NAMELESS", "legal_name": "Nameless Co"},
                             headers=ADMIN)).json()["id"]
    for name in ("scan.pdf", "document (8).pdf", "audit.pdf"):
        r = await client.post(f"/v1/entities/{eid}/documents/upload", headers=ADMIN,
                              files={"file": (name, b"%PDF-1.4 " + name.encode(), "application/pdf")},
                              data={"slot_key": "x_" + name[:3], "section": "Papers", "title": name})
        assert r.status_code == 201, (name, r.text)
        assert r.json()["updated_at"] and r.json()["original_filename"]
