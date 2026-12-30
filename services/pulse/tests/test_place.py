"""Release 390: found documents go onto their checklist rows, and a document whose name
says nothing is placed by what it says."""

from __future__ import annotations

import io
import pathlib
import re
import zipfile
from typing import Any

import pytest

from app.docs.classify import ROWS, placement
from app.docs.content import place_by_content, text_of
from app.docs.place import place_fields, place_found

ROOT = pathlib.Path(__file__).resolve().parents[3]


def test_the_row_keys_are_the_screens_and_the_registers():
    ts = (ROOT / "services/atlas/ui/src/services/documentsService.ts").read_text()
    block = ts[ts.index("export const REQ_DOCS"):ts.index("];", ts.index("export const REQ_DOCS"))]
    screen = {}
    for sec, body in re.findall(r"\{ k: '([a-z_]+)', t: '[^']*', d: \[(.*?)\] \}", block, flags=re.S):
        screen[sec] = set(re.findall(r"k: '([a-z0-9_]+)'", body))
    screen = {k: v for k, v in screen.items() if v}
    mine = {sec: {r for r, _ in rows} for sec, rows in ROWS.items()}
    assert mine == screen
    reg = (ROOT / "services/register/app/repositories/ingest.py").read_text()
    regrows = dict(re.findall(r'"([a-z_]+)": \{([^}]*)\}',
                              reg[reg.index("READER_ROWS"):reg.index("def reader_slot")]))
    assert {k: set(re.findall(r'"([a-z0-9_]+)"', v)) for k, v in regrows.items()} == screen


def test_the_new_folder_codes_are_the_registers():
    """Release 414: the readers' copy of the new folders against the structure the Register
    generates for the screens (folderTemplate.ts)."""
    import json

    from app.docs import folders

    ts = (ROOT / "services/atlas/ui/src/services/folderTemplate.ts").read_text(encoding="utf-8")
    tpl = json.loads(ts[ts.index("{"):ts.rindex("}") + 1])
    seen: dict[str, list[str]] = {}

    def walk(items):
        for it in items:
            if "code" in it:
                seen[it["code"]] = [r["k"] for r in it.get("rows", [])]
            walk(it.get("children", []))
            walk(it.get("products", []))

    walk(tpl["tops"])
    assert {k: v[1] for k, v in folders.LEAVES.items()} == seen
    # the older codes are still the readers' own, and each maps to one of the new folders
    assert set(tpl["old"]) == {*ROWS, "corr", "meet"}
    assert set(tpl["old"].values()) <= set(seen)
    # every row the readers know is on exactly one new folder
    rows = [r for v in seen.values() for r in v]
    assert sorted(rows) == sorted({r for rs in ROWS.values() for r, _ in rs})


def test_a_person_can_move_a_placed_file_to_a_new_folder_and_prism_learns_it():
    from app.docs.place import learn

    lessons: dict[str, Any] = {}
    assert learn(lessons, "Probe42 report Acme.pdf", "in_probe", None, by="a@evam.in")
    assert next(iter(lessons.values()))["section"] == "in_probe"
    assert learn({}, "x report.pdf", "not_a_folder", None, by="a@evam.in") is None


NEW = ["Acme Steels", "Customer Provided Info"]
REC, DATA = [*NEW, "Company Record"], [*NEW, "Business Data"]
OPS25 = [*DATA, "FY25", "Operational Data"]
DEBT26 = [*DATA, "FY26", "Debt Profile & Sanction Letters"]
LEND = ["Evam Workings", "FY27", "Lending – Nov 2026"]
SYN = ["Evam Workings", "FY27", "Syndication – Nov 2026"]
AM = ["Evam Workings", "FY27", "Asset Monetisation – Dec 2026"]


@pytest.mark.parametrize("name,folders,want", [
    # Drive folders laid out in the new structure (release 414)
    ("PAN.pdf", [*REC, "Borrower KYC"], ("kyc_borrower", "pan")),
    ("PAN.pdf", [*REC, "Guarantor KYC"], ("kyc_guarantor", None)),
    ("Aadhaar.pdf", [*REC, "Promoter KYC", "Ajay K Talwar"], ("kyc_promoter", "dirkyc")),
    ("Deck.pdf", [*REC, "Business Profile"], ("biz_profile", "profile")),
    ("Lender wise.xlsx", [*DEBT26, "Debt Profile"], ("debt_profile", None)),
    ("SBI.pdf", [*DEBT26, "Sanction Letters"], ("debt_sanction", "sanc")),
    ("April.pdf", [*DATA, "2025-26", "Operational Data", "GST Statements"], ("op_gst", "gstr")),
    ("Top 10.xlsx", [*OPS25, "Supplier & Customer Data"], ("op_supcust", "cust")),
    ("Orders.xlsx", [*OPS25, "Order Book"], ("op_orders", "orders")),
    # a level of the structure names no folder: the file's own name decides (here: nothing)
    ("scan1.pdf", OPS25, (None, None)),
    ("Acme.pdf", ["Evam Intelligence", "Probe"], ("in_probe", None)),
    ("bsa.pdf", ["Evam Intelligence", "ScoreMe"], ("in_scoreme", None)),
    ("HDFC offer.pdf", ["Evam Intelligence", "Lender & market inputs"], ("in_lender", None)),
    ("Valuation.pdf", ["Evam Intelligence", "Other independent reports"], ("in_other", None)),
    # the same folder name under different deals
    ("spreads.xlsx", [*LEND, "Analyst Workings"], ("work", "spreads")),
    ("sizing.xlsx", [*SYN, "Analyst Workings"], ("syn_work", None)),
    ("signed.pdf", [*SYN, "NDA & Mandate"], ("syn_nda", "mand")),
    ("signed.pdf", [*AM, "NDA & Mandate"], ("am_nda", None)),
    ("Sanction.pdf", [*LEND, "Final Sanction Letter & CAM & Spreads"], ("lend_final", "fsanc")),
    ("x.pdf", [*AM, "NBOs"], ("am_nbo", None)),
    ("x.pdf", [*AM, "Binding Offers"], ("am_binding", None)),
    # folders the older rules already read stay on their older codes (the Register maps them)
    ("Audited BS.pdf", [*DATA, "FY26", "Financial Statements"], ("fin", "af3")),
    ("HDFC Apr.pdf", [*OPS25, "Bank Statements"], ("bank", "bs12")),
    ("Mar-25.pdf", [*OPS25, "Stock Statements"], ("monitor", "stock")),
])
def test_drive_folders_laid_out_in_the_new_structure(name, folders, want):
    assert placement(name, folders) == want


