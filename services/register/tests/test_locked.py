"""Release 440: files that need a password. PRISM opens a locked file with the password
the customer wrote in the mail (or one a person types), keeps the UNLOCKED COPY as the
document and the locked file behind it — and keeps the password nowhere."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import uuid
import zipfile

import msoffcrypto
from httpx import AsyncClient
from openpyxl import Workbook
from pypdf import PdfReader, PdfWriter
from sqlalchemy import text

from app.db.session import get_sessionmaker
from app.repositories import locked
from tests.test_duplicates import _text_pdf

ADMIN = {"X-User-Email": "admin@evamfinance.com", "X-User-Roles": "Admin"}
PW = "Stmt@4521"
# gst.txt zipped with `zip -P 'Zip#77'` (the ordinary zip lock)
ZIP = base64.b64decode(
    "UEsDBAoACQAAAK5wn12nJ4e9LQAAACEAAAAHABwAZ3N0LnR4dFVUCQADKGE2ayhhNmt1eAsAAQQAAAAABAAAAADkodjHlnl+"
    "uGBCmNOvhJ6jW4rnvA2l+EmR58VfHBlGpPv09HTKQcyLKI0i9ltQSwcIpyeHvS0AAAAhAAAAUEsBAh4DCgAJAAAArnCfXacn"
    "h70tAAAAIQAAAAcAGAAAAAAAAQAAAKSBAAAAAGdzdC50eHRVVAUAAyhhNmt1eAsAAQQAAAAABAAAAABQSwUGAAAAAAEAAQBN"
    "AAAAfgAAAAAA")


def _locked_pdf(lines: list[str], password: str = PW, algorithm: str = "AES-256") -> bytes:
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(_text_pdf(lines))))
    w.encrypt(password, algorithm=algorithm)
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def _locked_xlsx(password: str) -> bytes:
    wb = Workbook()
    wb.active["A1"] = "Debtors ageing"
    plain, out = io.BytesIO(), io.BytesIO()
    wb.save(plain)
    plain.seek(0)
    msoffcrypto.OfficeFile(plain).encrypt(password, out)
    return out.getvalue()


def test_a_locked_file_is_known_and_opens_only_with_its_password():
    for alg in ("RC4-128", "AES-128", "AES-256"):
        pdf = _locked_pdf(["Statement of account"], algorithm=alg)
        assert locked.kind_of(pdf, "stmt.pdf") == "pdf", alg
        assert locked.open_with(pdf, "stmt.pdf", "wrong") is None
        opened = locked.open_with(pdf, "stmt.pdf", PW)
        assert opened and not PdfReader(io.BytesIO(opened)).is_encrypted
        assert "Statement of account" in PdfReader(io.BytesIO(opened)).pages[0].extract_text()
    assert locked.kind_of(_text_pdf(["open"]), "a.pdf") is None

    # a PDF that only forbids printing opens without a password: not locked
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(_text_pdf(["no printing"]))))
    w.encrypt("", owner_password="owner", algorithm="AES-256")
    buf = io.BytesIO()
    w.write(buf)
    assert locked.kind_of(buf.getvalue(), "a.pdf") is None

    xlsx = _locked_xlsx("Age#2026")
    assert locked.kind_of(xlsx, "ageing.xlsx") == "office"
    assert locked.open_with(xlsx, "ageing.xlsx", "nope") is None
    assert (locked.open_with(xlsx, "ageing.xlsx", "Age#2026") or b"")[:2] == b"PK"

    assert locked.kind_of(ZIP, "papers.zip") == "zip"
    assert locked.open_with(ZIP, "papers.zip", "nope") is None
    opened = locked.open_with(ZIP, "papers.zip", "Zip#77")
    assert opened and zipfile.ZipFile(io.BytesIO(opened)).read("gst.txt").startswith(b"GSTIN")
    plain = io.BytesIO()
    with zipfile.ZipFile(plain, "w") as zf:
        zf.writestr("a.txt", "x")
    assert locked.kind_of(plain.getvalue(), "a.zip") is None


async def _entity(client: AsyncClient) -> str:
    r = await client.post("/v1/entities", json={"code": f"LCK-{uuid.uuid4().hex[:6]}",
                                                "legal_name": "Locked Co"}, headers=ADMIN)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _ingest(client: AsyncClient, eid: str, body: bytes, name: str, ref: str, *,
                  passwords: list[str] | None = None, account: str = "ravi@evamfinance.com") -> dict:
    data = {"kind": "email", "source_ref": ref, "account": account,
            "meta": json.dumps({"subject": "Bank statement", "from": "cfo@lockedco.in"})}
    if passwords is not None:
        data["passwords"] = json.dumps(passwords)
    r = await client.post(f"/v1/entities/{eid}/documents/ingest", headers=ADMIN, data=data,
                          files={"file": (name, body, "application/pdf")})
    assert r.status_code == 201, r.text
    return r.json()


async def _docs(client: AsyncClient, eid: str) -> list[dict]:
    r = await client.get(f"/v1/entities/{eid}/documents", params={"limit": 100}, headers=ADMIN)
    rows = r.json()
    return rows if isinstance(rows, list) else rows["items"]


def _live(rows: list[dict]) -> list[dict]:
    return [d for d in rows if d["status"] not in ("Superseded", "Removed", "Rejected")]


async def test_the_mails_password_opens_the_file_and_is_kept_nowhere(client: AsyncClient):
    eid = await _entity(client)
    code = uuid.uuid4().hex[:8]
    secret = f"Pw-{code}-Zq"
    pdf = _locked_pdf([f"Statement of account {code}", "HDFC Bank", "01 Apr 2026 to 30 Jun 2026"], secret)
    got = await _ingest(client, eid, pdf, "Statement.pdf", f"email:{code}:a",
                        passwords=["nottheone", secret])
    assert got["outcome"] == "new" and got["unlocked"] is True
    rows = await _docs(client, eid)
    [doc] = _live(rows)
    assert doc["id"] == got["document"]["id"] and not doc["meta"].get("locked")
    assert doc["meta"]["unlocked"]["how"] == "the password written in the mail"
    assert doc["meta"]["sources"][0]["kind"] == "email", "where it came from goes with the copy"
    [kept] = [d for d in rows if d["status"] == "Superseded"]
    assert kept["meta"]["locked"] == "pdf" and kept["id"] == doc["meta"]["unlocked"]["locked_copy"]
    # what people open is readable
    r = await client.get(f"/v1/documents/{doc['id']}/content", headers=ADMIN)
    assert r.status_code == 200 and not PdfReader(io.BytesIO(r.content)).is_encrypted
    # the password is in no row of the documents, their sources or the audit trail
    async with get_sessionmaker()() as session:
        tables = [r[0] for r in await session.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"))]
        assert {"documents", "document_sources", "audit_log"} <= set(tables)
        for table in tables:
            hit = (await session.execute(text(
                f'SELECT count(*) FROM "{table}" t WHERE t::text LIKE :p'),  # noqa: S608 - the schema's own names
                {"p": f"%{secret}%"})).scalar()
            assert hit == 0, table


async def test_a_file_that_stays_locked_is_marked_and_opened_when_the_password_comes(client: AsyncClient):
    eid = await _entity(client)
    code = uuid.uuid4().hex[:8]
    pdf = _locked_pdf([f"Income tax return {code}", "Assessment year 2026-27"])
    a = await _ingest(client, eid, pdf, "ITR.pdf", f"email:{code}:a", passwords=["wrong1", "wrong2"])
    assert a["outcome"] == "new" and "unlocked" not in a and a["document"]["meta"]["locked"] == "pdf"
    # the same file in a colleague's mailbox, whose copy of the thread has the password
    b = await _ingest(client, eid, pdf, "ITR.pdf", f"email:{code}:b", passwords=[PW],
                      account="divya@evamfinance.com")
    assert b["outcome"] == "duplicate" and b["unlocked"] is True
    # and later copies of the locked file lead to the unlocked one: still one document
    c = await _ingest(client, eid, pdf, "ITR (1).pdf", f"email:{code}:c")
    d = await _ingest(client, eid, pdf, "ITR.pdf", f"email:{code}:a", passwords=[PW])
    assert (c["outcome"], d["outcome"]) == ("duplicate", "seen")
    assert c["document"]["id"] == d["document"]["id"] == b["document"]["id"]
    assert len(_live(await _docs(client, eid))) == 1


async def test_a_person_types_the_password(client: AsyncClient):
    eid = await _entity(client)
    code = uuid.uuid4().hex[:8]
    r = await client.post(f"/v1/entities/{eid}/documents/upload", headers=ADMIN,
                          files={"file": ("Sanction letter.pdf", _locked_pdf([f"Sanction letter {code}"]),
                                          "application/pdf")},
                          data={"slot_key": "x_sl", "section": "sanction", "title": "Sanction letter"})
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["meta"]["locked"] == "pdf", "a locked file uploaded from the screen is marked too"
    r = await client.post(f"/v1/documents/{doc['id']}/unlock", headers=ADMIN, json={"password": "guess"})
    assert r.status_code == 422 and "does not open" in r.text
    r = await client.post(f"/v1/documents/{doc['id']}/unlock", headers=ADMIN, json={"password": PW})
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["locked_copy"] == doc["id"] and new["id"] != doc["id"] and new["section"] == "sanction"
    [live] = _live(await _docs(client, eid))
    assert live["id"] == new["id"] and live["slot_key"] == "x_sl"
    assert "typed by" in live["meta"]["unlocked"]["how"]
    r = await client.post(f"/v1/documents/{new['id']}/unlock", headers=ADMIN, json={"password": PW})
    assert r.status_code == 422 and "not locked" in r.text


async def test_a_locked_file_stored_before_this_release_is_marked_and_can_be_unlocked(
        client: AsyncClient, db_session):
    """Everything on production's record was stored before locked files were marked (and
    with no meta at all). The background reader marks it; and a person can unlock it even
    before the reader has come to it."""
    from sqlalchemy import text

    from app.models import Document
    from app.repositories import dedupe

    eid = await _entity(client)
    ids = []
    for n in range(2):
        r = await client.post(f"/v1/entities/{eid}/documents/upload", headers=ADMIN,
                              files={"file": (f"Old statement {n}.pdf",
                                              _locked_pdf([f"Old statement {n} {uuid.uuid4().hex}"]),
                                              "application/pdf")},
                              data={"slot_key": f"x_old{n}", "section": "bank",
                                    "title": f"Old statement {n}"})
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    tid = (await db_session.execute(text("SELECT tenant_id FROM entities WHERE id = :e"),
                                    {"e": eid})).scalar()
    await db_session.execute(text("SELECT set_config('app.current_tenant', :t, true)"), {"t": str(tid)})
    await db_session.execute(text("UPDATE documents SET meta = NULL WHERE id = ANY(:i)"),
                             {"i": [uuid.UUID(i) for i in ids]})
    await db_session.commit()
    # 1) the reader comes to the first one
    await db_session.execute(text("SELECT set_config('app.current_tenant', :t, true)"), {"t": str(tid)})
    d = await db_session.get(Document, uuid.UUID(ids[0]))
    await dedupe.read_one(db_session, tid, d)
    await db_session.commit()
    rows = {x["id"]: x for x in await _docs(client, eid)}
    assert rows[ids[0]]["meta"]["locked"] == "pdf"
    assert not (rows[ids[1]]["meta"] or {}).get("locked")
    # 2) a person unlocks the second one before the reader has seen it
    r = await client.post(f"/v1/documents/{ids[1]}/unlock", headers=ADMIN, json={"password": "guess"})
    assert r.status_code == 422 and "does not open" in r.text
    r = await client.post(f"/v1/documents/{ids[1]}/unlock", headers=ADMIN, json={"password": PW})
    assert r.status_code == 200, r.text
    assert r.json()["locked_copy"] == ids[1]


async def test_an_unlocked_copy_the_company_already_holds_is_not_filed_twice(client: AsyncClient):
    eid = await _entity(client)
    code = uuid.uuid4().hex[:8]
    lines = [f"Audited balance sheet {code}", "For the year ended 31 March 2026",
             *[f"Schedule {i}: fixed assets, receivables and borrowings of the company {4500 + i}"
               for i in range(8)]]
    first = await _ingest(client, eid, _text_pdf(lines), "Balance sheet.pdf", f"email:{code}:open")
    got = await _ingest(client, eid, _locked_pdf(lines), "Balance sheet (locked).pdf",
                        f"email:{code}:lock", passwords=[PW])
    assert got["unlocked"] is True and got["document"]["id"] == first["document"]["id"]
    assert len(_live(await _docs(client, eid))) == 1


async def test_everyone_handing_in_the_locked_file_and_its_password_together_makes_one(client: AsyncClient):
    eid = await _entity(client)
    code = uuid.uuid4().hex[:8]
    pdf = _locked_pdf([f"Statement {code}", "ICICI Bank"])
    got = await asyncio.gather(*[
        _ingest(client, eid, pdf, "Statement.pdf", f"email:{code}:{i}", passwords=[PW],
                account=f"analyst{i}@evamfinance.com") for i in range(6)])
    assert len({g["document"]["id"] for g in got}) == 1
    [live] = _live(await _docs(client, eid))
    assert not live["meta"].get("locked") and live["meta"]["unlocked"]
