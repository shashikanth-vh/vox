"""Release 389: zips filed before zips were opened are opened once, their documents
filed in their folders, the zip superseded by them; a locked zip stays for review."""

from __future__ import annotations

from typing import Any

import pytest

from app.docs.unzip_old import unzip_found
from tests.test_document_readers import FakeIngest
from tests.test_zip_meetings_sarvam import _zip

PDF = b"%PDF-1.4 " + b"y" * 200
STOCK = _zip({"Mar-25.pdf": PDF + b"mar", "Apr-25.pdf": PDF + b"apr"})
MIXED = _zip({"KYC/PAN card.pdf": PDF + b"pan", "scan_0001.pdf": PDF + b"scan"})
LOCKED = _zip({"x.pdf": PDF}, encrypt_flag=True)


class FakeRegister:
    def __init__(self) -> None:
        self.items = [
            {"id": "z1", "entity_id": "e-pulze", "company": ["Pulze Batteries"], "section": "monitor",
             "name": "Stock Statements.zip", "kind": "email", "path": None, "via": None, "status": "Pending"},
            {"id": "z2", "entity_id": "e-pulze", "company": ["Pulze Batteries"], "section": "From Drive",
             "name": "Docs.zip", "kind": "drive", "path": "Progressed Deals/Own Book/Pulze/Misc",
             "via": None, "status": "On File"},
            {"id": "z3", "entity_id": "e-pulze", "company": ["Pulze Batteries"], "section": "From email",
             "name": "Locked.zip", "kind": "email", "path": None, "via": None, "status": "Pending"},
            {"id": "p1", "entity_id": "e-pulze", "company": ["Pulze Batteries"], "section": "fin",
             "name": "Audited FY25.pdf", "kind": "email", "path": None, "via": None, "status": "Pending"},
        ]
        self.bytes = {"z1": STOCK, "z2": MIXED, "z3": LOCKED}
        self.marked: list[dict[str, Any]] = []

    async def found(self, tenant: str, after: str | None) -> dict[str, Any]:
        live = [i for i in self.items if i["status"] != "Superseded"]
        return {"items": live[:2] if after is None else live[2:], "next": "p" if after is None else None}

    async def content(self, tenant: str, doc_id: str) -> bytes:
        return self.bytes[doc_id]

    async def mark(self, tenant: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        self.marked += items
        for m in items:
            if m.get("documents"):
                next(i for i in self.items if i["id"] == m["id"])["status"] = "Superseded"
        return {"unpacked": sum(1 for m in items if m.get("documents"))}


@pytest.mark.asyncio
async def test_old_zips_are_opened_filed_by_folder_and_superseded():
    reg, ingest = FakeRegister(), FakeIngest()
    ingest.bytes[("e-pulze", PDF + b"mar")] = "doc-existing"       # March is already on file
    stats = await unzip_found("EVAM", reg.found, reg.content, ingest, reg.mark)
    assert stats["zips"] == 3 and stats["opened"] == 2 and stats["kept"] == 1 and stats["errors"] == 0
    assert stats["duplicates"] == 1, "what the company holds is linked, not copied"
    by = {c["filename"]: c for c in ingest.calls}
    # the zip's name says Stock statements: both months go to Monitoring
    assert by["Mar-25.pdf"]["section"] == by["Apr-25.pdf"]["section"] == "monitor"
    # from the team's Drive both are the team's filing: the KYC file in KYC, the scan
    # nothing places in "From Drive" — on file either way, no review
    assert by["PAN card.pdf"]["section"] == "kyc" and by["PAN card.pdf"]["meta"]["team_folder"] is True
    assert not by["scan_0001.pdf"]["section"] and by["scan_0001.pdf"]["meta"]["team_folder"] is True
    assert by["Mar-25.pdf"]["meta"]["unzipped_from"] == "z1"
    marks = {m["id"]: m for m in reg.marked}
    assert len(marks["z1"]["documents"]) == 2 and "kept" not in marks["z1"]
    assert "password" in marks["z3"]["kept"].lower() or "encrypt" in marks["z3"]["kept"].lower()
    assert "p1" not in marks, "a document that is not a zip is left alone"

    # run again: the opened zips are superseded; only the locked one is looked at again
    calls = len(ingest.calls)
    again = await unzip_found("EVAM", reg.found, reg.content, ingest, reg.mark)
    assert again["zips"] == 1 and again["kept"] == 1 and len(ingest.calls) == calls
