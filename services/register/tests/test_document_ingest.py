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
                  section: str | None = None, meta: dict | None = None, row: str | None = None) -> dict:
    data = {"kind": kind, "source_ref": ref, "account": account,
            "meta": json.dumps(meta or {})}
    if row:
        data["row"] = row
    if item:
        data["item_key"] = item
    if section:
        data["section"] = section
    r = await client.post(f"/v1/entities/{eid}/documents/ingest",
                          files={"file": (name, body, "application/pdf")}, data=data,
                          headers=ADMIN)
    assert r.status_code == 201, r.text
    return r.json()


async def _rows_sql(db_session, eid: str) -> dict[str, dict]:
    """Live documents read with plain SQL — for a check made while the schema is
    downgraded below the head (the API's model then has columns the table lacks)."""
    from sqlalchemy import text

    rows = (await db_session.execute(text(
        "SELECT id::text, section, meta FROM documents WHERE entity_id = :e AND deleted_at IS NULL "
        "AND status NOT IN ('Superseded', 'Removed', 'Rejected')"), {"e": eid})).all()
    return {i: {"id": i, "section": sec, "meta": meta} for i, sec, meta in rows}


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


async def test_a_drive_file_moved_to_another_company_is_never_filed_on_the_first(
        client: AsyncClient):
    """The same Drive file (item drive:f9) first filed for company A, then handed in for
    company B with changed bytes — it moved between customer folders. B gets its own new
    paper; A's copy stays live and untouched."""
    a, b = await _entity(client), await _entity(client)
    first = await _ingest(client, a, b"%PDF stock statement A", "Stock.pdf", kind="drive",
                          ref="drive:f9:r1", item="drive:f9", section="fin")
    moved = await _ingest(client, b, b"%PDF stock statement B", "Stock.pdf", kind="drive",
                          ref="drive:f9:r2", item="drive:f9", section="fin")
    assert (first["outcome"], moved["outcome"]) == ("new", "new")
    assert [d["id"] for d in await _live(client, a)] == [first["document"]["id"]]
    assert [d["id"] for d in await _live(client, b)] == [moved["document"]["id"]]


async def test_a_source_filed_for_another_company_is_refused_without_its_details(
        client: AsyncClient):
    """A source ref is unique across the tenant. Handed in again for a second company, it
    is refused with 409 and nothing of the first company's file comes back."""
    a, b = await _entity(client), await _entity(client)
    await _ingest(client, a, b"%PDF bank statement A", "Bank.pdf", kind="email",
                  ref="mail:t1:m1:0", section="bank")
    r = await client.post(f"/v1/entities/{b}/documents/ingest",
                          files={"file": ("Other.pdf", b"%PDF other", "application/pdf")},
                          data={"kind": "email", "source_ref": "mail:t1:m1:0",
                                "account": "ravi@evamfinance.com", "meta": "{}"},
                          headers=ADMIN)
    assert r.status_code == 409, r.text
    assert "Bank.pdf" not in r.text and a not in r.text
    assert await _live(client, b) == []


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
                           kind="drive", ref=f"drive:S{i}:v1", item=f"drive:S{i}",
                           section="bank"))["document"]
            for i in range(3)]
    reviewer = {"X-User-Email": "prateek@evamfinance.com", "X-User-Roles": "Management"}
    r = await client.post("/v1/documents/validate-bulk", headers=reviewer,
                          json={"ids": [d["id"] for d in docs] + [str(uuid.uuid4())],
                                "note": "checked folder"})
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
                          ref="drive:T1:v1", item="drive:T1",
                          meta={"path": "Clients/X", "team_folder": True}))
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