def test_the_teams_folders_say_the_year_and_the_person():
    from app.docs.classify import folder_hints

    assert folder_hints(["Business Data", "FY26", "Financial Statements"]) == {"fy": "FY26"}
    assert folder_hints(["Business Data", "FY 2025-26", "Operational Data"]) == {"fy": "FY26"}
    assert folder_hints(["Business Data", "2024-25"]) == {"fy": "FY25"}
    assert folder_hints(["Business Data", "2024-27"]) == {}, "not a financial year"
    assert folder_hints(["Company Record", "Promoter KYC", "ajay k talwar"]) == {"person": "Ajay K Talwar"}
    # a folder of papers under Promoter KYC is not a person
    assert folder_hints(["Company Record", "Promoter KYC", "KYC docs"]) == {}
    assert folder_hints(["Company Record", "Promoter KYC", "ITR 2024"]) == {}
    assert folder_hints(["Bank Statements"]) == {}


async def test_a_found_file_carries_its_year_and_person_folder_to_the_register():
    path = "Customers/Acme/Business Data/FY25/Financial Statements/BS.pdf"
    fields = {"section": "fin", "meta": {"path": path}}
    out = await place_fields(fields, b"x", "BS.pdf", "application/pdf", None)
    assert out["meta"]["fy"] == "FY25" and out["row"] == "af3"
    fields = {"section": "kyc_promoter",
              "meta": {"path": "Customers/Acme/Company Record/Promoter KYC/Sandhya Chhabra/PAN.pdf"}}
    out = await place_fields(fields, b"x", "PAN.pdf", "application/pdf", None)
    assert out["meta"]["person"] == "Sandhya Chhabra" and out["row"] == "dirkyc"


async def test_reading_a_document_can_choose_a_new_folder_but_never_prisms_own():
    from app.docs.content import PROMPT

    assert "in_probe: Evam Intelligence › Probe" in PROMPT and "am_nbo" in PROMPT
    assert "cipher_cam" not in PROMPT and "in_vox:" not in PROMPT

    class Says:
        provider = "sarvam"

        def __init__(self, ans):
            self.ans = ans

        async def ask_json(self, *a, **k):
            return self.ans

    text = "MASTER DATA REPORT\nCompany charges and directors as per MCA records for Acme Steels"
    async def read(**ans):
        return await place_by_content(Says({"confidence": 0.9, **ans}), "scan.pdf", [], text)

    got = await read(section="in_probe", row=None, what="x")
    assert got and got["section"] == "in_probe" and got["row"] is None
    got = await read(section="op_bank", row="bs12")
    assert got and (got["section"], got["row"]) == ("op_bank", "bs12")
    # a row of another folder is dropped; PRISM's own shelves and made-up folders are refused
    got = await read(section="op_bank", row="sanc")
    assert got and got["row"] is None
    for bad in ("cipher_cam", "in_vox", "somewhere"):
        assert await read(section=bad) is None
    # the older codes are still answers
    got = await read(section="bank", row="bs12")
    assert got and got["section"] == "bank"


