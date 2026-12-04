"""The ingest door: one copy per company, whatever the source.

The mailbox reader (attachments) and the Drive reader (customer folders) hand every file
to POST /v1/entities/{id}/documents/ingest. These pin its four answers — new, seen,
duplicate, version — the manual upload's refusal of a copy, and the duplicates report.
"""

from __future__ import annotations

import json
import uuid

import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.asyncio

ADMIN = {"X-User-Email": "admin@evamfinance.com", "X-User-Roles": "Admin"}


async def _entity(client: AsyncClient) -> str:
    r = await client.post("/v1/entities", json={"code": f"ING-{uuid.uuid4().hex[:6]}",
                                                "legal_name": "Ingest Co"}, headers=ADMIN)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _ingest(client: AsyncClient, eid: str, body: bytes, name: str, *, kind: str,
                  ref: str, item: str | None = None, account: str = "ravi@evamfinance.com",
                  section: str | None = None, meta: dict | None = None) -> dict:
    data = {"kind": kind, "source_ref": ref, "account": account,
            "meta": json.dumps(meta or {})}
    if item:
        data["item_key"] = item
    if section:
        data["section"] = section
    r = await client.post(f"/v1/entities/{eid}/documents/ingest",
                          files={"file": (name, body, "application/pdf")}, data=data,
                          headers=ADMIN)
    assert r.status_code == 201, r.text
    return r.json()


async def _live(client: AsyncClient, eid: str) -> list[dict]:
    r = await client.get(f"/v1/entities/{eid}/documents", params={"limit": 100}, headers=ADMIN)
    rows = r.json()
    rows = rows if isinstance(rows, list) else rows["items"]
    return [d for d in rows if d["status"] not in ("Superseded", "Removed", "Rejected")]


async def test_the_same_file_from_two_mailboxes_and_drive_is_one_document(client: AsyncClient):
    eid = await _entity(client)
    pdf = b"%PDF-1.4 FY25 audited financials"

    first = await _ingest(client, eid, pdf, "FY25 Audited.pdf", kind="email",
                          ref="email:msg1:att1", section="fin",
                          meta={"subject": "Financials", "from": "cfo@ingestco.in"})
    assert first["outcome"] == "new"
    doc = first["document"]
    assert doc["section"] == "fin" and doc["slot_key"].startswith("x_")
    assert doc["title"] == "FY25 Audited"

    # The same message read again (another pass, or a retry): nothing changes.
    again = await _ingest(client, eid, pdf, "FY25 Audited.pdf", kind="email", ref="email:msg1:att1")
    assert again["outcome"] == "seen" and again["document"]["id"] == doc["id"]

    # The same bytes in a colleague's mailbox, and saved in an analyst's Drive: linked.
    cc = await _ingest(client, eid, pdf, "FY25 Audited.pdf", kind="email", ref="email:msg1b:att1",
                       account="divya@evamfinance.com")
    drive = await _ingest(client, eid, pdf, "Audited FY25 final.pdf", kind="drive",
                          ref="drive:file9:rev1", item="drive:file9",
                          meta={"path": "Clients/Ingest Co/Financials"})
    assert cc["outcome"] == drive["outcome"] == "duplicate"
    assert cc["document"]["id"] == drive["document"]["id"] == doc["id"]

    live = await _live(client, eid)
    assert [d["id"] for d in live] == [doc["id"]], "one document, however many sources"
    kinds = {(s["kind"], s["account"]) for s in live[0]["meta"]["sources"]}
    assert kinds == {("email", "ravi@evamfinance.com"), ("email", "divya@evamfinance.com"),
                     ("drive", "ravi@evamfinance.com")}

    # A person uploading the same file is told where it already is.
    up = await client.post(f"/v1/entities/{eid}/documents/upload",
                           files={"file": ("copy.pdf", pdf, "application/pdf")},
                           data={"section": "fin", "slot_key": "af3", "title": "Audited"},
                           headers=ADMIN)
    assert up.status_code == 409, up.text
    assert "already on file" in up.text and "FY25 Audited" in up.text


async def test_an_edited_drive_file_is_a_new_version_not_a_second_document(client: AsyncClient):
    eid = await _entity(client)
    v1 = await _ingest(client, eid, b"%PDF CMA v1", "CMA.xlsx", kind="drive",
                       ref="drive:f1:r1", item="drive:f1", section="fin")
    v2 = await _ingest(client, eid, b"%PDF CMA v2", "CMA.xlsx", kind="drive",
                       ref="drive:f1:r2", item="drive:f1", section="fin")
    assert (v1["outcome"], v2["outcome"]) == ("new", "version")
    assert v2["document"]["slot_key"] == v1["document"]["slot_key"]
    live = await _live(client, eid)
    assert [d["id"] for d in live] == [v2["document"]["id"]]
    old = await client.get(f"/v1/documents/{v1['document']['id']}", headers=ADMIN)
    assert old.json()["status"] == "Superseded"
    assert old.json()["superseded_by"] == v2["document"]["id"]


