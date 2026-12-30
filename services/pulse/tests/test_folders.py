"""Kannan's thirteen Data Register folders (adopted 4 Dec 2026): the reader's rules, and
the one-time sort of every document the readers filed before."""

from __future__ import annotations

import pytest

from app.docs.classify import section_for
from app.docs.resort import resort, target_section


@pytest.mark.parametrize("name,folders,want", [
    # 01 Company KYC & Corporate Documents
    ("Company PAN.pdf", [], "kyc"), ("ROC filing 2025.pdf", [], "kyc"), ("PAS3 receipt.pdf", [], "kyc"),
    ("x.pdf", ["01 Company KYC & Corporate Documents"], "kyc"),
    # 02 Promoters & Management
    ("Promoter / Director KYC.pdf", [], "prom"), ("Aadhaar Ravi.jpg", [], "prom"),
    ("Promoter CIBIL.pdf", [], "prom"), ("Networth Certificate_Self Vijay sir.pdf", [], "prom"),
    ("x.pdf", ["02 Promoters & Management"], "prom"),
    # 03 Business & Operations
    ("Company profile.pdf", [], "ops"), ("Work order.pdf", [], "ops"),
    ("Top 10 customers.xlsx", [], "op_supcust"),      # a sure name: straight to its own folder
    ("x.pdf", ["03 Business & Operations"], "ops"),
    # 04 Financial Statements & Tax
    ("Audited FY25.pdf", [], "fin"), ("GSTR-3B Mar26.pdf", [], "fin"), ("TDS paid.xlsx", [], "fin"),
    ("x.pdf", ["04 Financial Statements & Tax"], "fin"),
    # 05 Banking & Existing Borrowings
    ("HDFC statement Apr-Sep.pdf", [], "bank"), ("Existing sanction letter SBI.pdf", [], "bank"),
    ("CIBIL consent.pdf", [], "bank"), ("Company CIBIL report.pdf", [], "bank"),
    ("x.pdf", ["05 Banking & Existing Borrowings"], "bank"),
    # 06 Projects, Assets & Security
    ("DPR 50MW.pdf", [], "proj"), ("Valuation report.pdf", [], "proj"),
    ("x.pdf", ["06 Projects, Assets & Security"], "proj"),
    # 07 Funding Requests & Transactions
    ("Term Sheet v3.docx", [], "deal"), ("Mandate letter.pdf", [], "deal"),
    ("x.pdf", ["07 Funding Requests & Transactions"], "deal"),
    # 08 Analyst Workings
    ("Financial model v4.xlsx", [], "work"), ("BSA report HDFC.pdf", [], "work"),
    ("x.pdf", ["08 Analyst Workings"], "work"),
    # 09 Credit Appraisal & Approvals
    ("Acme CAM.pdf", [], "cam"),
    ("Credit queries response.docx", [], "syn_query"),  # queries and replies: one home
    ("x.pdf", ["09 Credit Appraisal & Approvals"], "cam"),
    # 10 Sanctions, Agreements & Disbursements
    ("Loan agreement executed.pdf", [], "sanc_disb"), ("Disbursement request.pdf", [], "sanc_disb"),
    ("x.pdf", ["10 Sanctions, Agreements & Disbursements"], "sanc_disb"),
    # 11 Monitoring & Collections
    ("Stock Statement Sep.xlsx", [], "monitor"), ("Covenant compliance certificate.pdf", [], "monitor"),
    ("x.pdf", ["11 Monitoring & Collections"], "monitor"),
    # 12 General Correspondence & Clarifications, 13 Meetings & Meeting Records
    ("Clarification on GST.pdf", [], "corr"),
    ("x.pdf", ["12 General Correspondence & Clarifications"], "corr"),
    ("Minutes of meeting 3 Dec.pdf", [], "meet"), ("x.pdf", ["13 Meetings & Meeting Records"], "meet"),
    # the earlier six- and nine-folder names still read right
    ("x.pdf", ["05 Compliance & Bureau"], "fin"), ("x.pdf", ["06 Business & Project"], "proj"),
    ("x.pdf", ["07 Deal Documents"], "deal"),
    ("Shri Naveen Reddy Mandate Letter.pdf", [], "deal"),
    ("random.pdf", [], None),
])
def test_kannans_thirteen_folders(name, folders, want):
    assert section_for(name, folders) == want


