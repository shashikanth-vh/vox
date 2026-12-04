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
    ("Company profile.pdf", [], "ops"), ("Work order.pdf", [], "ops"), ("Top 10 customers.xlsx", [], "ops"),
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
    ("Acme CAM.pdf", [], "cam"), ("Credit queries response.docx", [], "cam"),
    ("x.pdf", ["09 Credit Appraisal & Approvals"], "cam"),
    # 10 Sanctions, Agreements & Disbursements
    ("Loan agreement executed.pdf", [], "sanc_disb"), ("Disbursement request.pdf", [], "sanc_disb"),
    ("x.pdf", ["10 Sanctions, Agreements & Disbursements"], "sanc_disb"),
    # 11 Monitoring & Collections
    ("Stock Statement Sep.xlsx", [], "monitor"), ("Covenant compliance certificate.pdf", [], "monitor"),
    ("x.pdf", ["11 Monitoring & Collections"], "monitor"),
    # 12 General Correspondence & Clarifications, 13 Meetings & Meeting Records
    ("Clarification on GST.pdf", [], "corr"), ("x.pdf", ["12 General Correspondence & Clarifications"], "corr"),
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
    assert target_section({"name": "x.pdf", "path": "Their/Stock Statement", "via": "link in an e-mail"}) is None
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
