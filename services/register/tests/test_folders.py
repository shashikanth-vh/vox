"""Release 414: the Data Register's folder structure (Customer Provided Info / Evam
Intelligence with Cipher / Evam Workings), where each document is in it, and an Admin's Move."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest
from httpx import AsyncClient

from app.repositories import folders
from tests.test_duplicates import ADMIN, XLSX, _docs, _entity, _ingest, _text_pdf, _xlsx

OLD_ROWS = ("coi moa pan gst shp dirkyc pnw pitr pcibil profile cust orders af3 prov itr cma gstr stat bs12 "
            "sanc soa cibc rtr dpr ppa land env security mand im ts spreads bsa gsta camdoc cquery capprove "
            "fsanc agmt cpcs disb stock cov collect").split()
DEALS = {"Lending": [{"id": "L1", "started": datetime(2026, 11, 12)}], "Syndication": [],
         "AssetMonetisation": [{"id": "A1", "started": datetime(2026, 12, 2)}]}


def _d(section, slot, name, meta=None, st="Entity", sid="e", doc_type=None):
    when = datetime(2026, 12, 4)
    return SimpleNamespace(section=section, slot_key=slot, original_filename=name, title=name,
                           meta=meta or {}, subject_type=st, subject_id=sid, uploaded_at=when,
                           created_at=when, doc_type=doc_type)


def test_the_structure_is_the_one_proposed_with_cipher_added():
    t = folders.template()
    assert [x["title"] for x in t["tops"]] == ["Customer Provided Info", "Evam Intelligence", "Evam Workings"]
    record, data = t["tops"][0]["children"]
    assert [x["title"] for x in record["children"]] == ["Borrower KYC", "Guarantor KYC", "Promoter KYC",
                                                        "Business Profile"]
    assert data["by"] == "fy" and [x["title"] for x in data["children"]] == [
        "Financial Statements", "Debt Profile & Sanction Letters", "Project Documents & Agreements",
        "Operational Data", "Customer Clarifications & Correspondence"]
    assert [x["title"] for x in data["children"][3]["children"]] == [
        "Stock Statements", "Bank Statements", "GST Statements", "Supplier & Customer Data", "Order Book"]
    intel = t["tops"][1]["children"]
    assert [x["title"] for x in intel] == ["VOX", "PULSE", "Probe", "ScoreMe", "Bureau reports",
                                           "Lender & market inputs", "Other independent reports", "Cipher"]
    assert [x["title"] for x in intel[-1]["children"]] == ["CAM", "IRG", "Chitti"]
    deals = {p["title"]: [c["title"] for c in p["children"]] for p in t["tops"][2]["products"]}
    assert deals["Syndication"] == ["Analyst Workings", "NDA & Mandate", "IM & Presentations",
                                    "Lender-wise Submissions", "Queries & Responses"]
    assert deals["Asset Monetisation"] == ["Due Diligence Docs", "NDA & Mandate", "Teaser & IM", "NBOs",
                                           "Binding Offers"]
    # the one folder the proposal had no place for (agreed 29 Dec 2026)
    assert deals["Lending"] == ["Analyst Workings", "Final Sanction Letter & CAM & Spreads",
                                "Monitoring & Collections"]


def test_every_checklist_row_and_every_old_folder_has_a_place():
    assert [r for r in OLD_ROWS if r not in folders.ROW_LEAF] == []
    required = [k for rows in folders.ROWS.values() for k, _, req in rows if req]
    assert len(required) == 17, "the same seventeen required papers"
    for old in ("kyc", "prom", "ops", "fin", "bank", "proj", "deal", "work", "cam", "sanc_disb", "monitor",
                "corr", "meet"):
        top, leaf = folders.leaf_of(old, "x_1", "some file.pdf")
        assert top in ("cpi", "intel", "work") and leaf in folders.LEAVES, old


@pytest.mark.parametrize("doc,path", [
    (_d("fin", "af3~x_1", "Balance Sheet.pdf", {"period": {"from": "2025-04", "to": "2026-03"}}),
     "Customer Provided Info › Business Data › FY26 › Financial Statements"),
    (_d("fin", "gstr~x_2", "GSTR3B.pdf", {"fy_read": 2025}),
     "Customer Provided Info › Business Data › FY25 › Operational Data › GST Statements"),
    # nothing says the year: the year it was received
    (_d("bank", "x_3", "CC Aug-26.pdf"),
     "Customer Provided Info › Business Data › FY27 › Operational Data › Bank Statements"),
    (_d("bank", "x_4", "HDFC Sanction Letter.pdf"),
     "Customer Provided Info › Business Data › FY27 › Debt Profile & Sanction Letters › Sanction Letters"),
    # its name says the date it is as of: FY26, not the year it came
    (_d("bank", "x_5", "Debt Profile 31.03.2026.xlsx"),
     "Customer Provided Info › Business Data › FY26 › Debt Profile & Sanction Letters › Debt Profile"),
    (_d("prom", "dirkyc~x_6", "PAN.pdf", {"person_read": "Sanjay Banka"}),
     "Customer Provided Info › Company Record › Promoter KYC › Sanjay Banka"),
    (_d("prom", "pcibil~x_6", "CIBIL.pdf"), "Evam Intelligence › Bureau reports"),
    (_d("work", "spreads~x_7", "Spreads.xlsx"),
     "Evam Workings › FY27 › Lending – Nov 2026 › Analyst Workings"),
    (_d("deal", "mand~x_8", "Mandate.pdf", st="AssetMonetisation", sid="A1"),
     "Evam Workings › FY27 › Asset Monetisation – Dec 2026 › NDA & Mandate"),
    (_d("deal", "mand~x_8", "Mandate.pdf"),
     "Evam Workings › FY27 › Syndication – not started › NDA & Mandate"),
    (_d("Sanction", "x_9", "CAM v3.md", doc_type="CAM"), "Evam Intelligence › Cipher › CAM"),
    # Evam's signed agreements are with the project's own (decided 29 Dec 2026); CP/CS and
    # disbursement proofs are with the final sanction letter
    (_d("sanc_disb", "agmt~x_e", "Facility agreement.pdf"),
     "Customer Provided Info › Business Data › FY27 › Project Documents & Agreements"),
    (_d("sanc_disb", "x_f", "Deed of hypothecation executed.pdf"),
     "Customer Provided Info › Business Data › FY27 › Project Documents & Agreements"),
    (_d("sanc_disb", "cpcs~x_g", "CP compliance.pdf"),
     "Evam Workings › FY27 › Lending – Nov 2026 › Final Sanction Letter & CAM & Spreads"),
    (_d("sanc_disb", "x_h", "UTR disbursement advice.pdf"),
     "Evam Workings › FY27 › Lending – Nov 2026 › Final Sanction Letter & CAM & Spreads"),
    # a file put in the folder that existed only in releases 414 and 415
    (_d("lend_agmt", "agmt~x_i", "Loan agreement.pdf"),
     "Customer Provided Info › Business Data › FY27 › Project Documents & Agreements"),
    (_d("lend_agmt", "x_j", "Disbursement memo.pdf"),
     "Evam Workings › FY27 › Lending – Nov 2026 › Final Sanction Letter & CAM & Spreads"),
    (_d("meet", "x_d", "Meeting notes.docx"), "Evam Intelligence › VOX"),
    (_d("From Drive", "x_a", "document (5).pdf"), "To be sorted › From Drive"),
    (_d("test folder", "x_b", "a.pdf"), "Other folders › test folder"),
    # a folder's own code, with a year a person set
    (_d("op_bank", "x_c", "x.pdf", {"fy": "FY25", "period": {"from": "2026-04", "to": "2026-04"}}),
     "Customer Provided Info › Business Data › FY25 › Operational Data › Bank Statements"),
])
def test_where_a_document_is(doc, path):
    assert " › ".join(folders.place(doc, DEALS)["path"]) == path


def test_the_year_is_read_off_the_page():
    assert folders.read_fy("BALANCE SHEET AS ON MARCH 31, 2023") == 2023
    assert folders.read_fy("Assessment Year 2024-25") == 2024, "an assessment year is the year after"
    assert folders.read_fy("Statement From: 01/04/2025 To: 31/03/2026") == 2026
    assert folders.read_fy("Form GSTR-3B Year 2024-25 Period March") == 2025
    assert folders.read_fy("a page that states no period at all") is None
    page = folders.read_page("INDIAN INCOME TAX RETURN ACKNOWLEDGEMENT\nAssessment Year 2024-25\n"
                             "Name NAMITA BANKA\nAddr")
    assert page == {"fy_v": folders.READ_VERSION, "fy_read": 2024, "person_read": "Namita Banka"}


BS = ["INFRAMAT INDUSTRIES PRIVATE LIMITED", "Balance Sheet as at 31st March 2024",
      "Equity and liabilities shareholders funds share capital 1,00,000 reserves 23,45,678",
      "Non current liabilities long term borrowings 45,67,890 deferred tax 1,23,456 total 71,37,024"]


async def test_documents_are_in_the_new_structure_and_an_admin_moves_one(client: AsyncClient):
    eid = await _entity(client)
    bs = await _ingest(client, eid, _text_pdf(BS), "Audited BS.pdf", kind="drive", ref="f-1", section="fin")
    debt = await _ingest(client, eid, _xlsx([["Lender", "Limit"], ["HDFC Bank", 25]]), "Debt Profile.xlsx",
                         kind="drive", ref="f-2", section="bank", ctype=XLSX)
    loose = await _ingest(client, eid, _text_pdf(["Some letter with nothing in it about any year at all ok",
                                                  "a second line so that it is long enough to be read"]),
                          "letter.pdf", kind="email", ref="f-3")
    r = await client.get(f"/v1/entities/{eid}/documents/places", headers=ADMIN)
    assert r.status_code == 200, r.text
    places = r.json()["places"]
    # the year was read off the page (31 March 2024), not taken from the day it arrived
    assert places[bs["document"]["id"]]["path"] == ["Customer Provided Info", "Business Data", "FY24",
                                                   "Financial Statements"]
    assert places[bs["document"]["id"]]["fy_from"] == "page"
    assert places[debt["document"]["id"]]["path"][-1] == "Debt Profile"
    assert places[debt["document"]["id"]]["fy_from"] == "received"
    assert places[loose["document"]["id"]]["path"] == ["To be sorted", "From e-mail"]

    # only an Admin or Management moves a document (Management from release 418)
    move = {"folder": "in_other", "row": None}
    analyst = {"X-User-Email": "an@evamfinance.com", "X-User-Roles": "Analyst"}
    r = await client.post(f"/v1/documents/{loose['document']['id']}/move", json=move, headers=analyst)
    assert r.status_code == 403, r.text
    management = {"X-User-Email": "mg@evamfinance.com", "X-User-Roles": "Management"}
    r = await client.post(f"/v1/documents/{loose['document']['id']}/move", headers=management,
                          json={"folder": "in_lender", "row": None})
    assert r.status_code == 200 and r.json()["place"]["path"][-1] == "Lender & market inputs", r.text
    r = await client.post(f"/v1/documents/{loose['document']['id']}/move", json=move, headers=ADMIN)
    assert r.status_code == 200, r.text
    assert r.json()["place"]["path"] == ["Evam Intelligence", "Other independent reports"]
    # it was waiting for someone to say where it goes: now it is on file, and says who put it there
    moved = (await _docs(client, eid))[loose["document"]["id"]]["meta"]
    assert moved["review"] == "placed" and moved["placed_by"].startswith("moved by ")
    # to a checklist row of a year folder, with the year set by hand
    r = await client.post(f"/v1/documents/{debt['document']['id']}/move", headers=ADMIN,
                          json={"folder": "debt_sanction", "row": "sanc", "fy": "FY25"})
    assert r.json()["place"]["path"] == ["Customer Provided Info", "Business Data", "FY25",
                                        "Debt Profile & Sanction Letters", "Sanction Letters"], r.text
    d = (await _docs(client, eid))[debt["document"]["id"]]
    assert d["section"] == "debt_sanction" and d["slot_key"].startswith("sanc~x_")
    assert d["meta"]["moved"]["from"]["section"] == "bank" and d["meta"]["fy"] == "FY25"
    # what cannot be: a folder that does not exist, a row of another folder, a year not written as one
    for bad in ({"folder": "nowhere"}, {"folder": "op_bank", "row": "sanc"},
                {"folder": "op_bank", "fy": "2025"}):
        r = await client.post(f"/v1/documents/{debt['document']['id']}/move", json=bad, headers=ADMIN)
        assert r.status_code == 422, (bad, r.text)
    r = await client.get("/v1/documents/folders", headers=ADMIN)
    assert r.status_code == 200 and len(r.json()["tops"]) == 3


def test_the_screens_copy_of_the_structure_is_the_registers():
    """ATLAS keeps a generated copy (it also runs with no Register, in demo mode)."""
    from pathlib import Path

    ui = Path(__file__).resolve().parents[2] / "atlas" / "ui" / "src" / "services" / "folderTemplate.ts"
    if not ui.exists():
        pytest.skip("the UI is not in this checkout")
    assert ui.read_text(encoding="utf-8") == folders.ui_copy(), (
        "regenerate: python -m app.repositories.folders > services/atlas/ui/src/services/folderTemplate.ts")


@pytest.mark.parametrize("name,want", [
    ("Balance Sheet FY 2024-25.pdf", 2025), ("Balance Sheet F.Y 2023-2024 IAPL.pdf", 2024),
    ("Top 10 Customer FY 22-23 to FY 25-26.xlsx", 2026), ("Audited_FY23.pdf", 2023),
    ("ITR AY 2024-25.pdf", 2024), ("ITR 2024-25 Sandhya.pdf", 2024), ("BS 2024-25.pdf", 2025),
    ("Debt Profile 31.03.2026.xlsx", 2026), ("GSTR3B_April_2026.pdf", 2027),
    ("Stock statement Mar-25.xlsx", 2025), ("SS Format Oct-2025.xls", 2026),
    # these say no year: a bare year, a day of a month, a number that only looks like one
    ("IAPL 2025.pdf", None), ("Meeting notes 12 Dec.docx", None), ("PO 4500012-24.pdf", None),
    ("document (5).pdf", None), ("Sanction 2023-2021.pdf", None),
])
def test_the_year_a_file_name_says(name, want):
    assert folders.fy_from_name(name) == want


def test_a_paper_that_does_not_say_its_year_is_placed_by_its_name_then_by_when_it_came():
    from datetime import UTC, datetime
    from types import SimpleNamespace

    def doc(name, meta=None):
        return SimpleNamespace(section="fin", slot_key="af3~x_1", original_filename=name, title=name,
                               subject_type="Entity", subject_id="e", doc_type=None, meta=meta or {},
                               uploaded_at=datetime(2026, 12, 1, tzinfo=UTC), created_at=None)

    named = folders.place(doc("Audited accounts FY 2023-24.pdf"))
    assert (named["fy"], named["fy_from"]) == ("FY24", "name")
    silent = folders.place(doc("Audited accounts.pdf"))
    assert (silent["fy"], silent["fy_from"]) == ("FY27", "received")
    # what the page said, a period PRISM read, and a person's choice each come before the name
    assert folders.place(doc("Accounts FY 2023-24.pdf", {"fy_read": 2025}))["fy_from"] == "page"
    assert folders.place(doc("Accounts FY 2023-24.pdf", {"fy": "FY22"}))["fy"] == "FY22"


def test_promoter_papers_with_no_name_read_stay_in_the_folder_itself():
    from datetime import UTC, datetime
    from types import SimpleNamespace

    def doc(meta):
        return SimpleNamespace(section="prom", slot_key="dirkyc~x_1", original_filename="Aadhaar.pdf",
                               title="Aadhaar", subject_type="Entity", subject_id="e", doc_type=None,
                               meta=meta, uploaded_at=datetime(2026, 12, 1, tzinfo=UTC), created_at=None)

    assert folders.place(doc({}))["path"][-1] == "Promoter KYC"
    named = folders.place(doc({"person_read": "Ajay K Talwar"}))
    assert named["path"][-2:] == ["Promoter KYC", "Ajay K Talwar"]


def test_a_reader_may_file_under_a_new_folder_and_its_rows():
    from app.api.custom import READER_SECTIONS
    from app.repositories.ingest import READER_ROWS, reader_slot

    assert "in_probe" in READER_SECTIONS and "kyc" in READER_SECTIONS
    assert READER_ROWS["op_bank"] == {"bs12"} and READER_ROWS["bank"] >= {"bs12", "sanc"}
    assert reader_slot("x_ab", "op_bank", "bs12") == "bs12~x_ab"
    assert reader_slot("x_ab", "in_probe", "bs12") == "x_ab"


async def test_an_upload_into_a_year_or_person_folder_stays_there(client: AsyncClient):
    """The screen sends the folder the person chose: the same row in two years' folders is
    two files (neither replaces the other), and each is in the year it was put in."""
    eid = await _entity(client)

    async def up(slot, name, section="fin_stmt", **fields):
        r = await client.post(f"/v1/entities/{eid}/documents/upload", headers=ADMIN,
                              data={"section": section, "slot_key": slot, "title": name, **fields},
                              files={"file": (name, _text_pdf([f"{name} page one text for the test " * 3]),
                                              "application/pdf")})
        assert r.status_code in (200, 201), r.text
        return r.json()["id"]

    a = await up("af3~u1", "Accounts A.pdf", fy="FY25")
    b = await up("af3~u2", "Accounts B.pdf", fy="FY24")
    c = await up("dirkyc~u3", "PAN card.pdf", section="kyc_promoter", person="  Ajay   K Talwar ")
    places = (await client.get(f"/v1/entities/{eid}/documents/places", headers=ADMIN)).json()["places"]
    assert places[a]["path"][2] == "FY25" and places[a]["fy_from"] == "set" and places[a]["row"] == "af3"
    assert places[b]["path"][2] == "FY24"
    assert places[c]["path"][-2:] == ["Promoter KYC", "Ajay K Talwar"]
    docs = await _docs(client, eid)
    assert docs[a]["status"] != "Superseded" and docs[b]["status"] != "Superseded"


@pytest.mark.parametrize("section,name,want", [
    # reports others made about the company, whatever older folder they were filed under
    ("bank", "Acme CIBIL report.pdf", "in_bureau"), ("prom", "Experian - Ajay.pdf", "in_bureau"),
    ("bank", "CIBIL consent letter.pdf", "kyc_borrower"),
    ("work", "Probe42 Acme Steels.pdf", "in_probe"), ("kyc", "Probe report.pdf", "in_probe"),
    ("fin", "ScoreMe GST analysis.pdf", "in_scoreme"),
    ("proj", "Valuation report plant.pdf", "in_other"), ("proj", "TEV study.pdf", "in_other"),
    ("proj", "Legal opinion on title.pdf", "in_other"), ("proj", "Land lease deed.pdf", "proj_docs"),
    ("ops", "Debtor ageing Mar-26.xlsx", "op_stock"), ("prom", "Guarantor net worth.pdf", "kyc_guarantor"),
])
def test_an_older_folders_loose_file_goes_by_what_its_name_says(section, name, want):
    assert folders.leaf_of(section, "x_1", name)[1] == want
    # on a checklist row, the row decides, not the name
    assert folders.leaf_of("fin", "af3~x_1", name)[1] == "fin_stmt"


async def test_a_readers_folder_hints_place_the_file_and_an_admins_move_is_not_undone(client: AsyncClient):
    import json

    eid = await _entity(client)

    async def found(name, section, meta, ref):
        r = await client.post(f"/v1/entities/{eid}/documents/ingest", headers=ADMIN,
                              files={"file": (name, _text_pdf([f"{name} some words for the page " * 4]),
                                              "application/pdf")},
                              data={"kind": "drive", "source_ref": ref, "account": "ravi@evamfinance.com",
                                    "section": section, "meta": json.dumps(meta)})
        assert r.status_code == 201, r.text
        return r.json()["document"]["id"]

    # the team's Drive: Business Data / FY25 / Financial Statements, and a person's folder
    bs = await found("Accounts.pdf", "fin", {"fy": "fy25", "placed": "name"}, "h-1")
    whose = {"person": " Sandhya   Chhabra ", "fy": "nonsense"}
    pan = await found("PAN card.pdf", "kyc_promoter", whose, "h-2")
    probe = await found("Acme master data.pdf", "in_probe", {"placed": "name"}, "h-3")
    places = (await client.get(f"/v1/entities/{eid}/documents/places", headers=ADMIN)).json()["places"]
    assert places[bs]["path"][2] == "FY25" and places[bs]["fy_from"] == "set"
    assert places[pan]["path"][-2:] == ["Promoter KYC", "Sandhya Chhabra"]
    assert places[probe]["path"] == ["Evam Intelligence", "Probe"]
    assert "fy" not in (await _docs(client, eid))[pan]["meta"]

    # an Admin moves one; a reader's later re-sort leaves it there, a reviewer's move does not
    r = await client.post(f"/v1/documents/{probe}/move", json={"folder": "in_other"}, headers=ADMIN)
    assert r.status_code == 200, r.text
    again = {"id": probe, "section": "in_probe", "placed": "its name and folders"}
    r = await client.post("/v1/documents/resection", headers=ADMIN, json={"moves": [again]})
    assert r.json()["moved"] == 0, r.text
    assert (await _docs(client, eid))[probe]["section"] == "in_other"
    by_hand = {"id": probe, "section": "in_scoreme", "placed": "moved by a@evamfinance.com"}
    r = await client.post("/v1/documents/resection", headers=ADMIN, json={"moves": [by_hand]})
    assert r.json()["moved"] == 1, r.text


async def test_prisms_own_entries_are_listed_by_folder(client: AsyncClient):
    eid = await _entity(client)
    r = await client.post("/v1/external-intelligence", headers=ADMIN, json={
        "entity_id": eid, "intel_type": "News", "source": "PULSE", "signal": "AMBER",
        "title": "Acme Steels wins a 40 MW order", "url": "https://example.com/a"})
    assert r.status_code == 201, r.text
    r = await client.get(f"/v1/entities/{eid}/documents/records", headers=ADMIN)
    assert r.status_code == 200, r.text
    rec = r.json()["records"]
    assert [x["title"] for x in rec["in_pulse"]] == ["Acme Steels wins a 40 MW order"]
    assert rec["in_pulse"][0]["note"] == "AMBER · PULSE" and rec["in_pulse"][0]["url"]
    assert rec["in_vox"] == [] and rec["cipher_irg"] == []


# --------------------------------------------------------------------------- release 416
ACME = ["Acme Steels Private Limited"]
PAGES = {
    "bank": "HDFC BANK LTD\nSTATEMENT OF ACCOUNT\nAccount No 5020001234\nFrom 01/04/2025 To 30/09/2025",
    "sanction": "YES BANK LIMITED\nSANCTION LETTER\nDate: 12 March 2026\nM/s Acme Steels Private Limited",
    "ours": "Evam Finance Private Limited\nSANCTION LETTER\nDate: 12 March 2026\nM/s Acme Steels",
    "itr_company": ("INDIAN INCOME TAX RETURN ACKNOWLEDGEMENT\nAssessment Year 2024-25\n"
                    "Name ACME STEELS PRIVATE LIMITED\nPAN AAACA1234B"),
    "itr_person": ("INDIAN INCOME TAX RETURN ACKNOWLEDGEMENT\nAssessment Year 2024-25\n"
                   "Name NAMITA BANKA\nAddr"),
    "itr_whose": "INDIAN INCOME TAX RETURN ACKNOWLEDGEMENT\nAssessment Year 2024-25\nPAN AAACA1234B",
    "pan_company": ("INCOME TAX DEPARTMENT GOVT. OF INDIA\nPermanent Account Number Card\nAAACA1234B\n"
                    "ACME STEELS PRIVATE LIMITED\nDate of Incorporation/Formation 01/01/2010"),
    "pan_person": ("INCOME TAX DEPARTMENT GOVT. OF INDIA\nPermanent Account Number Card\nABCPB1234K\n"
                   "NAMITA BANKA\nFather's Name RAMESH BANKA\nDate of Birth 01/01/1980"),
    "balance_sheet": ("ACME STEELS PRIVATE LIMITED\nBalance Sheet as at 31st March 2024\n"
                      "Equity and liabilities"),
    "gstr": "Form GSTR-3B\nYear 2024-25 Period March\nGSTIN 33AAACA1234B1Z5",
    "valuation": "VALUATION REPORT\nof land and building at Hosur\nDate 01.02.2026",
    "agreement": ("FACILITY AGREEMENT\nbetween Evam Finance and Acme Steels Private Limited "
                  "dated 3 March 2026"),
    "master_data": ("COMPANY MASTER DATA\nCIN U27100TN2010PTC000000\n"
                    "Company Name ACME STEELS PRIVATE LIMITED"),
    "letter": "Dear Sir,\nPlease find the details as discussed in our meeting.\nRegards",
    "invoice": "TAX INVOICE\nInvoice No 123\nAcme Steels Private Limited",
}


@pytest.mark.parametrize("page,want", [
    ("bank", ("op_bank", "bs12")), ("sanction", ("debt_sanction", "sanc")), ("ours", ("lend_final", "fsanc")),
    # the company's own paper, or a person's: the page says whose
    ("itr_company", ("fin_stmt", "itr")), ("itr_person", ("kyc_promoter", "pitr")),
    ("pan_company", ("kyc_borrower", "pan")), ("pan_person", ("kyc_promoter", "dirkyc")),
    ("balance_sheet", ("fin_stmt", "af3")), ("gstr", ("op_gst", "gstr")), ("valuation", ("in_other", None)),
    ("agreement", ("proj_docs", "agmt")), ("master_data", ("in_probe", None)),
    # not clear: whose return it is, a letter that is no kind of paper, a kind with no one folder
    ("itr_whose", None), ("letter", None), ("invoice", None),
])
def test_what_a_first_page_is_says_where_it_goes(page, want):
    got = folders.page_place(PAGES[page], ACME)
    assert (got and got[:2]) == want


def test_every_kind_placed_by_rule_names_a_real_folder_and_row():
    from app.repositories import naming

    kinds = {k[0] for k in naming.KINDS}
    for kind, (leaf, row) in folders.KIND_PLACE.items():
        assert kind in kinds, kind
        assert leaf in folders.LEAVES and (row is None or folders.ROW_LEAF[row] == leaf), kind
    for kind, (c_leaf, c_row, p_leaf, p_row) in folders._WHOSE.items():
        assert kind in kinds, kind
        for leaf, row in ((c_leaf, c_row), (p_leaf, p_row)):
            assert leaf in folders.LEAVES and (row is None or folders.ROW_LEAF[row] == leaf), kind


def test_the_person_on_a_form_is_not_their_father_and_never_a_company():
    assert folders.read_page(PAGES["pan_person"]).get("person_read") is None
    assert "person_read" not in folders.read_page(PAGES["itr_company"])
    assert folders.read_page(PAGES["itr_person"])["person_read"] == "Namita Banka"


async def test_a_found_file_nothing_placed_goes_by_its_first_page(client: AsyncClient):
    """The order: its name and folders (the reader), then what its first page is (here),
    then the model's reading (the reader again, with this page's words). Only a file none
    of them can place stays in "To be sorted"."""
    import json

    eid = await _entity(client)

    async def found(name, lines, ref, section=None):
        data = {"kind": "email", "source_ref": ref, "account": "ravi@evamfinance.com",
                "meta": json.dumps({})}
        if section:
            data["section"] = section
        r = await client.post(f"/v1/entities/{eid}/documents/ingest", headers=ADMIN, data=data,
                              files={"file": (name, _text_pdf(lines), "application/pdf")})
        assert r.status_code == 201, r.text
        return r.json()

    statement = ["HDFC BANK LTD", "STATEMENT OF ACCOUNT", "Account No 5020001234 for the period",
                 "From 01/04/2025 To 30/09/2025"]
    stmt = await found("scan_0007.pdf", statement, "p-1")
    d = stmt["document"]
    assert d["section"] == "op_bank" and d["slot_key"].startswith("bs12~x_")
    assert d["meta"]["review"] == "placed" and d["meta"]["placed_by"] == "its first page (Bank Statement)"
    assert "head" not in stmt, "placed: the reader has nothing more to do"

    letter = ["Dear Sir, please find the details as discussed in our meeting",
              "we shall revert with the remaining points by next week, regards"]
    odd = await found("scan_0008.pdf", letter, "p-2")
    assert odd["document"]["section"] == "From email"
    assert "details as discussed" in odd["head"], "its words go back to the reader, for the model"
    assert odd["document"]["meta"]["place_v"] == 1

    # the reader placed it by its name: the first page does not overrule that
    named = await found("Sanction letter SBI.pdf", [*statement, "and one more line"], "p-3", section="bank")
    assert named["document"]["section"] == "bank" and "head" not in named

    # the reader's own door to a page (a scan's by OCR), for files filed before
    r = await client.get(f"/v1/documents/{odd['document']['id']}/head", headers=ADMIN)
    assert r.status_code == 200 and r.json()["place"] is None and "discussed" in r.json()["head"]
    r = await client.get(f"/v1/documents/{stmt['document']['id']}/head", headers=ADMIN)
    assert r.json()["place"] == {"section": "op_bank", "row": "bs12", "kind": "Bank Statement"}


async def test_files_already_in_to_be_sorted_are_placed_by_the_background_pass(client: AsyncClient):
    from app.repositories import fingerprint
    from tests.test_duplicates import _legacy

    eid = await _entity(client)
    page = ["ACME STEELS PRIVATE LIMITED", "Balance Sheet as at 31st March 2024",
            "Equity and liabilities shareholders funds share capital 1,00,000 reserves 23,45,678"]
    # read before this release (fingerprint, year): never asked where they belong
    src = {"sources": [{"kind": "drive"}], "fp_v": fingerprint.FINGERPRINT_VERSION, "fy_v": 1}
    waiting = await _legacy(client, eid, _text_pdf(page), "Accounts scan.pdf", section="From Drive",
                            slot="x_aaaa1111", meta=dict(src), ctype="application/pdf")
    moved = await _legacy(client, eid, _text_pdf([*page, "another copy with one more line"]),
                          "Accounts scan B.pdf", section="From Drive", slot="x_bbbb2222",
                          ctype="application/pdf", meta={**src, "moved": {"by": "a@evamfinance.com"}})
    r = await client.get(f"/v1/documents/duplicates/company/{eid}", headers=ADMIN)
    assert r.json()["still_reading"] == 1, "only the one nobody placed"
    r = await client.post("/v1/documents/duplicates/check", params={"entity_id": eid}, headers=ADMIN)
    assert r.json()["read"] == 1 and r.json()["still_reading"] == 0
    docs = await _docs(client, eid)
    assert docs[waiting]["section"] == "fin_stmt" and docs[waiting]["slot_key"] == "af3~x_aaaa1111"
    assert docs[waiting]["meta"]["placed_by"] == "its first page (Balance Sheet)"
    assert docs[waiting]["meta"]["review"] == "placed"
    assert docs[moved]["section"] == "From Drive", "a person put it there: left alone"