@pytest.mark.parametrize("name,folders,want", [
    ("Stock_AsOf_20251231.xlsx", ["Stock Statement"], ("monitor", "stock")),
    ("Mar-25.pdf", ["Stock Statements"], ("monitor", "stock")),
    ("HDFC statement Apr-Sep.pdf", [], ("bank", "bs12")),
    ("Sanction letter SBI.pdf", [], ("bank", "sanc")),
    ("Evam sanction letter.pdf", [], ("sanc_disb", "fsanc")),
    ("Audited FY25.pdf", [], ("fin", "af3")),
    ("GSTR-3B Mar.pdf", [], ("fin", "gstr")),
    ("CMA data FY26.xlsx", [], ("fin", "cma")),
    ("GST certificate.pdf", [], ("kyc", "gst")),
    ("PAN card.pdf", ["KYC"], ("kyc", "pan")),
    ("Director KYC Aadhaar.pdf", [], ("prom", "dirkyc")),
    ("Networth Certificate_Self.pdf", [], ("prom", "pnw")),
    ("0927_Aadhya_LOA.pdf", ["LOA"], ("ops", "orders")),
    ("Bhunaksha Kh-379.pdf", ["Land", "Property paper"], ("proj", "land")),
    ("PPA signed.pdf", [], ("proj", "ppa")),
    ("Mandate letter.pdf", [], ("deal", "mand")),
    ("Term sheet v3.docx", [], ("deal", "ts")),
    ("Disbursement request.pdf", [], ("sanc_disb", "disb")),
    ("Minutes of meeting 3 Dec.pdf", [], ("meet", None)),
    ("scan_0001.pdf", [], (None, None)),
])
def test_the_name_and_folders_choose_the_folder_and_row(name, folders, want):
    assert placement(name, folders) == want


def _docx(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", f'<w:document><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p>'
                                        f'<w:p><w:r><w:t>Dear Sir</w:t></w:r></w:p></w:body></w:document>')
    return buf.getvalue()


def _xlsx(sheets: list[str], cells: list[str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", "<workbook><sheets>" + "".join(
            f'<sheet name="{s}" sheetId="{i}"/>' for i, s in enumerate(sheets, 1)) + "</sheets></workbook>")
        z.writestr("xl/sharedStrings.xml",
                   "<sst>" + "".join(f"<si><t>{c}</t></si>" for c in cells) + "</sst>")
    return buf.getvalue()


def _pdf(lines: list[str]) -> bytes:
    """A one-page PDF with real text (Helvetica), built by hand."""
    ops = "BT /F1 12 Tf 72 720 Td " + " ".join(f"({ln}) Tj 0 -16 Td" for ln in lines) + " ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            "/Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(ops)} >>\nstream\n{ops}\nendstream",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out = b"%PDF-1.4\n"
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offs).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


def test_the_text_of_pdf_word_and_excel_files():
    assert "STATEMENT OF ACCOUNT" in text_of(_pdf(["STATEMENT OF ACCOUNT", "HDFC Bank Ltd"]), "scan_0001.pdf")
    assert text_of(_docx("SANCTION LETTER"), "Document (3).docx").startswith("SANCTION LETTER")
    t = text_of(_xlsx(["Stock", "DP working"], ["Raw material", "Finished goods"]), "Book1.xlsx")
    assert "Sheets: Stock, DP working" in t and "Finished goods" in t
    assert text_of(b"\xff\xd8 not text", "IMG_2231.jpg") == ""
    assert text_of(b"%PDF-1.4 broken", "x.pdf") == ""


class FakeModel:
    provider = "sarvam"

    def __init__(self, answer: dict[str, Any] | Exception) -> None:
        self.answer = answer
        self.asked: list[str] = []

    async def ask_json(self, system: str, content: str, *, key: str,
                       max_tokens: int = 1024) -> dict[str, Any]:
        self.asked.append(content)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.mark.asyncio
async def test_the_model_places_by_content_only_from_the_lists_and_above_the_bar():
    text = "STATEMENT OF ACCOUNT\nHDFC Bank Ltd\nAccount 5010…"
    got = await place_by_content(FakeModel({"section": "bank", "row": "bs12", "confidence": 0.9,
                                            "what": "HDFC bank statement"}), "scan_0001.pdf", [], text)
    assert got["section"] == "bank" and got["row"] == "bs12" and got["how"].startswith("read the document")
    # a row from another folder is dropped; an unknown folder or low confidence is no answer
    got = await place_by_content(FakeModel({"section": "bank", "row": "stock", "confidence": 0.9}),
                                 "x.pdf", [], text)
    assert got["row"] is None
    assert await place_by_content(FakeModel({"section": "misc", "confidence": 0.99}),
                                  "x.pdf", [], text) is None
    assert await place_by_content(FakeModel({"section": "bank", "confidence": 0.4}),
                                  "x.pdf", [], text) is None
    assert await place_by_content(FakeModel({"section": "bank", "confidence": 0.9}), "x.pdf", [], "") is None


@pytest.mark.asyncio
async def test_without_a_model_only_the_documents_title_is_read():
    from app.mail.extract import EngineUnavailableError

    got = await place_by_content(FakeModel(EngineUnavailableError("no key")), "scan.pdf", [],
                                 "SANCTION LETTER\nRef 123\n"
                                 "We are pleased to sanction a stock statement facility")
    assert got == {"section": "bank", "row": "sanc", "how": "the document's title", "what": "sanction letter"}

    class Stub:
        provider = "stub"
    assert await place_by_content(Stub(), "scan.pdf", [], "Dear Sir, please find enclosed") is None