def test_the_company_folder_is_not_read_as_a_kind_of_document():
    item = {"name": "AESPL CAM.pdf", "company": ["Aapaavani Environmental Solutions Private Limited"],
            "path": "Progressed Deals/Syndication/Aapaavani Environmental Solutions  Private Limited",
            "section": "From Drive"}
    assert target_section(item) == "cam", "a CAM, not 'proj' from the word Environmental"
    item = {"name": "scan_01.pdf", "company": ["Ovik Solar"], "path": "Clients/Ovik Solar/KYC/Individual KYC"}
    assert target_section(item) in ("kyc", "prom")
    # a Drive link in an e-mail: its path is not ours to read
    assert target_section({"name": "x.pdf", "path": "Their/Stock Statement",
                           "via": "link in an e-mail"}) is None
    assert target_section({"name": "Stock statement Oct.pdf"}) == "monitor"


@pytest.mark.asyncio
async def test_resort_moves_only_what_changes_and_pages_through_everything():
    pages = {None: {"items": [
        {"id": "1", "name": "Stock Statement Sep.xlsx", "section": "bank", "company": ["X"]},
        {"id": "2", "name": "random.pdf", "section": "From email", "company": ["X"]},
        {"id": "3", "name": "Term sheet.pdf", "section": "deal", "company": ["X"]},
    ], "next": "3"}, "3": {"items": [
        {"id": "4", "name": "Promoter KYC.pdf", "section": "kyc", "company": ["X"]},
    ], "next": None}}
    sent: list[list[dict]] = []

    async def found(tenant, after):
        return pages[after]

    async def move(tenant, moves):
        sent.append(moves)
        return {"moved": len(moves)}

    stats = await resort("EVAM", found, move, batch=1)
    assert stats == {"seen": 4, "moved": 2, "kept": 2}
    assert [m for b in sent for m in b] == [{"id": "1", "section": "monitor"}, {"id": "4", "section": "prom"}]