async def test_found_documents_are_listed_and_only_readers_files_move(client: AsyncClient):
    eid = await _entity(client)
    a = (await _ingest(client, eid, b"%PDF stock sep", "Stock Statement Sep.pdf", kind="drive",
                       ref="drive:S9:v1", meta={"path": "Clients/Ingest Co/Stock Statement"}))["document"]
    up = await client.post(f"/v1/entities/{eid}/documents/upload", headers=ADMIN,
                           files={"file": ("coi.pdf", b"%PDF coi", "application/pdf")},
                           data={"section": "kyc", "slot_key": "coi", "title": "COI"})
    assert up.status_code == 201, up.text
    page = (await client.get("/v1/documents/found", headers=ADMIN, params={"limit": 2000})).json()
    mine = [i for i in page["items"] if i["entity_id"] == eid]
    assert [i["name"] for i in mine] == ["Stock Statement Sep.pdf"], "a person's checklist file is not listed"
    assert mine[0]["path"] == "Clients/Ingest Co/Stock Statement" and "Ingest Co" in mine[0]["company"]
    r = (await client.post("/v1/documents/resection", headers=ADMIN, json={"moves": [
        {"id": a["id"], "section": "monitor"}, {"id": up.json()["id"], "section": "prom"}]})).json()
    assert r == {"moved": 1, "unchanged": 0, "not_movable": 1}
    bad = await client.post("/v1/documents/resection", headers=ADMIN,
                            json={"moves": [{"id": a["id"], "section": "Nowhere"}]})
    assert bad.status_code == 422
    rm = {"X-User-Email": "rm@evamfinance.com", "X-User-Roles": "BD RM"}
    assert (await client.get("/v1/documents/found", headers=rm)).status_code == 403


async def test_the_folder_migrations_move_every_file_with_its_row(client: AsyncClient, db_session):
    """0034 (nine folders) then 0035 (Kannan's thirteen), from the six-folder state:
    every file follows its checklist row, and nothing is left in a retired folder."""
    import os
    import subprocess

    eid = await _entity(client)

    async def up(name: str, section: str, slot: str) -> str:
        r = await client.post(f"/v1/entities/{eid}/documents/upload", headers=ADMIN,
                              files={"file": (name, f"%PDF {name}".encode(), "application/pdf")},
                              data={"section": section, "slot_key": slot, "title": name})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    ids = {"dir": await up("dir kyc.pdf", "kyc", "dirkyc"),
           "dir2": await up("dir kyc 2.pdf", "kyc", "dirkyc~2"),
           "gstr": await up("GSTR3B.pdf", "comp", "gstr"),
           "cibc": await up("CIBIL consent.pdf", "comp", "cibc"),
           "bureau": await up("Company CIBIL report.pdf", "comp", "a_bureau"),
           "roc": await up("ROC filing.pdf", "comp", "a_roc"),
           "tds": await up("TDS paid.pdf", "comp", "a_tds"),
           "coi": await up("coi.pdf", "kyc", "coi")}
    for body in ({"section": "KYC & Constitutional", "section_order": 1, "slot_key": "promoter_director_kyc",
                  "label": "Promoter / Director KYC", "is_required": True},
                 {"section": "Project & Technical", "section_order": 5, "slot_key": "project_report_dpr",
                  "label": "Project report / DPR", "is_required": True},
                 {"section": "Compliance & Bureau", "section_order": 4, "slot_key": "gst_returns",
                  "label": "GST returns — 12 months", "is_required": True},
                 {"section": "Compliance & Bureau", "section_order": 4, "slot_key": "cibil_consent",
                  "label": "CIBIL consent letter", "is_required": True}):
        r = await client.post("/v1/document-checklist", headers=ADMIN, json=body)
        assert r.status_code == 201, r.text
    root = os.path.dirname(os.path.dirname(__file__))
    for cmd in (["alembic", "downgrade", "0033"], ["alembic", "upgrade", "head"]):
        res = subprocess.run(cmd, env={**os.environ}, capture_output=True, cwd=root)
        assert res.returncode == 0, res.stderr.decode()[-1500:]
    docs = (await client.get(f"/v1/entities/{eid}/documents", headers=ADMIN, params={"limit": 100})).json()
    docs = docs if isinstance(docs, list) else docs["items"]
    where = {d["id"]: d["section"] for d in docs}
    assert {k: where[v] for k, v in ids.items()} == {
        "dir": "prom", "dir2": "prom", "gstr": "fin", "cibc": "bank", "bureau": "bank",
        "roc": "kyc", "tds": "fin", "coi": "kyc"}
    assert "comp" not in where.values(), "nothing is left in the retired folder"
    items = (await client.get("/v1/document-checklist", headers=ADMIN, params={"limit": 200})).json()
    items = items if isinstance(items, list) else items["items"]
    by = {i["slot_key"]: i for i in items}
    assert (by["promoter_director_kyc"]["section"] == "Promoters & Management"
            and by["promoter_director_kyc"]["is_required"])
    assert by["project_report_dpr"]["section"] == "Projects, Assets & Security"
    assert by["gst_returns"]["section"] == "Financial Statements & Tax" and by["gst_returns"]["is_required"]
    assert (by["cibil_consent"]["section"] == "Banking & Existing Borrowings"
            and by["cibil_consent"]["is_required"])
    assert (by["cam_document"]["section"] == "Credit Appraisal & Approvals"
            and not by["cam_document"]["is_required"])
    assert by["facility_agreements"]["section"] == "Sanctions, Agreements & Disbursements"
    assert by["facility_agreements"]["section_order"] == 10
    # and back: 0035 down returns the nine folders, with the files
    res = subprocess.run(["alembic", "downgrade", "0034"], env={**os.environ}, capture_output=True, cwd=root)
    assert res.returncode == 0, res.stderr.decode()[-1500:]
    try:
        where = {i: d["section"] for i, d in (await _rows_sql(db_session, eid)).items()}
        assert where[ids["gstr"]] == "comp" and where[ids["cibc"]] == "comp"
    finally:
        await db_session.rollback()
    res = subprocess.run(["alembic", "upgrade", "head"], env={**os.environ}, capture_output=True, cwd=root)
    assert res.returncode == 0, res.stderr.decode()[-1500:]