@pytest.mark.asyncio
async def test_new_documents_get_their_row_and_the_unnamed_ones_are_read():
    model = FakeModel({"section": "monitor", "row": "stock", "confidence": 0.85, "what": "stock statement"})
    f = await place_fields({"kind": "email", "section": "bank", "meta": {}}, b"", "HDFC statement.pdf", "",
                           model)
    assert f["row"] == "bs12" and not model.asked, "the name decides: the model is not asked"
    assert f["meta"]["placed"] == "name", "placed: on file, not in review"
    f = await place_fields({"kind": "drive", "section": None, "meta": {"path": "PD/Own Book/Pulze/Misc",
                                                                        "team_folder": True}},
                           _pdf(["Stock statement as on 31 Mar 2026"]), "scan_0001.pdf", "application/pdf",
                           model)
    assert (f["section"], f["row"]) == ("monitor", "stock")
    assert f["meta"]["placed_by"].startswith("read the document") and f["meta"]["placed"] == "content"
    # a scan with no text: nothing places it. From the team's own Drive it is still on file
    # (lands in "From Drive"); from mail it waits for a person
    f = await place_fields({"kind": "drive", "section": None, "meta": {"team_folder": True}},
                           b"\xff\xd8", "IMG_1.jpg", "image/jpeg", model)
    assert f.get("section") is None and "placed" not in f["meta"] and f["meta"]["team_folder"] is True
    f = await place_fields({"kind": "email", "section": None, "meta": {}}, b"\xff\xd8", "IMG_1.jpg",
                           "image/jpeg", model)
    assert f.get("section") is None and "placed" not in f["meta"] and not f["meta"].get("team_folder")
    # inside a zip: the zip's name speaks for a file whose name says nothing
    f = await place_fields({"kind": "email", "section": "monitor",
                            "meta": {"from_zip": "Stock Statements.zip", "path_in_zip": "Mar-25.pdf"}},
                           b"", "Mar-25.pdf", "", model)
    assert f["row"] == "stock"


@pytest.mark.asyncio
async def test_documents_filed_before_go_onto_rows_and_the_unsorted_are_read_once():
    items = [
        {"id": "d1", "name": "HDFC statement Apr-Sep.pdf", "section": "bank", "row": None, "kind": "email",
         "company": ["Pulze Batteries"]},
        {"id": "d2", "name": "scan_0001.pdf", "section": "From email", "row": None, "kind": "email",
         "company": ["Pulze Batteries"]},
        {"id": "d3", "name": "Stock statement Mar.pdf", "section": "monitor", "row": "stock", "kind": "drive",
         "path": "PD/Own Book/Pulze/Stock", "company": ["Pulze Batteries"]},
        {"id": "d4", "name": "IMG_2231.jpg", "section": "From email", "row": None, "kind": "email",
         "company": []},
        {"id": "d5", "name": "Audited FY25.pdf", "section": "kyc", "row": None, "kind": "email",
         "company": []},
        {"id": "p1", "name": "Bank statement.pdf", "section": "bank", "row": None, "kind": None,
         "company": []},
    ]
    files = {"d2": _pdf(["SANCTION LETTER", "Ref SBI/2026"]), "d4": b"\xff\xd8",
             "d1": _pdf(["HDFC BANK", "Statement period: 01/04/2025 to 30/09/2025"])}
    moved: list[dict[str, Any]] = []

    async def found(tenant, after):
        return {"items": items, "next": None}

    async def content(tenant, doc_id):
        return files[doc_id]

    async def move(tenant, moves):
        moved.extend(moves)
        return {"moved": len(moves)}

    model = FakeModel({"section": "bank", "row": "sanc", "confidence": 0.8})
    memo: dict[str, Any] = {}
    stats = await place_found("EVAM", found, content, move, model, memo=memo)
    assert {m["id"]: m.get("period") for m in moved}["d1"] == {"from": "2025-04", "to": "2025-09"}, \
        "a bank statement's months are read off it"
    got = {m["id"]: (m["section"], m["row"], m["placed"]) for m in moved}
    assert got == {"d1": ("bank", "bs12", "its name and folders"),    # onto its row, on file
                   "d2": ("bank", "sanc", "read the document"),       # read: a sanction letter
                   "d3": ("monitor", "stock", "its name and folders"),  # already on its row: now on file
                   # a folder a person (or the re-sort) chose is not overruled by the name
                   "d5": ("kyc", None, "its name and folders")}
    assert "p1" not in got, "a person's upload is never moved"
    assert "d4" not in got, "a scan nothing places stays for review"
    assert stats["read"] == 3 and len(model.asked) == 1 and stats["periods"] == 2
    assert {m["id"]: m.get("period") for m in moved}["d5"] == {"from": "2024-04", "to": "2025-03"}
    assert memo["d2"] == ["bank", "sanc"] and memo["d4"] is None
    assert memo["p:d1"] == {"from": "2025-04", "to": "2025-09"}
    moved.clear()
    again = await place_found("EVAM", found, content, move, model, memo=memo)
    assert again["read"] == 0 and len(model.asked) == 1, "each document is read once"