@pytest.mark.asyncio
async def test_progressed_deals_reads_as_companies_groups_and_containers(tmp_path):
    """Prateek's shared "Progressed Deals": Syndication and Own Book hold many companies
    (never "place all on one company"); Ovik Solar holds KYC, Financials, ITR, PPA… so it is
    ONE company waiting, not seventeen items; Sri Chakra is a group (it holds Srichakra
    Polyplast), its loose papers carry the group's guess; a stale entry leaves the list."""
    from app.drive import reader as driver
    from app.drive.google import FOLDER
    from app.mail.match import Firm
    from app.mail.store import MailStore
    from tests.test_document_readers import DriveGoogle, FakeDrive, FakeIngest
    from tests.test_mailbox import FakeRegister

    d = FakeDrive("prateek@evamfinance.com")
    d.add(None, "ROOTPROGRESSED", "Progressed Deals", FOLDER)
    d.add("ROOTPROGRESSED", "F-syn", "Syndication", FOLDER)
    d.add("ROOTPROGRESSED", "F-own", "Own Book", FOLDER)
    d.add("F-syn", "F-ovik", "Ovik Solar", FOLDER)
    for i, n in enumerate(["KYC", "Financials", "ITR", "PPA", "Bank Statement", "Networth Certificate",
                           "Bhagwati kripa Solar Mills Docs"]):
        d.add("F-ovik", f"F-ovik-{i}", n, FOLDER)
    d.add("F-syn", "F-dexler", "Dexler", FOLDER)
    d.add("F-syn", "F-indus", "Indus Assist", FOLDER)
    d.add("F-indus", "x-indus", "Audited FY25.pdf", data=b"%PDF indus")
    d.add("F-own", "F-sri", "Sri Chakra", FOLDER)
    d.add("F-sri", "F-srip", "Sri Chakra polyplast", FOLDER)
    d.add("F-srip", "x-srip", "GST certificate.pdf", data=b"%PDF src gst")
    d.add("F-sri", "x-sanc", "Evam_Sanction_Letter.pdf", data=b"%PDF evam sanction")
    d.add("F-own", "F-untitled", "Untitled folder", FOLDER)
    firms = [Firm(id="e-src", name="Srichakra Polyplast (India) Pvt. Ltd.",
                  legal_name="Srichakra Polyplast (India) Pvt Ltd"),
             Firm(id="e-srr", name="Srichakra Reclamations Private Limited",
                  legal_name="Srichakra Reclamations Pvt Ltd"),
             Firm(id="e-indus", name="IndusAssist Private Limited", legal_name="IndusAssist Private Limited")]
    store = MailStore(str(tmp_path / "mail.json"))
    reg, ingest = FakeRegister(firms), FakeIngest()
    dr = driver.DriveReader(store, DriveGoogle(d.owner, {}), d, reg.firms_fn, ingest, driver.DriveConfig(),
                            ["EVAM"])
    await dr.connect("EVAM", d.owner, "c", "https://drive.google.com/drive/folders/ROOTPROGRESSED")
    q = store.tenant("EVAM").setdefault("drive_queue", {})
    q["F-untitled"] = {"folder_id": "F-untitled", "owner": d.owner, "name": "Untitled folder",
                       "path": "Own Book/Untitled folder"}
    await dr.run_drive("EVAM", d.owner)
    q = store.tenant("EVAM")["drive_queue"]
    by_path = {e["path"]: e for e in q.values()}
    assert set(by_path) == {"Syndication/Ovik Solar", "Syndication/Dexler",
                            "Own Book/Sri Chakra/Evam_Sanction_Letter.pdf"}
    assert by_path["Syndication/Ovik Solar"]["under"] == "container"
    assert by_path["Syndication/Dexler"]["under"] == "container"
    sanc = by_path["Own Book/Sri Chakra/Evam_Sanction_Letter.pdf"]
    assert sanc["under"] == "group" and sanc["suggested"]["name"].startswith("Srichakra")
    filed = {c["filename"]: c["entity_id"] for c in ingest.calls}
    assert filed == {"Audited FY25.pdf": "e-indus", "GST certificate.pdf": "e-src"}, (
        "spacing no longer hides a company")
    # Own Book = Evam's lending; Syndication = platform deals: every item says which.
    assert by_path["Syndication/Ovik Solar"]["book"] == "syndication"
    assert sanc["book"] == "own_book"
    books = {c["filename"]: c["meta"].get("book") for c in ingest.calls}
    assert books == {"Audited FY25.pdf": "syndication", "GST certificate.pdf": "own_book"}

    # Connecting again with just Progressed Deals, "only": the other folders stop being read.
    d.add(None, "ROOTCAM", "CAM", FOLDER)
    rec = dr.drives("EVAM")[d.owner]
    rec["roots"].append({"id": "ROOTCAM", "name": "CAM", "drive_id": None, "link": None})
    await dr.connect("EVAM", d.owner, "c", "https://drive.google.com/drive/folders/ROOTPROGRESSED", only=True)
    assert [r["id"] for r in dr.drives("EVAM")[d.owner]["roots"]] == ["ROOTPROGRESSED"]
    await dr.connect("EVAM", d.owner, "c", "")          # a reconnect keeps what is read
    assert [r["id"] for r in dr.drives("EVAM")[d.owner]["roots"]] == ["ROOTPROGRESSED"]


def test_the_book_is_the_nearest_own_book_or_syndication_above():
    from app.drive.reader import book_of
    assert book_of(["Progressed Deals", "Own Book", "Sri Chakra"]) == "own_book"
    assert book_of(["Progressed Deals", "Syndication"]) == "syndication"
    assert book_of(["Client and related", "CAM"]) is None