async def test_an_old_zip_is_read_back_and_superseded_by_its_documents(client: AsyncClient):
    eid = await _entity(client)
    z = (await _ingest(client, eid, b"PK\x03\x04 old zip bytes", "Stock Statements.zip", kind="email",
                       ref="email:old:zip"))["document"]
    inner = (await _ingest(client, eid, b"%PDF march stock", "Mar-25.pdf", kind="email",
                           ref=f"unzip:{z['id']}#a1", section="monitor"))["document"]
    locked = (await _ingest(client, eid, b"PK\x03\x04 locked", "Locked.zip", kind="email",
                            ref="email:old:locked"))["document"]
    up = await client.post(f"/v1/entities/{eid}/documents/upload", headers=ADMIN,
                           files={"file": ("coi.zip", b"PK person", "application/zip")},
                           data={"section": "kyc", "slot_key": "coi", "title": "COI"})
    r = await client.get(f"/v1/documents/{z['id']}/found-content", headers=ADMIN)
    assert r.status_code == 200 and r.content == b"PK\x03\x04 old zip bytes"
    assert (await client.get(f"/v1/documents/{up.json()['id']}/found-content",
                             headers=ADMIN)).status_code == 404, \
        "a person's checklist file is not the reader's"
    ans = (await client.post("/v1/documents/unpacked", headers=ADMIN, json={"items": [
        {"id": z["id"], "documents": [inner["id"]], "left_out": 0},
        {"id": locked["id"], "kept": "password-protected"},
        {"id": up.json()["id"], "documents": [inner["id"]]}]})).json()
    assert ans == {"unpacked": 1, "kept": 1, "not_found": 1}
    live = {d["id"]: d for d in await _live(client, eid)}
    assert z["id"] not in live and inner["id"] in live, "the zip leaves; what was inside stays"
    assert live[locked["id"]]["meta"]["kept_as_zip"] == "password-protected"
    again = (await client.post("/v1/documents/unpacked", headers=ADMIN, json={"items": [
        {"id": z["id"], "documents": [inner["id"]]}]})).json()
    assert again["unpacked"] == 0, "safe to repeat"
    found = (await client.get("/v1/documents/found", headers=ADMIN, params={"limit": 2000})).json()
    assert z["id"] not in {i["id"] for i in found["items"]}
    # a reviewer-only route: anyone else is refused
    who = {"X-User-Email": "a@evamfinance.com", "X-User-Roles": "Analyst"}
    assert (await client.post("/v1/documents/unpacked", headers=who,
                              json={"items": [{"id": z["id"], "kept": "x"}]})).status_code == 403