@pytest.mark.asyncio
async def test_an_unsorted_file_is_placed_by_its_name_then_its_first_page_then_the_model():
    """Release 416. Only a file that neither its name, nor what its first page is, nor the
    model's reading can place stays in "To be sorted" — and a scan is read too, from the
    Register's OCR of its first page."""
    def item(doc_id, name):
        return {"id": doc_id, "name": name, "section": "From Drive", "row": None, "kind": "drive",
                "company": []}

    items = [item("n1", "Sanction Letter - Yes Bank.pdf"),      # the name PRISM gave it says it
             item("r1", "scan_0007.pdf"),                       # its first page is a bank statement
             item("m1", "IMG_2231.jpg"),                        # a photo: the model reads the OCR
             item("m2", "scan_0009.pdf"),                       # has its own words: the model reads those
             item("u1", "IMG_0001.jpg")]                        # says nothing anywhere
    files = {"m1": b"\xff\xd8", "u1": b"\xff\xd8", "r1": b"\xff\xd8",
             "m2": _pdf(["VALUATION OF PLANT AND MACHINERY", "prepared for the lenders"])}
    pages = {"r1": {"head": "STATEMENT OF ACCOUNT", "place": {"section": "op_bank", "row": "bs12",
                                                               "kind": "Bank Statement"}},
             "m1": {"head": "Probe42 company report master data and charges", "place": None},
             "m2": {"head": "VALUATION OF PLANT AND MACHINERY", "place": None},
             "u1": {"head": "", "place": None}}
    moved: list[dict[str, Any]] = []
    asked: list[str] = []

    async def found(tenant, after):
        return {"items": items, "next": None}

    async def content(tenant, doc_id):
        return files[doc_id]

    async def head(tenant, doc_id):
        return pages[doc_id]

    async def move(tenant, moves):
        moved.extend(moves)
        return {"moved": len(moves)}

    class Model:
        provider = "sarvam"

        async def ask_json(self, prompt, ask, **k):
            asked.append(ask)
            if "Probe42" in ask:
                return {"section": "in_probe", "row": None, "confidence": 0.9}
            if "VALUATION" in ask:
                return {"section": "in_other", "row": None, "confidence": 0.8}
            return {"section": None, "confidence": 0.1}

    memo: dict[str, Any] = {}
    stats = await place_found("EVAM", found, content, move, Model(), memo=memo, head=head)
    got = {m["id"]: (m["section"], m["row"], m["placed"]) for m in moved}
    assert got["n1"] == ("bank", "sanc", "its name and folders")
    assert got["r1"] == ("op_bank", "bs12", "its first page (Bank Statement)")
    assert got["m1"] == ("in_probe", None, "read the document")
    assert got["m2"] == ("in_other", None, "read the document")
    assert "u1" not in got and stats["kept"] == 1, "nothing says what it is: it waits for a person"
    # the model was asked only where the name and the first page's kind did not say,
    # and never about a file with no words at all
    assert len(asked) == 2 and not any("STATEMENT OF ACCOUNT" in a for a in asked)

    # a Register that cannot be asked (an older one): the file's own words are still read
    async def no_head(tenant, doc_id):
        raise RuntimeError("404")

    moved.clear()
    await place_found("EVAM", found, content, move, Model(), memo={}, head=no_head)
    assert {m["id"] for m in moved} == {"n1", "m2"}


@pytest.mark.parametrize("text,row,want", [
    ("Audited FY25.pdf", "af3", ("2024-04", "2025-03")),
    ("FY 2024-25 Balance sheet", None, ("2024-04", "2025-03")),
    ("ITR AY 2025-26", "itr", ("2024-04", "2025-03")),
    ("Financials 2023-24", "af3", ("2023-04", "2024-03")),
    ("Balance Sheet as at 31st March 2025", "af3", ("2024-04", "2025-03")),
    ("for the year ended 31st March 2025", None, ("2024-04", "2025-03")),
    ("HDFC statement Apr-Sep 2025.pdf", None, ("2025-04", "2025-09")),
    ("Statement 01/04/2025 to 30/09/2025", None, ("2025-04", "2025-09")),
    ("From 01-Apr-2025 To 30-Sep-2025", None, ("2025-04", "2025-09")),
    ("Apr 25 - Sep 25", None, ("2025-04", "2025-09")),
    ("Nov 2025 to Feb 2026", None, ("2025-11", "2026-02")),
    ("Mar-25.pdf", None, ("2025-03", "2025-03")),
    ("GSTR-3B March 2025", None, ("2025-03", "2025-03")),
    ("Stock_AsOf_20251231.xlsx", None, ("2025-12", "2025-12")),
    ("scan_0001", None, None),
    ("Report 2024-25", "bs12", None),
])
def test_the_months_a_document_covers(text, row, want):
    from app.docs.period import period_of
    got = period_of(text, row=row)
    assert (got and (got["from"], got["to"])) == want or (got is None and want is None)


def test_a_name_signature_leaves_out_dates_numbers_and_noise():
    from app.docs.place import name_signature
    assert (name_signature("Stock_AsOf_20251231 (2).xlsx") == name_signature("Stock AsOf 20260131.xlsx")
            == "stock")
    assert name_signature("Drawing Power Mar-26 FINAL.pdf") == "drawing power"
    assert name_signature("scan_0012.pdf") is None and name_signature("Document (3).pdf") is None


