"""The nine Data Register folders (Dec 2026): the reader's rules, and the one-time sort
of every document the readers filed before."""

from __future__ import annotations

import pytest

from app.docs.classify import section_for
from app.docs.resort import resort, target_section


@pytest.mark.parametrize("name,folders,want", [
    ("Promoter / Director KYC.pdf", [], "prom"),
    ("Aadhaar Ravi.jpg", [], "prom"),
    ("Networth Certificate_Self Vijay sir.pdf", [], "prom"),
    ("Company PAN.pdf", [], "kyc"),
    ("x.pdf", ["02 Promoters & Management"], "prom"),
    ("HDFC statement Apr-Sep.pdf", [], "bank"),
    ("Existing sanction letter SBI.pdf", [], "bank"),
    ("Loan agreement executed.pdf", [], "sanc_disb"),
    ("Disbursement request.pdf", [], "sanc_disb"),
    ("x.pdf", ["08 Sanction, Agreements & Disbursement"], "sanc_disb"),
    ("x.pdf", ["10 Sanctions, Agreements & Disbursements"], "sanc_disb"),
    ("Stock Statement Sep.xlsx", [], "monitor"),
    ("Covenant compliance certificate.pdf", [], "monitor"),
    ("x.pdf", ["09 Monitoring & Collections"], "monitor"),
    ("Work order.pdf", [], "proj"),
    ("x.pdf", ["06 Business & Project"], "proj"),
    ("x.pdf", ["Business & Operations"], "proj"),
    ("Term Sheet v3.docx", [], "deal"),
    ("CIBIL consent.pdf", [], "comp"),
    ("random.pdf", [], None),
])
def test_the_nine_folders(name, folders, want):
    assert section_for(name, folders) == want


def test_the_company_folder_is_not_read_as_a_kind_of_document():
    item = {"name": "AESPL CAM.pdf", "company": ["Aapaavani Environmental Solutions Private Limited"],
            "path": "Progressed Deals/Syndication/Aapaavani Environmental Solutions  Private Limited",
            "section": "From Drive"}
    assert target_section(item) == "deal", "not 'proj' from the word Environmental"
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