async def test_found_documents_go_on_their_row_placed_ones_on_file_unplaced_for_review(client: AsyncClient):
    for slot, label, order in (("coi", "Certificate of Incorporation", 0), ("pan", "Company PAN", 1)):
        r = await client.post("/v1/document-checklist", headers=ADMIN, json={
            "section": "Company KYC & Corporate Documents", "section_order": 1, "slot_key": slot,
            "label": label, "is_required": True, "sort_order": order})
        assert r.status_code == 201, r.text
    eid = await _entity(client)
    # placed by its name, on the COI row: on file, counts for the row
    coi = (await _ingest(client, eid, b"%PDF coi found", "Certificate of Incorporation.pdf", kind="email",
                         ref="email:c:1", section="kyc", row="coi",
                         meta={"placed": "name", "placed_by": "its name and folders"}))["document"]
    assert coi["slot_key"].startswith("coi~x_") and coi["meta"]["review"] == "placed"
    assert coi["meta"]["placed_by"] == "its name and folders"
    # a row from another folder is not used: loose in the folder
    odd = (await _ingest(client, eid, b"%PDF odd", "odd.pdf", kind="email", ref="email:c:2",
                         section="bank", row="coi"))["document"]
    assert odd["slot_key"].startswith("x_")
    # not placed (no folder, nothing read): waits for review
    unk = (await _ingest(client, eid, b"%PDF unknown", "scan_0001.pdf", kind="email",
                         ref="email:c:3"))["document"]
    assert unk["section"] == "From email" and "review" not in (unk["meta"] or {})
    # a found document that NOBODY placed on a required row does not complete it
    pan = (await _ingest(client, eid, b"%PDF pan found", "pan.pdf", kind="email", ref="email:c:4",
                         section="kyc", row="pan"))["document"]
    assert pan["slot_key"].startswith("pan~x_") and "review" not in (pan["meta"] or {})
    reg = (await client.get(f"/v1/entities/{eid}/data-register", headers=ADMIN)).json()
    items = {i["slot_key"]: i for sec in reg["sections"] for i in sec["items"]}
    assert items["coi"]["on_file"] is True and items["coi"]["count"] == 1
    assert items["pan"]["count"] == 1 and items["pan"]["on_file"] is False, \
        "found papers nobody placed or accepted never complete a required row"

    # the found list shows the row and the review mark; a move can add a row and mark it placed
    found = {i["id"]: i for i in (await client.get("/v1/documents/found", headers=ADMIN,
                                                   params={"limit": 2000})).json()["items"]}
    assert found[coi["id"]]["row"] == "coi" and found[coi["id"]]["review"] == "placed"
    assert found[odd["id"]]["row"] is None
    r = (await client.post("/v1/documents/resection", headers=ADMIN, json={"moves": [
        {"id": unk["id"], "section": "bank", "row": "bs12", "placed": "read the document (0.86)"},
        {"id": pan["id"], "section": "kyc", "row": "pan", "placed": "its name and folders"},
        {"id": odd["id"], "section": "bank"}]})).json()
    assert r["moved"] == 2, r
    live = {d["id"]: d for d in await _live(client, eid)}
    assert live[unk["id"]]["slot_key"].startswith("bs12~x_") and live[unk["id"]]["section"] == "bank"
    assert live[unk["id"]]["meta"]["review"] == "placed"
    assert live[pan["id"]]["meta"]["placed_by"] == "its name and folders"
    reg = (await client.get(f"/v1/entities/{eid}/data-register", headers=ADMIN)).json()
    assert {i["slot_key"]: i["on_file"] for sec in reg["sections"] for i in sec["items"]}["pan"] is True
    bad = await client.post("/v1/documents/resection", headers=ADMIN, json={"moves": [
        {"id": unk["id"], "section": "bank", "row": "stock"}]})
    assert bad.status_code == 422
    # back to loose in the folder: the row comes off
    await client.post("/v1/documents/resection", headers=ADMIN,
                      json={"moves": [{"id": unk["id"], "section": "bank"}]})
    live = {d["id"]: d for d in await _live(client, eid)}
    assert live[unk["id"]]["slot_key"].startswith("x_")