@pytest.mark.asyncio
async def test_a_persons_move_is_learnt_and_used_for_the_next_file():
    from app.docs.place import learn
    lessons: dict[str, Any] = {}
    assert learn(lessons, "QIS Mar-26.pdf", "monitor", "stock", by="prateek@evamfinance.com") == "qis"
    assert learn(lessons, "scan_0001.pdf", "bank", None, by="x") is None, (
        "a name that says nothing teaches nothing")
    f = await place_fields({"kind": "email", "section": "fin", "meta": {}}, b"", "QIS Jun-26.pdf", "", None,
                           lessons=lessons)
    assert (f["section"], f["row"]) == ("monitor", "stock")
    assert f["meta"]["placed"] == "lesson" and "prateek@evamfinance.com" in f["meta"]["placed_by"]
    assert f["meta"]["period"] == {"from": "2026-06", "to": "2026-06"}


@pytest.mark.asyncio
async def test_new_documents_carry_their_period_from_the_name_or_their_words():
    f = await place_fields({"kind": "email", "section": "bank", "meta": {}}, b"",
                           "SBI statement Apr-Sep 2025.pdf", "", None)
    assert f["meta"]["period"] == {"from": "2025-04", "to": "2025-09"}
    f = await place_fields({"kind": "email", "section": "bank", "meta": {}},
                           _pdf(["Account Statement", "Period: 01-Oct-2025 to 31-Mar-2026"]), "Statement.pdf",
                           "application/pdf", None)
    assert f["row"] == "bs12" and f["meta"]["period"] == {"from": "2025-10", "to": "2026-03"}


# --------------------------------------------------------------------------- release 424
# From the Srichakra Polyplast and Inframat files downloaded from staging (Dec 2026).
SRI = ["Srichakra Polyplast", "Srichakra Polyplast (India) Pvt. Ltd."]


@pytest.mark.parametrize("name,company,want", [
    # a cancelled cheque: the company's own is its bank proof, another party's is a supplier's
    ("Srichakra Cancelled Cheque.pdf", SRI, ("kyc_borrower", None)),
    ("Cancelled_cheque_IAPL.PDF", ["Inframat Alloys Private Limited"], ("kyc_borrower", None)),
    ("Cancelled cheque.pdf", SRI, ("kyc_borrower", None)),
    ("BIOCRUXINDIA-CANCELCHEQUE_20261010034847.163_X.jpeg", SRI, ("op_supcust", None)),
    ("BuoyancyCancelledcheque-ICICI_20261010034307.642_X.pdf", SRI, ("op_supcust", None)),
    ("NPSCancelCheque_20261010034802.701_X.jpeg", SRI, ("op_supcust", None)),
    ("Poddar Cancelled chq or account details .png", SRI, ("op_supcust", None)),
    ("Poddar Cancelled chq.png", None, ("kyc_borrower", None)),   # no company known: as before
    # ratings and reports others made
    ("Srichakra_polyplast_Credit_Rating.pdf", SRI, ("in_other", None)),
    ("Care Rating_SRC_Ecotex_(India)_Private_Limited.pdf", SRI, ("in_other", None)),
    ("inframat rating.pdf", None, ("in_other", None)),
    ("5.D&B Report_March 2025.pdf", SRI, ("in_other", None)),
    ("7dc90eda-f4a8-4c20-b357-a0d0ad238294_LegalReport.xlsx", SRI, ("in_other", None)),
    # the company's debt papers
    ("ICICI Balance Confirmation Mar26.pdf", SRI, ("debt_profile", "soa")),
    ("Northern ARC Dec25 18Cr Bal Confirmation.pdf", SRI, ("debt_profile", "soa")),
    ("11.DCCO Extension Letter from UBI.pdf", SRI, ("debt_sanction", "sanc")),
    ("TL 12 cr Stmt for fy26 for BC SCPPIPL CSB BAnk.pdf", SRI, ("bank", "soa")),
    ("HDFC GECL 451985727 - SOA.pdf", SRI, ("bank", "soa")),
    # bank statements, however they are abbreviated
    ("HDFC Bank Stmt 01Apr26 to 19Aug2026.pdf", SRI, ("bank", "bs12")),
    ("CSB CC INR 01Apr2025 to 31Mar2026.pdf", SRI, ("bank", "bs12")),
    ("EEFC USD ICICI Apr25 to Mar26.pdf", SRI, ("bank", "bs12")),
    ("Current Ac No 56 - Apr_25 to Sep_25.pdf", SRI, ("bank", "bs12")),
    ("009 CC stmt for FY26 for BC SCPPIPL csb bank.pdf", SRI, ("bank", "bs12")),
    # identity papers, as people spell them
    ("YRS Adhaar Card.pdf", SRI, ("prom", "dirkyc")),
    ("PVR PAN Adhaar.pdf", SRI, ("prom", "dirkyc")),
    ("Pancard - SRC.pdf", SRI, ("kyc", "pan")),
    ("SCPPIPL PAN CARD NEW.pdf", SRI, ("kyc", "pan")),            # initials: the page decides
    ("PAN-Srichakra Reclamations Revised 08082025.pdf", SRI, ("kyc", "pan")),
    ("pancard - Rajasekhar.pdf", SRI, ("prom", "dirkyc")),        # a person's name: that person's
    ("Pancard - Srinivas Chakravarthy.jpg", SRI, ("prom", "dirkyc")),
    ("Pancard - Srinivas Chakravarthy.jpg", None, ("kyc", "pan")),  # no company known: as before
    ("Acct_Statement_XXXXXXXX5554_03062026 62005059.pdf", SRI, ("bank", "bs12")),
    ("OFAC declaration (1).docx", SRI, ("kyc", None)),
    ("SHP-26-06-2026.pdf", SRI, ("kyc", "shp")),
    ("Share Holders Pattern.pdf", SRI, ("kyc", "shp")),
    ("TAN- srichakra Reclamations..pdf", SRI, ("kyc_borrower", None)),
    ("Srichakra Godrej BR on Letterhead.pdf", SRI, ("kyc_borrower", None)),
    ("Factory permission approval document.pdf", None, ("kyc_borrower", None)),
    # what we asked the customer for
    ("Documents Asked.docx", SRI, ("cust_corr", None)),
    ("Copy of Data required - Srichakra Polyplast (2).xlsx", SRI, ("cust_corr", None)),
    ("Doc Pending.docx", SRI, ("cust_corr", None)),
    # loan documentation
    ("Demand Promissory Note-Borrower.docx", SRI, ("sanc_disb", "agmt")),
    ("DPN Letter of Continuity-Co Borrower.docx", SRI, ("sanc_disb", "agmt")),
    ("UDC Covering Letter-Borrower.docx", SRI, ("sanc_disb", "agmt")),
    ("Power of Attorney DOH - Stamp Paper.docx", SRI, ("sanc_disb", "agmt")),
    # and what must not change
    ("Risk rating model.xlsx", None, ("work", "spreads")),
    ("Operating manual.pdf", None, ("ops", None)),
])
def test_names_seen_on_staging(name, company, want):
    from app.docs.classify import placement

    assert placement(name, None, company) == want


