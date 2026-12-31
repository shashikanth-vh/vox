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
    assert [x["title"] for x in intel] == ["VOCX", "PULSE", "Probe", "ScoreMe", "Bureau reports",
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
    (_d("meet", "x_d", "Meeting notes.docx"), "Evam Intelligence › VOCX"),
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
    # a period PRISM read and a person's choice each come before the name; the name comes
    # before what was read off the page (release 424: a page carries other dates too)
    assert folders.place(doc("Accounts FY 2023-24.pdf", {"fy_read": 2025}))["fy_from"] == "name"
    assert folders.place(doc("Accounts.pdf", {"fy_read": 2025}))["fy_from"] == "page"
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
    assert rec["in_pulse"][0]["note"] == "PULSE" and rec["in_pulse"][0]["url"]
    assert rec["in_pulse"][0]["tone"] == "bad"
    assert rec["in_vox"] == [] and rec["cipher_irg"] == []


async def test_pulse_is_the_companys_news_and_vox_the_interactions_logged_from_it(client: AsyncClient):
    """Release 425. The PULSE folder is the news about the company — good, bad and ugly —
    not PULSE's gradings of its e-mail (one conversation stood there four times in a day).
    The VOX folder is what was logged through VOX, as it reads on the timeline."""
    eid = await _entity(client)

    async def intel(**row):
        r = await client.post("/v1/external-intelligence", headers=ADMIN, json={"entity_id": eid, **row})
        assert r.status_code == 201, r.text

    news = {"intel_type": "News", "source": "PULSE:Google News"}
    await intel(**news, signal="RED", observed_at="2026-12-20T00:00:00Z",
                title="Acme Steels promoter arrested in bank fraud case", url="https://example.com/ugly",
                payload={"severity": "UGLY", "publisher": "Economic Times", "monitor": True,
                         "reason": "Promoter named in a CBI charge sheet"})
    await intel(**news, signal="GREEN", observed_at="2026-12-10T00:00:00Z",
                title="Acme Steels wins a 40 MW order", url="https://example.com/good",
                payload={"severity": "GOOD", "publisher": "Mint"})
    await intel(intel_type="Regulatory", source="PULSE:NCLT", signal="AMBER",
                observed_at="2026-12-05T00:00:00Z", title="NCLT admits a petition against Acme Steels",
                url="https://example.com/nclt")
    for _ in range(3):                      # a mail conversation, graded each time it grew
        await intel(intel_type="Email", source="PULSE:mail:prateek@evamfinance.com", signal="AMBER",
                    title="E-mail: Sanction Letter from Northern Arc", observed_at="2026-12-29T03:00:00Z",
                    payload={"conversation": "c0ffee01"})
    logged = (("VOX", "Met the CFO: wants the 30 Cr line by March"), ("Manual", "Called the CFO"))
    for source, summary in logged:
        r = await client.post("/v1/interactions", headers=ADMIN, json={
            "subject_type": "Entity", "subject_id": eid, "interaction_type": "Meeting", "source": source,
            "summary": summary, "occurred_at": "2026-12-22T10:00:00Z", "performed_by": "prateek",
            "contact_name": "R. Mehta", "next_action": "Send the term sheet"})
        assert r.status_code == 201, r.text

    r = await client.get(f"/v1/entities/{eid}/documents/records", headers=ADMIN)
    rec = r.json()["records"]
    assert [(x["tone"], x["title"][:22]) for x in rec["in_pulse"]] == [
        ("ugly", "Acme Steels promoter a"), ("good", "Acme Steels wins a 40 "),
        ("bad", "NCLT admits a petition")]
    assert rec["in_pulse"][0]["note"] == "Economic Times · Promoter named in a CBI charge sheet"
    assert rec["in_pulse"][2]["note"].startswith("official record · NCLT")
    assert not any(x["title"].startswith("E-mail:") for x in rec["in_pulse"])
    # 427: the VOX folder is the company's whole log, however each entry was logged
    assert sorted(x["title"] for x in rec["in_vox"]) == ["Called the CFO",
                                                         "Met the CFO: wants the 30 Cr line by March"]
    assert {x["note"] for x in rec["in_vox"]} == {"Meeting · with R. Mehta · logged by prateek · "
                                                  "next: Send the term sheet"}
    assert {x["kind"] for x in rec["in_vox"]} == {"meeting", "vox"}


async def test_the_vox_folder_is_the_companys_whole_log(client: AsyncClient):
    """Release 427. Inframat's timeline held a hundred entries — e-mails PULSE read, VOX
    conversations, a phone call — and the VOX folder showed one. It lists them all, each with
    its kind; the PULSE folder stays the news."""
    eid = await _entity(client)
    r = await client.post("/v1/external-intelligence", headers=ADMIN, json={
        "entity_id": eid, "intel_type": "News", "source": "PULSE:Mint", "signal": "GREEN",
        "observed_at": "2026-12-15T00:00:00Z", "title": "Acme Steels wins a 40 MW order"})
    assert r.status_code == 201, r.text
    rows = (("Email / Written Correspondence", "Email", "Inbound", "2026-12-29T09:00:00Z",
             "IndusInd sent the revised sanction letter"),
            ("Email / Written Correspondence", "Email", "Outbound", "2026-12-01T09:00:00Z",
             "Evam sent the IM to ICICI Bank"),
            ("VOX conversation", "VOX", None, "2026-12-20T09:00:00Z", "Spoke with Siemens on the term loan"),
            ("Phone Call", "Manual", "Inbound", "2026-12-10T09:00:00Z", "Received the sanction letter"))
    for typ, source, way, at, summary in rows:
        r = await client.post("/v1/interactions", headers=ADMIN, json={
            "subject_type": "Entity", "subject_id": eid, "interaction_type": typ, "source": source,
            "direction": way, "summary": summary, "occurred_at": at, "contact_name": "Praveen Moses",
            "performed_by": "prateek@evamfinance.com"})
        assert r.status_code == 201, r.text
    rec = (await client.get(f"/v1/entities/{eid}/documents/records", headers=ADMIN)).json()["records"]
    assert [(x["kind"], x["kind_label"], x["title"][:20]) for x in rec["in_vox"]] == [
        ("email", "E-mail", "IndusInd sent the re"), ("vox", "VOCX conversation", "Spoke with Siemens o"),
        ("call", "Phone call", "Received the sanctio"), ("email", "E-mail", "Evam sent the IM to ")]
    assert rec["in_vox"][0]["note"] == ("Email / Written Correspondence · inbound · with Praveen Moses · "
                                        "logged by prateek@evamfinance.com")
    # 435: the folder is VOCX, and so is the word on its entries
    assert rec["in_vox"][1]["note"].startswith("VOCX conversation · with Praveen Moses")
    assert [(x["kind"], x["title"]) for x in rec["in_pulse"]] == [("news", "Acme Steels wins a 40 MW order")]


async def test_a_company_with_more_files_than_one_page_lists_them_all(client: AsyncClient):
    """The screen read one page of 200 and stopped: Srichakra showed 193 of its 372 files, and
    its bank statements "1 month" (release 425, from a recording of staging)."""
    eid = await _entity(client)
    for i in range(7):
        page = _text_pdf([f"Paper number {i} of the company", "with words enough to read"])
        await _ingest(client, eid, page, f"Paper {i}.pdf", kind="email", ref=f"pg-{i}", section="kyc")
    seen: list[str] = []
    for offset in (0, 3, 6, 9):
        r = await client.get(f"/v1/entities/{eid}/documents", params={"limit": 3, "offset": offset},
                             headers=ADMIN)
        assert r.status_code == 200, r.text
        seen += [d["id"] for d in r.json()]
    assert len(seen) == 7 and len(set(seen)) == 7, "every file once: no page overlaps or skips"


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


# --------------------------------------------------------------------------- release 424
# From the Srichakra Polyplast and Inframat files downloaded from staging (Dec 2026).
@pytest.mark.parametrize("name,want", [
    ("sr drs as on 31Mar2026.xlsx", 2026),                       # the date runs together
    ("003 Debt Profile 07Jun2026.xlsx", 2027),
    ("CSB Bank Stmt 01Apr26 to 19Aug2026.pdf", 2027),            # a range: where it ends
    ("ICICI CC INR 01Apr2025 to 31Mar2026.pdf", 2026),
    ("SRICHAKRA POLYPLAST BC 31032026.pdf", 2026),               # eight digits
    ("FixedDepositAdvice_468713000739_29092026.pdf", 2027),
    ("GSTR3B_36AAOCS6150Q1ZJ_032025.pdf", 2025),                 # a GST return's month
    ("GSTR3B_36AAOCS6150Q1ZJ_042025.pdf", 2026),
    ("SL-HDFC-Aug03,2026-3page-IAPL.pdf", 2027),                 # 3 August 2026, not August 2003
    ("AdvTax-Receipt-1Cr-Mar16,2026.pdf", 2026),
    ("PVR IT Ack FY2324.pdf", 2024),
    ("SCPPIPL ITR ACK FY2324 AY2425.pdf", 2024),
    ("GCSR (Assessment year 23-24) Return.pdf", 2023),
    ("014 Capacity Utilization FY24 FY25 FY26.xlsx", 2026),
    ("BS FY 2024-25.pdf", 2025), ("ITR AY 2024-25.pdf", 2024), ("Stock Mar-25.pdf", 2025),
    ("Debt Profile 31.03.2026.xlsx", 2026), ("Report 2025.pdf", None),
    ("X_20261010034847.163_X.jpeg", None),                       # a time stamp is not a date
    # the period, not the day the statement was downloaded
    ("HDFC Current Acct_Statement_XXXXXXXX2446_03062026 Oct 25 to March 26 .pdf", 2026),
    ("Current Ac no 56  Oct25 to 1st Apr26.pdf", 2026),          # to 1 April: it ends with March
    ("Stock_Statements-Inframat_Alloys__Aug-26_to_Jan-26_.xlsx", 2027),
    ("UBOI 03.04.25 to 11.06.2026  779001010050056.xlsx", 2027),
    ("Sanction Letter - 03 Aug 2026.pdf", 2027),
])
def test_the_year_a_name_says(name, want):
    assert folders.fy_from_name(name) == want


def test_a_name_that_states_its_date_comes_before_what_the_page_said():
    """A GSTR-3B for March is filed in April; a deposit advice prints its maturity date."""
    gst = _d("fin", "gstr~x_1", "GSTR3B_36AAOCS6150Q1ZJ_032025.pdf", {"fy_read": 2026})
    assert folders.place(gst, DEALS)["path"][2] == "FY25"
    assert folders.place(gst, DEALS)["fy_from"] == "name"
    # a person's choice and a period on record still come first
    chosen = _d("fin", "gstr~x_1", "GSTR3B_x_032025.pdf", {"fy": "FY24"})
    assert folders.place(chosen, DEALS)["path"][2] == "FY24"
    # no date in the name: a year that has not begun was a maturity date — the year it came
    fd = _d("bank", "x_1", "Fixed deposit advice.pdf", {"fy_read": 2028})
    assert folders.place(fd, DEALS)["path"][2] == "FY27" and folders.place(fd, DEALS)["fy_from"] == "received"
    # a tax paper's bare "2023-24" is the assessment year in one office and the financial year
    # in the next: the page decides, the name only when nothing else says
    itr = _d("fin", "itr~x_1", "ITR_-_IAPL_-_2023-24.pdf", {"fy_read": 2024})
    assert folders.place(itr, DEALS)["fy_from"] == "page"
    assert folders.place(itr, DEALS)["path"][2] == "FY24"
    assert folders.place(_d("fin", "itr~x_1", "ITR_-_IAPL_-_2023-24.pdf"), DEALS)["path"][2] == "FY23"
    # … but a projection is about years to come
    cma = _d("fin", "cma~x_1", "CMA projections.xlsx", {"fy_read": 2029})
    assert folders.place(cma, DEALS)["path"][2] == "FY29"


def test_an_itr_acknowledgement_is_for_the_year_before_it_was_filed():
    page = ("Acknowledgement Number:799550250290723 Date of filing : 29-Jul-2023 INDIAN INCOME TAX RETURN "
            "ACKNOWLEDGEMENT Assessment [Where the data of the Return of Income in Form ITR-1(SAHAJ), ITR-2 "
            "Year filed and verified] 2023-24 PAN ABCDE1234F Name Gadi Chandra Sekhar Reddy")
    assert folders.read_fy(page) == 2023


@pytest.mark.parametrize("section,name,want", [
    ("work", "Inframat Credit rating Sep -25.pdf", "in_other"),
    ("cam", "inframat rating.pdf", "in_other"),
    ("proj", "Care Rating_SRC_Ecotex_(India)_Private_Limited.pdf", "in_other"),
    ("proj", "5.D&B Report_March 2025.pdf", "in_other"),
    ("work", "Risk rating model.xlsx", "lend_work"),              # ours, not a rating agency's
    ("bank", "HDFC Bank Stmt 01Apr26 to 19Aug2026.pdf", "op_bank"),
    ("bank", "TL 12 cr Stmt for fy26 for BC SCPPIPL CSB BAnk.pdf", "debt_profile"),
    ("bank", "ICICI Balance Confirmation Mar26.pdf", "debt_profile"),
    ("bank", "EEFC USD ICICI Apr25 to Mar26.pdf", "op_bank"),
])
def test_names_seen_on_staging_go_to_their_folder(section, name, want):
    assert folders.leaf_of(section, "x_1", name)[1] == want


def test_a_company_evam_only_syndicates_for_has_no_lending_folder():
    """The older folders assumed Evam was the lender. With no lending line, a sanction letter
    is the company's own, a repayment schedule its debt profile, a working the syndication's."""
    only_syn = {"Lending": [], "Syndication": [{"id": "S1", "started": datetime(2026, 9, 3)}],
                "AssetMonetisation": []}

    def leaf(section, slot, name, deals, **kw):
        return folders.place(_d(section, slot, name, **kw), deals)["leaf"]

    assert leaf("sanc_disb", "x_1", "IAPL HDFC SL.pdf", only_syn) == "debt_sanction"
    assert leaf("sanc_disb", "x_1", "Sanction Letter - 03 Aug 2026.pdf", only_syn) == "debt_sanction"
    assert leaf("monitor", "x_1", "99745522_Repayment_Schedule_DT_07.04.2026.pdf", only_syn) == "debt_profile"
    assert leaf("monitor", "x_1", "454823561_RTR_Old_term_loan.pdf", only_syn) == "debt_profile"
    assert leaf("work", "x_1", "KFS_Inframat.xlsm", only_syn) == "syn_work"
    # release 426: nothing is left under "Lending – not started" — the drawdown letter goes
    # with the other lender's sanction it draws on
    assert leaf("sanc_disb", "x_1", "WCTL_Drawdown Letter_Inframat.doc", only_syn) == "debt_sanction"
    assert leaf("sanc_disb", "x_1", "IBL_CAD_2026-27_20260708_193330123.pdf", only_syn) == "debt_sanction"
    assert leaf("monitor", "x_1", "GODREJ PAYMENTS-06.10.2026.xlsx", only_syn) == "debt_profile"
    # a company with a lending line is unchanged — and so is anything a person placed
    assert leaf("sanc_disb", "x_1", "Sanction Letter - 03 Aug 2026.pdf", DEALS) == "lend_final"
    assert leaf("work", "x_1", "KFS.xlsm", DEALS) == "lend_work"
    assert leaf("sanc_disb", "fsanc", "Sanction Letter.pdf", only_syn) == "lend_final", "a person's upload"
    moved = {"moved": {"by": "a"}}
    assert leaf("sanc_disb", "x_1", "Sanction Letter.pdf", only_syn, meta=moved) == "lend_final"
    # the reader's own row, and the new folder code the model answers with, are re-homed too
    assert leaf("sanc_disb", "fsanc~x_1", "IAPL HDFC SL.pdf", only_syn) == "debt_sanction"
    assert leaf("lend_final", "x_1", "Sanction Letter.pdf", only_syn) == "debt_sanction"
    assert leaf("lend_monitor", "collect~x_1", "Repayment_Schedule.pdf", only_syn) == "debt_profile"
    # no deals known (a caller that did not ask): as before
    assert folders.place(_d("work", "x_1", "KFS.xlsm"))["leaf"] == "lend_work"


def test_board_meeting_minutes_are_a_board_resolution():
    page = ("SRICHAKRA POLYPLAST CERTIFIED TRUE COPY OF THE MINUTES OF THE 6th BOARD MEETING FOR FY "
            "2026-2027 OF THE BOARD OF DIRECTORS OF THE COMPANY HELD ON WEDNESDAY 23RD SEPTEMBER 2026 "
            "TO CONSIDER AND APPROVE THE AVAILMENT OF WORKING CAPITAL")
    assert folders.page_place(page, ["Srichakra Polyplast (India) Pvt. Ltd."])[:1] == ("kyc_borrower",)


@pytest.mark.asyncio
async def test_a_persons_tax_paper_filed_with_the_companys_moves_to_that_person(client: AsyncClient):
    """"M Srinivas FY2324 ITR Ack.pdf": the name says ITR, so the reader files it with the
    company's financial statements. Its page is made out to a person."""
    import json

    eid = await _entity(client)

    async def found(name, lines, ref, section):
        r = await client.post(f"/v1/entities/{eid}/documents/ingest", headers=ADMIN,
                              data={"kind": "email", "source_ref": ref, "account": "ravi@evamfinance.com",
                                    "meta": json.dumps({}), "section": section, "row": "itr"},
                              files={"file": (name, _text_pdf(lines), "application/pdf")})
        assert r.status_code == 201, r.text
        return r.json()["document"]

    person = ["Acknowledgement Number:303982130310724 Date of filing : 31-Jul-2024",
              "INDIAN INCOME TAX RETURN ACKNOWLEDGEMENT Assessment Year 2024-25",
              "PAN ABCPM1234K", "Name SRINIVAS CHAKRAVARTHY MIKKILINENI",
              "Address Flat 4, Jubilee Hills, Hyderabad", "Status Individual Form Number ITR-3",
              "Father's Name MIKKILINENI RAO  Date of Birth 01/07/1967"]
    d = await found("M Srinivas FY2324 ITR Ack.pdf", person, "w-1", "fin")
    assert d["section"] == "kyc_promoter" and d["slot_key"].startswith("pitr~x_"), d
    assert "a person's" in d["meta"]["placed_by"] and d["meta"]["whose_v"] == 1

    company = ["Acknowledgement Number:303982130310725 Date of filing : 31-Oct-2024",
               "INDIAN INCOME TAX RETURN ACKNOWLEDGEMENT Assessment Year 2024-25",
               "PAN AAOCS6150Q", "Name ACME STEELS PRIVATE LIMITED",
               "Address Plot 10, IDA Pashamylaram, Medak", "Status Pvt Company Form Number ITR-6"]
    c = await found("ACME ITR ACK FY2324.pdf", company, "w-2", "fin")
    assert c["section"] == "fin" and c["meta"]["whose_v"] == 1, "the company's own stays"


# --------------------------------------------------------------------------- release 426
# The file-by-file review of two companies on staging: whose paper a file is, from its name.
SRI_PEOPLE = ["Chandra Sekhar Reddy Gadi", "Gadi Chandra Sekhar Reddy", "Srinivas Chakravarthy Mikkilineni",
              "Venkata Paruchuri Ravindra", "Rajasekhar Yarlagadda"]
SRI_CO = ["Srichakra Polyplast (India) Pvt. Ltd."]


def test_one_person_has_one_name_however_it_was_written():
    from app.repositories import persons

    alias = persons.canonical([*SRI_PEOPLE, "Ajay Kumar Talwar", "Ajay K Talwar", "Namrata Talwar"])
    assert alias["Gadi Chandra Sekhar Reddy"] == alias["Chandra Sekhar Reddy Gadi"]
    assert alias["Ajay K Talwar"] == "Ajay Kumar Talwar"
    assert alias["Namrata Talwar"] == "Namrata Talwar", "a shared surname is not the same person"
    assert not persons.same("Sandhya Chhabra", "Vineet Chhabra")


@pytest.mark.parametrize("name,who", [
    ("GCSR ITR Computation FY2324.pdf", "Chandra Sekhar Reddy Gadi"),          # initials
    ("MSC PAN.pdf", "Srinivas Chakravarthy Mikkilineni"),
    ("PVR IT Ack FY2324.pdf", "Venkata Paruchuri Ravindra"),
    ("M Srinivas FY2324 ITR Ack.pdf", "Srinivas Chakravarthy Mikkilineni"),    # a name and an initial
    ("PV Ravindra ITR Ack FY2425.pdf", "Venkata Paruchuri Ravindra"),
    ("Y Rajsekhar Computation 2024-25.pdf", "Rajasekhar Yarlagadda"),          # misspelt
    ("Aadhaar Card - Chandrasekhar Reddy.jpg", "Chandra Sekhar Reddy Gadi"),   # run together
    ("Aadhaar Card - Ravindra.jpg", "Venkata Paruchuri Ravindra"),             # one name, nobody else's
    ("YRS Adhaar PAN.pdf", None),                                              # not his initials
    ("SCPPIPL PAN CARD NEW.pdf", None), ("Pancard - SRC.pdf", None),           # the company's
    ("IT Computation FY25.pdf", None), ("004 Directors Aadhar & Pan Proofs with sign.pdf", None),
    ("Copy of Data required - Srichakra Polyplast (2).xlsx", None),
])
def test_the_person_a_files_name_means(name, who):
    from app.repositories import persons

    known = sorted(set(persons.canonical(SRI_PEOPLE).values()))
    got = persons.match(name, known, SRI_CO)
    assert (got and persons.canonical([*SRI_PEOPLE])[got]) == (who and persons.canonical(SRI_PEOPLE)[who])


@pytest.mark.parametrize("name,who", [
    ("AJAY_KUMAR_TALWAR_PAN_CARD_new.pdf", "Ajay Kumar Talwar"),
    ("Computation-Sandhya Chhabra's _2023-2024.pdf", "Sandhya Chhabra"),
    ("Namrata_Talwar_New_PAN_Card.PDF", "Namrata Talwar"),
    ("Namrata_Madam_Aadhar_Card.pdf", None), ("MSC PAN.pdf", None),             # one name, or initials
    ("YRS Networth Data as on 31Mar2026.pdf", None), ("Networth_Format 2025.docx", None),
    ("Family Tree_Inframat.docx", None), ("Detail Sheet.xlsx", None), ("Directors_KYC.rar", None),
    # 429: Srichakra's Promoter KYC had a person called "Microsoft Excel Worksheet"
    ("New Microsoft Excel Worksheet.xlsx", None), ("Microsoft Excel Worksheet (2).xlsx", None),
    ("Microsoft Word Document.docx", None), ("WhatsApp Image 2026-12-01.jpeg", None),
])
def test_a_persons_name_spelt_out_in_a_files_name(name, who):
    from app.repositories import persons

    assert persons.from_name(name, ["Inframat Alloys Private Limited"]) == who


def test_a_promoters_papers_go_under_that_person_by_the_files_name():
    """Loose beside the folder "Ajay Kumar Talwar" sat AJAY_KUMAR_TALWAR_PAN_CARD_new.pdf (its
    scan reads badly); with the company's financial statements, "GCSR ITR Computation"; in
    Borrower KYC, "MSC PAN" and "PVR PAN Adhaar"."""
    docs = [_d("prom", "pnw~x_1", "Net worth.pdf", {"person_read": n}) for n in SRI_PEOPLE]
    people = folders.people_of(docs, SRI_CO)

    def where(section, slot, name, meta=None, **kw):
        got = folders.place(_d(section, slot, name, meta, **kw), DEALS, people)
        return got["leaf"], got.get("person")

    gadi = people["alias"]["Gadi Chandra Sekhar Reddy"]
    assert where("prom", "dirkyc~x_1", "GCSR Aadhar and PAN.pdf") == ("kyc_promoter", gadi)
    ravindra = "Venkata Paruchuri Ravindra"
    assert where("prom", "dirkyc~x_1", "Aadhaar Card - Ravindra.jpg") == ("kyc_promoter", ravindra)
    assert where("prom", "pnw~x_1", "YRS Networth Data as on 31Mar2026.pdf") == ("kyc_promoter", None)
    # the name read off the page still comes first, and both spellings are one folder
    assert where("prom", "pnw~x_1", "x.pdf", {"person_read": "Chandra Sekhar Reddy Gadi"})[1] == gadi
    # filed with the company's by its name: a person's
    assert where("fin", "itr~x_1", "GCSR ITR Computation FY2324.pdf") == ("kyc_promoter", gadi)
    read = {"person_read": "Gadi Chandra Sekhar Reddy"}
    assert where("fin", "itr~x_1", "document (3).pdf", read)[0] == "fin_stmt", "not a tax paper by its name"
    assert where("fin", "itr~x_1", "ITR ack.pdf", read) == ("kyc_promoter", gadi)
    assert where("kyc", "pan~x_1", "MSC PAN.pdf") == ("kyc_promoter", "Srinivas Chakravarthy Mikkilineni")
    assert where("kyc", "pan~x_1", "PVR PAN Adhaar.pdf") == ("kyc_promoter", ravindra)
    # an Aadhaar is never a company's, even when the name does not say whose it is
    assert where("kyc", "x_1", "YRS Adhaar PAN.pdf") == ("kyc_promoter", None)
    # the company's own stay, and so does what a person filed or accepted
    assert where("kyc", "pan~x_1", "SCPPIPL PAN CARD NEW.pdf")[0] == "kyc_borrower"
    assert where("fin", "itr~x_1", "SCPPIPL ITR ACK FY2324 AY2425.pdf")[0] == "fin_stmt"
    misread = {"person_read": "Srichakra Polyplast"}
    assert where("fin", "itr~x_1", "IT Computation FY25.pdf", misread)[0] == "fin_stmt"
    assert where("kyc", "pan", "MSC PAN.pdf")[0] == "kyc_borrower", "a person's upload"
    # 429: a program's name is nobody's — not off the file's name, not off its page
    assert where("prom", "pnw~x_1", "New Microsoft Excel Worksheet.xlsx") == ("kyc_promoter", None)
    office = {"person_read": "Microsoft Excel Worksheet"}
    assert where("prom", "pnw~x_1", "x.xlsx", office) == ("kyc_promoter", None)
    assert where("kyc", "pan~x_1", "MSC PAN.pdf", {"moved": {"by": "a"}})[0] == "kyc_borrower"
    # nobody known yet: a full name in the file's name is enough
    nobody = folders.people_of([], ["Inframat Alloys Private Limited"])
    got = folders.place(_d("prom", "dirkyc~x_1", "AJAY_KUMAR_TALWAR_PAN_CARD_new.pdf"), DEALS, nobody)
    assert got["person"] == "Ajay Kumar Talwar" and got["path"][-1] == "Ajay Kumar Talwar"
    # a caller that did not ask (no people): as before
    assert folders.place(_d("kyc", "pan~x_1", "MSC PAN.pdf"), DEALS)["leaf"] == "kyc_borrower"


def test_a_computation_is_the_assessees_whatever_bank_it_names():
    person = ("COMPUTATION OF INCOME\nName of the Assessee : M Srinivas Chakravarthy\n"
              "Father's Name : M.Rama Subba Rao\nStatus : Resident\n"
              "Address : #8-3-677/14 , Yellareddy Guda Hyderabad\n"
              "Bank Details : United Bank of India A/c No: 1473010035389\nComputation of Total Income")
    company = ("COMPUTATION OF INCOME\nName of the Assessee : Srichakra Polyplast (India) Private Limited\n"
               "Status : Private Limited Company\nPrevious Period ended : March 31st 2025\n"
               "Assessment Year : 2025 - 2026\nPAN Number : AAOCS6150Q\nComputation of Total Income")
    assert folders.page_place(person, SRI_CO)[:2] == ("kyc_promoter", "pitr")
    assert folders.page_place(company, SRI_CO)[:2] == ("fin_stmt", "itr")
    assert "person_read" not in folders.read_page(company), "a company is not a person"


def test_queries_and_board_papers_from_the_review():
    no_syn = {"Lending": [{"id": "L1", "started": datetime(2026, 8, 1)}], "Syndication": [],
              "AssetMonetisation": []}
    with_syn = {"Lending": [], "Syndication": [{"id": "S1", "started": datetime(2026, 9, 3)}]}
    q = _d("syn_query", "cquery~x_1", "Revert IndusInd.docx")
    assert folders.place(q, with_syn)["leaf"] == "syn_query"
    assert folders.place(q, no_syn)["leaf"] == "cust_corr", "no syndication: the customer's correspondence"
    assert folders.leaf_of("meet", "x_1", "Srichakra Godrej BR on Letterhead 2.pdf")[1] == "kyc_borrower"
    assert folders.leaf_of("meet", "x_1", "Discussion_INFRAMET.docx")[1] == "in_vox"
    assert folders.leaf_of("bank", "x_1", "Debtors ageing (as on 31.03.2026) Bank.xlsx")[1] == "op_stock"


def test_a_summary_cut_mid_word_is_shown_to_its_last_whole_word():
    """Staging, Dec 2026: "…and the corporate guarantee, and seeking corrected prope" — the
    summary column ends at 300 characters and the log showed the stump."""
    from app.api.folders import _whole

    said = ("Re: IndusInd Bank responded to the requests on its revised sanction, largely retaining "
            "terms, " + "and conditions " * 11 + "and the margins and seeking corrected property details")
    cut = said[:300]
    assert len(cut) == 300 and cut.endswith("seeking corrected pro")
    assert _whole(cut).endswith("and seeking corrected …") and len(_whole(cut)) < 300
    whole = "x" * 299 + "."
    assert _whole(whole) == whole and _whole("Short and whole") == "Short and whole" and _whole("") == ""