async def test_a_removed_document_is_not_brought_back_by_another_source(client: AsyncClient):
    eid = await _entity(client)
    a = await _ingest(client, eid, b"%PDF stale note", "note.pdf", kind="email", ref="email:m:1")
    gone = await client.delete(f"/v1/documents/{a['document']['id']}", headers=ADMIN)
    assert gone.status_code == 204, gone.text
    b = await _ingest(client, eid, b"%PDF stale note", "note.pdf", kind="email", ref="email:m2:1",
                      account="divya@evamfinance.com")
    assert b["outcome"] == "duplicate" and b["document"]["id"] == a["document"]["id"]
    assert await _live(client, eid) == []


async def test_new_files_without_a_folder_land_in_from_email_or_from_drive(client: AsyncClient):
    eid = await _entity(client)
    e = await _ingest(client, eid, b"%PDF a", "a.pdf", kind="email", ref="email:x:1")
    d = await _ingest(client, eid, b"%PDF b", "b.pdf", kind="drive", ref="drive:y:1", item="drive:y")
    assert e["document"]["section"] == "From email"
    assert d["document"]["section"] == "From Drive"
    assert e["document"]["slot_key"] != d["document"]["slot_key"]


async def test_ingest_refuses_an_unknown_company_and_bad_input(client: AsyncClient):
    r = await client.post(f"/v1/entities/{uuid.uuid4()}/documents/ingest",
                          files={"file": ("a.pdf", b"x", "application/pdf")},
                          data={"kind": "email", "source_ref": "email:z:1"}, headers=ADMIN)
    assert r.status_code == 404
    eid = await _entity(client)
    r = await client.post(f"/v1/entities/{eid}/documents/ingest",
                          files={"file": ("a.pdf", b"x", "application/pdf")},
                          data={"kind": "fax", "source_ref": "z"}, headers=ADMIN)
    assert r.status_code == 422


async def test_the_duplicates_report_lists_copies_filed_before_dedup(client: AsyncClient):
    eid = await _entity(client)
    # Two copies registered directly (the path older data took), bypassing the check.
    for title in ("COI", "COI again"):
        r = await client.post(f"/v1/entities/{eid}/documents", json={
            "title": title, "content_base64": "JVBERi0xLjQgY29p", "section": "kyc"},
            headers=ADMIN)
        assert r.status_code == 201, r.text
    rep = await client.get("/v1/documents/duplicates", headers=ADMIN)
    assert rep.status_code == 200, rep.text
    mine = [g for g in rep.json()["groups"] if g["entity_id"] == eid]
    assert len(mine) == 1 and mine[0]["copies"] == 2
    assert {d["title"] for d in mine[0]["documents"]} == {"COI", "COI again"}
    analyst = {"X-User-Email": "a@evamfinance.com", "X-User-Roles": "Deal Analyst"}
    assert (await client.get("/v1/documents/duplicates", headers=analyst)).status_code == 403


async def test_a_reviewer_accepts_a_folder_of_found_files_at_once(client: AsyncClient):
    eid = await _entity(client)
    docs = [(await _ingest(client, eid, f"%PDF stock statement {i}".encode(), f"Stock {i}.pdf",
                           kind="drive", ref=f"drive:S{i}:v1", item=f"drive:S{i}", section="bank"))["document"]
            for i in range(3)]
    reviewer = {"X-User-Email": "prateek@evamfinance.com", "X-User-Roles": "Management"}
    r = await client.post("/v1/documents/validate-bulk", headers=reviewer,
                          json={"ids": [d["id"] for d in docs] + [str(uuid.uuid4())], "note": "checked folder"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["verified"] == 3 and body["skipped"] == [{"id": body["skipped"][0]["id"], "why": "not found"}]
    states = {d["status"] for d in await _live(client, eid)}
    assert states == {"Verified"}
    again = (await client.post("/v1/documents/validate-bulk", headers=reviewer,
                               json={"ids": [docs[0]["id"]]})).json()
    assert again["verified"] == 0 and again["skipped"][0]["why"] == "it is Verified"
    nobody = await client.post("/v1/documents/validate-bulk", json={"ids": [docs[0]["id"]]})
    assert nobody.status_code in (401, 403)


async def test_the_teams_drive_filing_is_on_file_without_review(client: AsyncClient):
    eid = await _entity(client)
    team = (await _ingest(client, eid, b"%PDF team drive file", "DPR.pdf", kind="drive",
                          ref="drive:T1:v1", item="drive:T1", meta={"path": "Clients/X", "team_folder": True}))
    assert team["document"]["meta"]["review"] == "team-drive"
    mail = (await _ingest(client, eid, b"%PDF from a customer", "KYC.pdf", kind="email", ref="email:m:1"))
    assert "review" not in (mail["document"]["meta"] or {})
    link = (await _ingest(client, eid, b"%PDF via a link", "CMA.pdf", kind="drive", ref="drive:L1:v1",
                          meta={"via": "link in an e-mail", "link": "https://drive"}))
    assert "review" not in (link["document"]["meta"] or {})
    # the customer's file is later found in the team's Drive too: the team filed it
    dup = (await _ingest(client, eid, b"%PDF from a customer", "KYC copy.pdf", kind="drive",
                         ref="drive:T2:v1", meta={"path": "Clients/X/KYC", "team_folder": True}))
    assert dup["outcome"] == "duplicate" and dup["document"]["meta"]["review"] == "team-drive"