def test_the_teams_own_drive_folder_still_speaks_before_the_name():
    from app.docs.classify import folders_say, placement

    assert placement("BIOCRUX-CANCELCHEQUE.jpeg", ["Debt Profile"], SRI)[0] == "debt_profile"
    assert folders_say(["Debt Profile"]) and not folders_say(["Srichakra", "Others"]) and not folders_say([])


@pytest.mark.parametrize("text,row,want", [
    ("GSTR3B_36AAOCS6150Q1ZJ_032025.pdf", "gstr", ("2025-03", "2025-03")),
    ("Form GSTR-3B [See rule 61(5)] Year 2024-25 Period March GSTIN of the supplier 36AAOCS6150Q1ZJ "
     "ARN AA3604250 Date of ARN 20/04/2025", "gstr", ("2025-03", "2025-03")),
    ("Form GSTR-3B Year 2025-26 Period April GSTIN 36AAOCS6150Q1ZJ Date of ARN 20/05/2025", "gstr",
     ("2025-04", "2025-04")),
    ("Acknowledgement Number:79955 Date of filing : 29-Jul-2023 INDIAN INCOME TAX RETURN ACKNOWLEDGEMENT "
     "Assessment [Where the data of the Return of Income in Form ITR-1 Year filed and verified] 2023-24",
     None, ("2022-04", "2023-03")),
    ("GCSR (Assessment year 23-24) Return.pdf", None, ("2022-04", "2023-03")),
    ("CSB Bank Stmt 01Apr26 to 19Aug2026.pdf", "bs12", ("2026-04", "2026-08")),
    ("sr drs as on 31Mar2026.xlsx", None, ("2026-03", "2026-03")),
    ("SRICHAKRA POLYPLAST BC 31032026.pdf", None, ("2026-03", "2026-03")),
    ("SL-HDFC-Aug03,2026-3page-IAPL.pdf", None, ("2026-08", "2026-08")),
    ("AdvTax-Receipt-1Cr-Mar16,2026.pdf", None, ("2026-03", "2026-03")),
    ("Top 10 Customer FY 22-23 to FY 25-26.xlsx", None, ("2022-04", "2026-03")),
    ("X_20261010034847.163_X.jpeg", None, None),
])
def test_periods_in_names_and_pages_seen_on_staging(text, row, want):
    from app.docs.period import period_of

    got = period_of(text, row=row)
    assert (got and (got["from"], got["to"])) == want