async def test_the_placed_list_and_periods(client: AsyncClient):
    eid = await _entity(client)
    a = (await _ingest(client, eid, b"%PDF hdfc apr-sep", "HDFC Apr-Sep 2025.pdf", kind="email",
                       ref="email:p:1", section="bank", row="bs12",
                       meta={"placed": "name", "placed_by": "its name and folders",
                             "period": {"from": "2025-04", "to": "2025-09"}}))["document"]
    assert a["meta"]["period"] == {"from": "2025-04", "to": "2025-09"}
    b = (await _ingest(client, eid, b"%PDF unknown p", "scan_9.pdf", kind="email",
                       ref="email:p:2"))["document"]
    placed = (await client.get("/v1/documents/placed", headers=ADMIN, params={"limit": 2000})).json()["items"]
    mine = {i["id"]: i for i in placed if i["entity_id"] == eid}
    assert set(mine) == {a["id"]}, "only what PRISM placed and nobody checked"
    assert mine[a["id"]]["row"] == "bs12" and mine[a["id"]]["period"]["from"] == "2025-04"
    assert (mine[a["id"]]["account"] == "ravi@evamfinance.com"
            and mine[a["id"]]["placed_by"] == "its name and folders")
    # a person moves it (placed again, by them), with a period read later
    (await client.post("/v1/documents/resection", headers=ADMIN, json={"moves": [
        {"id": a["id"], "section": "bank", "row": "soa", "placed": "moved by prateek@evamfinance.com",
         "period": {"from": "2025-04", "to": "2025-10"}},
        {"id": b["id"], "section": "bank", "period": {"from": "bad", "to": "2025-01"}}]})).json()
    live = {d["id"]: d for d in await _live(client, eid)}
    assert live[a["id"]]["slot_key"].startswith("soa~x_")
    assert live[a["id"]]["meta"]["placed_by"] == "moved by prateek@evamfinance.com"
    assert live[a["id"]]["meta"]["period"] == {"from": "2025-04", "to": "2025-10"}
    assert "period" not in (live[b["id"]]["meta"] or {}), "a malformed period is ignored"
    # accepted: it leaves the placed list
    reviewer = {"X-User-Email": "prateek@evamfinance.com", "X-User-Roles": "Management"}
    await client.post("/v1/documents/validate-bulk", headers=reviewer, json={"ids": [a["id"]]})
    placed = (await client.get("/v1/documents/placed", headers=ADMIN, params={"limit": 2000})).json()["items"]
    assert a["id"] not in {i["id"] for i in placed}


async def test_the_documents_explorer_lists_companies_and_searches_files(client: AsyncClient):
    a = await _entity(client)
    b = await _entity(client)
    await _ingest(client, a, b"%PDF stock mar", "Stock statement Mar-26.pdf", kind="email", ref="email:x:1",
                  section="monitor", row="stock", meta={"placed": "name"})
    await _ingest(client, a, b"%PDF unknown x", "scan_0001.pdf", kind="email", ref="email:x:2")
    await _ingest(client, b, b"%PDF audited b", "Audited FY25.pdf", kind="drive", ref="drive:x:3",
                  section="fin", meta={"path": "PD/Own Book/B", "team_folder": True})
    comps = (await client.get("/v1/documents/explorer/companies", headers=ADMIN)).json()["items"]
    mine = {c["entity_id"]: c for c in comps if c["entity_id"] in (a, b)}
    assert mine[a]["documents"] == 2 and mine[a]["needs_review"] == 1, "the placed one is on file"
    assert mine[a]["folders"] == {"monitor": 1, "From email": 1}
    assert mine[b]["documents"] == 1 and mine[b]["needs_review"] == 0 and mine[b]["folders"] == {"fin": 1}
    assert mine[a]["code"].startswith("ING-") and mine[a]["last_at"]
    # every company is listed (a company with nothing on file shows zero); ?all=false
    # keeps only those holding documents
    empty = await _entity(client)
    body = (await client.get("/v1/documents/explorer/companies", headers=ADMIN)).json()
    row = next(c for c in body["items"] if c["entity_id"] == empty)
    assert row["documents"] == 0 and row["folders"] == {} and body["with_documents"] >= 2
    assert body["items"][-1]["documents"] == 0 or all(c["documents"] for c in body["items"])
    only = (await client.get("/v1/documents/explorer/companies", headers=ADMIN,
                             params={"all": "false"})).json()
    assert empty not in {c["entity_id"] for c in only["items"]}

    hits = (await client.get("/v1/documents/explorer/search", headers=ADMIN,
                             params={"q": "stock mar"})).json()
    names = {(h["original_filename"], h["company_code"]) for h in hits["items"]}
    assert ("Stock statement Mar-26.pdf", mine[a]["code"]) in names and hits["complete"] is True
    review = (await client.get("/v1/documents/explorer/search", headers=ADMIN,
                               params={"needs_review": "true"})).json()["items"]
    assert "scan_0001.pdf" in {h["original_filename"] for h in review}
    assert "Stock statement Mar-26.pdf" not in {h["original_filename"] for h in review}
    # wildcards are literal
    none = (await client.get("/v1/documents/explorer/search", headers=ADMIN, params={"q": "%_%"})).json()
    assert none["items"] == []
    # the same rule as a company's own documents: a scoped desk (BDRM) sees only its own
    # companies; a role with no company access is refused; Deal Analyst reads all (READ)
    scoped = {"X-User-Email": "someone@evamfinance.com", "X-User-Roles": "BDRM"}
    r = await client.get("/v1/documents/explorer/companies", headers=scoped)
    assert r.status_code == 200 and not {c["entity_id"] for c in r.json()["items"]} & {a, b}
    r = await client.get("/v1/documents/explorer/search", headers=scoped, params={"q": "stock"})
    assert not {h["entity_id"] for h in r.json()["items"]} & {a, b}
    nobody = {"X-User-Email": "x@evamfinance.com", "X-User-Roles": "Analyst"}
    assert (await client.get("/v1/documents/explorer/companies", headers=nobody)).status_code == 403
    reader = {"X-User-Email": "da@evamfinance.com", "X-User-Roles": "Deal Analyst"}
    r = await client.get("/v1/documents/explorer/companies", headers=reader)
    assert {a, b} <= {c["entity_id"] for c in r.json()["items"]}