@pytest.mark.asyncio
async def test_a_filed_paper_whose_name_says_outright_what_it_is_moves_there():
    """A supplier's cancelled cheque sat in Debt Profile ("ICICI" in its name), a rating in
    Project Documents. The name moves them — not a file the team's Drive folder placed, one
    a person accepted, or a name that only hints."""
    def item(doc_id, name, section, **kw):
        return {"id": doc_id, "name": name, "section": section, "row": None, "kind": "email",
                "company": SRI, "review": "placed", "status": "On File", **kw}

    items = [item("c1", "BuoyancyCancelledcheque-ICICI_20261010034307.642_X.pdf", "bank"),
             item("c2", "Care Rating_SRC_Ecotex.pdf", "proj"),
             item("c3", "Kundana cancelled cheque.png", "syn_subm", status="Verified"),   # accepted
             # the team's own folder
             item("c4", "GrevoroPlatforms-cancelcheque.pdf", "debt_profile", kind="drive",
                  path="Root/Srichakra/Debt Profile/GrevoroPlatforms-cancelcheque.pdf"),
             item("c5", "Company deck Dec 2026.pdf", "sanc_disb"),                        # only a hint
             # its period was read off its page before (the day it was filed)
             item("g1", "GSTR3B_36AAOCS6150Q1ZJ_032025.pdf", "fin", row="gstr",
                  period={"from": "2025-04", "to": "2025-04"})]
    moved: list[dict[str, Any]] = []

    async def found(tenant, after):
        return {"items": items, "next": None}

    async def content(tenant, doc_id):
        return b""

    async def move(tenant, moves):
        moved.extend(moves)
        return {"moved": len(moves)}

    await place_found("EVAM", found, content, move, None, memo={})
    got = {m["id"]: (m["section"], m["row"], m["placed"]) for m in moved}
    assert got["c1"] == ("op_supcust", None, "what its name says it is")
    assert got["c2"] == ("in_other", None, "what its name says it is")
    assert "c3" not in got and "c4" not in got
    assert got.get("c5", ("sanc_disb",))[0] == "sanc_disb", "a deck is a profile by its name: not certain"
    assert {m["id"]: m.get("period") for m in moved}["g1"] == {"from": "2025-03", "to": "2025-03"}


# --------------------------------------------------------------------------- release 426
# From the file-by-file review of the same two companies: the word that says what the paper
# is comes before a looser one ("Bank", "Financial", "Debt") elsewhere in its name.
INFRA = ["Inframat Alloys Private Limited"]


@pytest.mark.parametrize("name,want", [
    ("Debtors ageing (as on 31.03.2026) Bank.xlsx", ("op_stock", None)),
    ("Debtors Ageing.docx", ("op_stock", None)),
    ("sr drs as on 31Mar2026.xlsx", ("op_stock", None)),
    ("creditors ageing (2025-26)(11.05.26).xls", ("op_supcust", None)),
    ("Top 10 Customer and Suppliers List-Bank.xlsx", ("op_supcust", "cust")),
    ("top 10 Suppliers FY26.xlsx", ("op_supcust", "cust")),
    ("Purchase Register.xlsx", ("op_supcust", None)),
    ("Sale Register.xlsx", ("op_supcust", None)),
    ("001 Srichakra - Order Book.xlsx", ("op_orders", "orders")),
    ("SS_Format_new_fro_LT_10_crores-July-2026_Bank.xls", ("op_stock", "stock")),
    ("Siemens Financial-CHECKLIST of Docs required (002).docx", ("cust_corr", None)),
    # a lender's queries and the replies: one home, whatever else the name mentions
    ("CIBIL Querries with Revert.docx", ("syn_query", "cquery")),
    ("Revert IndusInd.docx", ("syn_query", "cquery")),
    ("Inframat Reply.docx", ("syn_query", "cquery")),
    ("Queries (3).docx", ("syn_query", "cquery")),
    # the loan's documents and the company's contracts
    ("Facilty Agreement-Srichakra Polyplast India Pvt Ltd[4].pdf", ("sanc_disb", "agmt")),
    ("Deed of Personal Guarantee-P V Ravindra.docx", ("sanc_disb", "agmt")),
    ("18.SRC- RIL Product Purchase Agreement - Executed.pdf", ("proj_docs", "ppa")),
    ("PDL CC cheque.pdf", ("op_supcust", None)),
    ("Family Tree_Inframat.docx", ("kyc_promoter", None)),
    ("IAPL PBS as on 31.03.2026.pdf", ("fin", "prov")),
    ("Summary GST-R.xlsx", ("fin", "gstr")),
    ("UBOI 01.04.25 to 22.03.2026 779001010050059.xlsx", ("bank", "bs12")),
    ("INFRAMAT ALLOYS 1800KVA & 2000KVA CUMMINS QUOTE (CAQM).pdf", ("proj", None)),
    ("Details of CWIP & Machiney Parts.xls", ("proj", None)),
    ("009 HDFC Bank stmt 01Apr2025 to 31Mar2026 pwd 46816627.pdf", ("bank", "bs12")),
    # a loan's statement, not the bank account's
    ("TL 12 cr Stmt for fy26 for BC SCPPIPL CSB BAnk.pdf", ("bank", "soa")),
    ("TAN- srichakra Reclamations..pdf", ("kyc_borrower", None)),
    ("BR - Srichakra Polyplast India Pvt Ltd (2).docx", ("kyc_borrower", None)),
    ("WCTL_Inframat_RTGS.docx", ("sanc_disb", "disb")),
    ("CC Limit Loading_PF_Inframat.docx", ("sanc_disb", "disb")),
    # and what must not change
    ("Debt Profile 31.03.2026.xlsx", ("bank", None)),
    ("HDFC Bank Sanction Letter DT. 13.10.2026.pdf", ("bank", "sanc")),
    ("Inframat_Stock_Statement-Oct-25.xls", ("monitor", "stock")),
])
def test_names_from_the_file_by_file_review(name, want):
    from app.docs.classify import placement

    assert placement(name, None, INFRA) == want