async def test_review_only_where_prism_is_unsure(client: AsyncClient, db_session):
    """Dec 2026: a person's upload and the team's own Drive filing are on file; a found
    mail document PRISM could not place waits. Migration 0036 marks the Drive files that
    release 390 had left waiting (and its downgrade takes back only those)."""
    import os
    import subprocess

    eid = await _entity(client)
    up = await client.post(f"/v1/entities/{eid}/documents/upload", headers=ADMIN,
                           files={"file": ("Sanction letter.pdf", b"%PDF person upload", "application/pdf")},
                           data={"section": "Sanction", "slot_key": "x_person1", "title": "Sanction letter"})
    assert up.status_code == 201, up.text
    drive = (await _ingest(client, eid, b"%PDF unsorted drive", "Aug-2024 to July-2025.pdf", kind="drive",
                           ref="drive:U1:v1",
                           meta={"path": "PD/Syndication/Enspar", "team_folder": True}))["document"]
    assert drive["meta"]["review"] == "team-drive" and drive["section"] == "From Drive"
    mail = (await _ingest(client, eid, b"%PDF unknown mail", "scan_77.pdf", kind="email",
                          ref="email:u:1"))["document"]
    # as release 390 filed an unplaced team-Drive file: waiting
    old = (await _ingest(client, eid, b"%PDF old drive", "Performance cert.pdf", kind="drive",
                         ref="drive:U2:v1",
                         meta={"path": "PD/Syndication/Enspar", "team_folder": False}))["document"]
    assert "review" not in (old["meta"] or {})

    comps = (await client.get("/v1/documents/explorer/companies", headers=ADMIN)).json()["items"]
    row = next(c for c in comps if c["entity_id"] == eid)
    assert row["documents"] == 4 and row["needs_review"] == 2, "the mail scan and the old Drive file"
    waiting = {h["id"] for h in (await client.get(
        "/v1/documents/explorer/search", headers=ADMIN,
        params={"needs_review": "true", "q": row["code"]})).json()["items"]}
    assert waiting == {mail["id"], old["id"]}

    root = os.path.dirname(os.path.dirname(__file__))
    for cmd in (["alembic", "downgrade", "0035"], ["alembic", "upgrade", "head"]):
        res = subprocess.run(cmd, env={**os.environ}, capture_output=True, cwd=root)
        assert res.returncode == 0, res.stderr.decode()[-1500:]
    row = next(c for c in (await client.get("/v1/documents/explorer/companies",
                                            headers=ADMIN)).json()["items"]
               if c["entity_id"] == eid)
    assert row["needs_review"] == 1, "0036: the old team-Drive file is on file; only the mail scan waits"
    res = subprocess.run(["alembic", "downgrade", "0035"], env={**os.environ}, capture_output=True, cwd=root)
    assert res.returncode == 0, res.stderr.decode()[-1500:]
    try:
        live = await _rows_sql(db_session, eid)
        assert "review" not in (live[old["id"]]["meta"] or {}), "the downgrade takes back what 0036 marked"
        assert live[drive["id"]]["meta"]["review"] == "team-drive", "and nothing else"
    finally:
        await db_session.rollback()
    res = subprocess.run(["alembic", "upgrade", "head"], env={**os.environ}, capture_output=True, cwd=root)
    assert res.returncode == 0, res.stderr.decode()[-1500:]


# --------------------------------------------------------------------------- release 425
# Production: every analyst's own mailbox is read (the same mail reaches several of them, as
# To or as CC) and every analyst's Drive shows the same shared customer folders.
TEAM = {"path": "Customers/Ingest Co/Bank Statements", "team_folder": True, "folder_placed": True}


async def test_everyones_mailbox_and_the_shared_drive_make_one_document_in_the_teams_folder(
        client: AsyncClient):
    eid = await _entity(client)
    pdf = b"%PDF-1.4 a statement nobody's rules can read"
    # the mail's own Message-ID keys the attachment: the same ref from every recipient's box
    ref = "email:9f2c1d7a55b04e6a8c3d1b20:0a1b2c3d4e5f"

    to = await _ingest(client, eid, pdf, "Scan_0031.pdf", kind="email", ref=ref,
                       account="ravi@evamfinance.com")
    assert to["outcome"] == "new" and to["document"]["section"] == "From email"
    cc = await _ingest(client, eid, pdf, "Scan_0031.pdf", kind="email", ref=ref,
                       account="divya@evamfinance.com")
    assert cc["outcome"] == "seen", "the CC'd copy is the same mail: nothing is filed or linked again"
    # forwarded inside the team (a new mail, the same attachment), then found in the shared
    # Drive folder through one analyst's Drive — and again through another's
    fwd = await _ingest(client, eid, pdf, "Scan_0031.pdf", kind="email",
                        ref="email:aaaa1d7a55b04e6a8c3d1b20:0a1b2c3d4e5f", account="kannan@evamfinance.com")
    d1 = await _ingest(client, eid, pdf, "HDFC Apr-Sep 2025.pdf", kind="drive", ref="drive:f77:v3",
                       item="drive:f77", account="ravi@evamfinance.com", section="bank", row="bs12",
                       meta=TEAM)
    d2 = await _ingest(client, eid, pdf, "HDFC Apr-Sep 2025.pdf", kind="drive", ref="drive:f77:v3",
                       item="drive:f77", account="divya@evamfinance.com", section="bank", row="bs12",
                       meta=TEAM)
    assert (fwd["outcome"], d1["outcome"], d2["outcome"]) == ("duplicate", "duplicate", "seen")

    live = await _live(client, eid)
    assert len(live) == 1, "five sightings, one document"
    doc = live[0]
    # it waited in "To be sorted"; the team's own folder says where it belongs
    assert doc["section"] == "bank" and doc["slot_key"].startswith("bs12~x_")
    assert doc["meta"]["review"] == "team-drive" and doc["meta"]["placed_by"] == "the team's Drive folder"
    assert {s["kind"] for s in doc["meta"]["sources"]} == {"email", "drive"}


async def test_the_teams_drive_folder_stands_over_a_place_worked_out_from_a_mailed_copy(
        client: AsyncClient):
    eid = await _entity(client)

    async def mailed(body: bytes, name: str, n: int, section: str, **meta) -> dict:
        got = await _ingest(client, eid, body, name, kind="email", ref=f"email:m{n}:a", section=section,
                            meta={"placed": "name", "placed_by": "its name and folders", **meta})
        return got["document"]

    async def on_drive(body: bytes, name: str, n: int, section: str, row: str | None = None, **meta) -> dict:
        got = await _ingest(client, eid, body, name, kind="drive", ref=f"drive:g{n}:v1", item=f"drive:g{n}",
                            section=section, row=row, meta=meta)
        assert got["outcome"] == "duplicate"
        return got["document"]

    # placed by its name from the mail; the team keeps it elsewhere
    a = await mailed(b"%PDF-1.4 a", "Sanction terms.pdf", 1, "bank")
    moved = await on_drive(b"%PDF-1.4 a", "Sanction terms.pdf", 1, "sanc_disb", "fsanc", **TEAM)
    assert moved["section"] == "sanc_disb"
    # loose in the company's Drive folder (no folder said where): only its name speaks, as the
    # mail's did — the first stands
    b = await mailed(b"%PDF-1.4 b", "Note.pdf", 2, "corr")
    loose = {"path": "Customers/Ingest Co", "team_folder": True, "folder_placed": False}
    assert (await on_drive(b"%PDF-1.4 b", "Note.pdf", 2, "deal", **loose))["section"] == "corr"
    # a person accepted it where it is, or moved it: nothing a reader finds later moves it
    c = await mailed(b"%PDF-1.4 c", "Profile.pdf", 3, "ops")
    r = await client.post(f"/v1/documents/{c['id']}/move", headers=ADMIN, json={"folder": "biz_profile"})
    assert r.status_code == 200, r.text
    assert (await on_drive(b"%PDF-1.4 c", "Profile.pdf", 3, "kyc", **TEAM))["section"] == "biz_profile"
    # and a file the team's Drive placed first is not moved by a copy that comes by mail
    d = await _ingest(client, eid, b"%PDF-1.4 d", "MOA.pdf", kind="drive", ref="drive:g4:v1", item="drive:g4",
                      section="kyc", row="moa", meta=TEAM)
    late = await _ingest(client, eid, b"%PDF-1.4 d", "document (4).pdf", kind="email", ref="email:m4:a",
                         section="fin", meta={"placed": "name"})
    assert late["outcome"] == "duplicate" and late["document"]["section"] == "kyc"
    assert len(await _live(client, eid)) == 4 and a["id"] != b["id"] != d["document"]["id"]


async def test_two_readers_handing_in_the_same_file_at_the_same_moment_file_it_once(client: AsyncClient):
    import asyncio

    eid = await _entity(client)
    pdf = b"%PDF-1.4 the same attachment, forwarded around"
    got = await asyncio.gather(*[
        _ingest(client, eid, pdf, "Term sheet.pdf", kind="email", ref=f"email:race{i}:a",
                account=f"analyst{i}@evamfinance.com") for i in range(8)])
    outcomes = sorted(g["outcome"] for g in got)
    assert outcomes == ["duplicate"] * 7 + ["new"], outcomes
    assert len({g["document"]["id"] for g in got}) == 1 and len(await _live(client, eid)) == 1


async def test_the_whole_desk_handing_in_one_paper_at_the_same_moment_makes_one_document(
        client: AsyncClient):
    """Release 439: everyone connects on the same day. The customer's mail went to one
    and was copied to five (one Message-ID, six mailboxes), two of them forwarded it on
    (new mails, the same attachment), and the file sits in the shared customer folder
    that all six Drives show. All of it arrives together."""
    import asyncio

    eid = await _entity(client)
    pdf = b"%PDF-1.4 sanction letter, as everyone received it"
    people = [f"analyst{i}@evamfinance.com" for i in range(6)]
    jobs = [_ingest(client, eid, pdf, "Sanction letter.pdf", kind="email",
                    ref="email:4be1c0de77aa41d2:0a1b2c3d4e5f", account=p) for p in people]
    jobs += [_ingest(client, eid, pdf, "Fwd Sanction letter.pdf", kind="email",
                     ref=f"email:fwd{i}:0a1b2c3d4e5f", account=people[i]) for i in range(2)]
    jobs += [_ingest(client, eid, pdf, "Sanction letter.pdf", kind="drive", ref="drive:sl1:v1",
                     item="drive:sl1", account=p, section="sanction", meta=TEAM) for p in people]
    got = await asyncio.gather(*jobs)
    assert len({g["document"]["id"] for g in got}) == 1
    assert sorted(g["outcome"] for g in got).count("new") == 1
    [doc] = await _live(client, eid)
    assert {s["kind"] for s in doc["meta"]["sources"]} == {"email", "drive"}
    # one mail, two forwards and one Drive file: four hand-ins were new to the Register,
    # the other ten were the same mail or the same Drive file in a colleague's account
    assert sorted(g["outcome"] for g in got).count("seen") == 10
    # and handed in again on the next pass, nothing changes
    again = await asyncio.gather(*[
        _ingest(client, eid, pdf, "Sanction letter.pdf", kind="drive", ref="drive:sl1:v1",
                item="drive:sl1", account=p, section="sanction", meta=TEAM) for p in people])
    assert {g["outcome"] for g in again} == {"seen"} and len(await _live(client, eid)) == 1
