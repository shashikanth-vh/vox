"""One copy per company, by CONTENT (release 401).

The same document arrives with different bytes — saved again, downloaded again as "(2)",
mailed by one person and put in Drive by another. These pin: the ingest door and a
person's upload match by content; damaged PDFs are repaired; the clean-up folds copies
already on record into the best one (and a person can put one back); look-alike scans
and same-name versions are only SUGGESTED; a copy on another checklist row is left alone.
"""

from __future__ import annotations

import base64
import io
import json
import os
import random
import re
import shutil
import uuid
import zipfile

import pytest
from httpx import AsyncClient
from openpyxl import Workbook

from app.repositories import fingerprint

OCR = pytest.mark.skipif(not shutil.which("tesseract"), reason="no OCR engine installed")

ADMIN = {"X-User-Email": "admin@evamfinance.com", "X-User-Roles": "Admin"}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# ----------------------------------------------------------------------------- files
def _xlsx(rows: list[list], *, author: str = "a", saved: str = "2026-03-11T10:00:00") -> bytes:
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    wb.properties.creator = author          # different bytes, same cells
    buf = io.BytesIO()
    wb.save(buf)
    # openpyxl stamps "now" as the last-saved date: put the file's own date in
    src, out = zipfile.ZipFile(io.BytesIO(buf.getvalue())), io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "docProps/core.xml":
                data = re.sub(rb"(<dcterms:modified[^>]*>)[^<]+", rb"\g<1>" + (saved + "Z").encode(), data)
            z.writestr(item, data)
    return out.getvalue()


DEBT = [["Lender", "Facility", "Limit (Cr)"], ["HDFC Bank", "CC", 12.5], ["Yes Bank", "TL", 8]]


def _text_pdf(lines: list[str]) -> bytes:
    """A small, real PDF with extractable text."""
    content = "BT /F1 10 Tf 40 800 Td 12 TL " + " ".join(f"({ln}) Tj T*" for ln in lines) + " ET"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


GSTR = [f"GSTR-3B return for April 2026 line {i}: taxable value {1000 + i} integrated tax {180 + i}"
        for i in range(8)]


def _scan_pdf(seed: int, *, quality: int = 85, pages: int = 3, numbers: int | None = None,
              logo: bool = False) -> bytes:
    """A 'scanned' PDF: pages that are pictures (no text layer). The layout (boxes) comes
    from ``seed``; ``numbers`` (default: the seed) decides the figures printed in it — the
    same form filled in for another person or month keeps the layout, changes the numbers.
    ``logo`` puts one big shared emblem on every page."""
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 22) \
        if os.path.exists("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf") else ImageFont.load_default()
    # seeded, reproducible page noise for a test fixture — not cryptographic
    rnd, nrnd = random.Random(seed), random.Random(seed if numbers is None else numbers)  # noqa: S311
    imgs = []
    for _ in range(pages):
        im = Image.new("L", (1200, 1680), 255)
        d = ImageDraw.Draw(im)
        if logo:
            d.ellipse([350, 500, 850, 1000], outline=120, width=30)
        for row in range(14):
            y = 120 + row * 105
            d.rectangle([80, y, 80 + rnd.randrange(150, 400), y + 14], fill=rnd.randrange(0, 90))
            if numbers != 0:
                d.text((620, y - 8), f"{nrnd.randrange(10_000, 99_999_999):,}", font=font, fill=0)
                d.text((930, y - 8), f"{nrnd.randrange(10, 99)}-{nrnd.randrange(10, 99)}-2025",
                       font=font, fill=0)
        imgs.append(im.convert("RGB"))
    buf = io.BytesIO()
    imgs[0].save(buf, "PDF", save_all=True, append_images=imgs[1:], quality=quality, resolution=150)
    return buf.getvalue()


def _wrapped(pdf: bytes) -> bytes:
    return b"\xac\xed\x00\x05" + b"sr\x00\x10java.lang.Object" + b"\x00" * 40 + pdf + b"x\x00\x01"


# ----------------------------------------------------------------------------- helpers
async def _entity(client: AsyncClient) -> str:
    r = await client.post("/v1/entities", json={"code": f"DUP-{uuid.uuid4().hex[:6]}",
                                                "legal_name": "Duplicate Co"}, headers=ADMIN)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _ingest(client: AsyncClient, eid: str, body: bytes, name: str, *, kind: str, ref: str,
                  section: str | None = None, ctype: str = "application/pdf") -> dict:
    data = {"kind": kind, "source_ref": ref, "account": "ravi@evamfinance.com", "meta": json.dumps({})}
    if section:
        data["section"] = section
    r = await client.post(f"/v1/entities/{eid}/documents/ingest",
                          files={"file": (name, body, ctype)}, data=data, headers=ADMIN)
    assert r.status_code == 201, r.text
    return r.json()


async def _legacy(client: AsyncClient, eid: str, body: bytes, name: str, *, section: str,
                  slot: str, meta: dict | None = None, ctype: str = XLSX) -> str:
    """A document filed the old way (before release 401): no fingerprint yet."""
    r = await client.post(f"/v1/entities/{eid}/documents", headers=ADMIN, json={
        "title": name.rsplit(".", 1)[0], "section": section, "slot_key": slot,
        "original_filename": name, "content_type": ctype,
        "content_base64": base64.b64encode(body).decode(), "meta": meta or {}})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _docs(client: AsyncClient, eid: str) -> dict[str, dict]:
    r = await client.get(f"/v1/entities/{eid}/documents", params={"limit": 200}, headers=ADMIN)
    rows = r.json()
    rows = rows if isinstance(rows, list) else rows["items"]
    return {d["id"]: d for d in rows}


# ----------------------------------------------------------------------------- unit
def test_repair_unwraps_a_java_wrapped_pdf_and_strips_padding():
    pdf = _text_pdf(GSTR)
    fixed, how = fingerprint.repair(_wrapped(pdf))
    assert how == "unwrapped" and fixed.startswith(b"%PDF-") and fixed.rstrip().endswith(b"%%EOF")
    fixed2, how2 = fingerprint.repair(pdf + b"\x00" * 4096)
    assert how2 == "padding removed" and not fixed2.endswith(b"\x00")
    assert fingerprint.repair(pdf) == (pdf, None)
    assert fingerprint.repair(b"PK\x03\x04 not a pdf") == (b"PK\x03\x04 not a pdf", None)


def test_content_key_ignores_bytes_but_not_format_or_content():
    a = fingerprint.analyse(_xlsx(DEBT, author="x"), "Debt Profile.xlsx")
    b = fingerprint.analyse(_xlsx(DEBT, author="y"), "Debt Profile (2).xlsx")
    c = fingerprint.analyse(_xlsx([*DEBT[:2], ["Yes Bank", "TL", 9]]), "Debt Profile (3).xlsx")
    assert a["content_key"] and a["content_key"] == b["content_key"] != c["content_key"]
    p = fingerprint.analyse(_text_pdf(GSTR), "GSTR3B_042026.pdf")
    q = fingerprint.analyse(_wrapped(_text_pdf(GSTR)), "GSTR3B April 2026.pdf")
    assert p["content_key"] == q["content_key"] and q["repaired"] == "unwrapped"
    assert p["content_key"].startswith("pdf:") and a["content_key"].startswith("xlsx:")
    # a scan has no text: no key, a page print instead
    s = fingerprint.analyse(_scan_pdf(1), "document (8).pdf")
    assert s["content_key"] is None and s["scan"]["pages"] == 3 and len(s["scan"]["picks"]) == 3


def test_pages_are_compared_as_they_look_not_by_an_embedded_picture():
    same = fingerprint.scan_alike(fingerprint.analyse(_scan_pdf(7, quality=90), "a.pdf")["scan"],
                                  fingerprint.analyse(_scan_pdf(7, quality=40), "b.pdf")["scan"])
    other = fingerprint.scan_alike(fingerprint.analyse(_scan_pdf(7), "a.pdf")["scan"],
                                   fingerprint.analyse(_scan_pdf(8), "c.pdf")["scan"])
    assert same is not None and same >= fingerprint.SAME_SCAN
    assert other is not None and other < fingerprint.SAME_SCAN
    packed = fingerprint.pack_scan(fingerprint.analyse(_scan_pdf(7), "a.pdf")["scan"])
    assert fingerprint.unpack_scan(packed)["pages"] == 3


@OCR
def test_the_numbers_on_the_pages_tell_one_filled_in_form_from_another():
    a = fingerprint.analyse(_scan_pdf(5, quality=90, logo=True), "ITRV Reeta.pdf")["scan"]
    b = fingerprint.analyse(_scan_pdf(5, quality=60, logo=True), "ITRV Reeta (2).pdf")["scan"]
    c = fingerprint.analyse(_scan_pdf(5, numbers=99, logo=True), "ITRV Sandeep.pdf")["scan"]
    assert fingerprint.scan_alike(a, c) >= fingerprint.SAME_SCAN, "one form: the pages look the same"
    same, read = fingerprint.numbers_alike(a, b)
    assert same >= fingerprint.SAME_NUMBERS and read >= fingerprint.MIN_NUMBERS
    assert fingerprint.numbers_alike(a, c)[0] < 0.5, "another person's figures: not the same"


def test_name_key_drops_copy_marks_and_ignores_names_that_say_nothing():
    assert fingerprint.name_key("Debt Profile 31.03.2026 (2).xlsx") == fingerprint.name_key(
        "Debt Profile 31.03.2026.xlsx") == "debt profile 31 03 2026"
    assert fingerprint.name_key("Balance Sheet 2024-2025_compressed.pdf") == "balance sheet 2024 2025"
    assert fingerprint.name_key("document (8).pdf") is None
    assert fingerprint.name_key("New Microsoft Excel Worksheet.xlsx") is None


# ----------------------------------------------------------------------------- arriving
async def test_same_workbook_from_mail_and_drive_is_one_document(client: AsyncClient):
    eid = await _entity(client)
    first = await _ingest(client, eid, _xlsx(DEBT, author="mail"), "Debt Profile.xlsx",
                          kind="email", ref="email:m1:a1", section="bank", ctype=XLSX)
    again = await _ingest(client, eid, _xlsx(DEBT, author="drive"), "Debt Profile (2).xlsx",
                          kind="drive", ref="drive:f1:r1", ctype=XLSX)
    assert first["outcome"] == "new" and again["outcome"] == "duplicate"
    assert again["document"]["id"] == first["document"]["id"]
    kinds = {s["kind"] for s in again["document"]["meta"]["sources"]}
    assert kinds == {"email", "drive"}, "the one kept knows it came from both"


async def test_a_wrapped_itr_is_stored_repaired_and_matches_its_clean_copy(client: AsyncClient):
    eid = await _entity(client)
    pdf = _text_pdf(GSTR)
    first = await _ingest(client, eid, _wrapped(pdf), "ITR 2024-25.pdf", kind="email", ref="email:m2:a1",
                          section="fin")
    assert first["document"]["meta"]["repaired"] == "unwrapped"
    r = await client.get(f"/v1/documents/{first['document']['id']}/content", headers=ADMIN)
    assert r.status_code == 200 and r.content.startswith(b"%PDF-")
    clean = await _ingest(client, eid, pdf, "ITR_2024-25.pdf", kind="drive", ref="drive:f2:r1")
    assert clean["outcome"] == "duplicate" and clean["document"]["id"] == first["document"]["id"]


async def test_a_person_uploading_the_same_content_is_told_where_it_is(client: AsyncClient):
    eid = await _entity(client)
    r = await client.post(f"/v1/entities/{eid}/documents/upload", headers=ADMIN,
                          files={"file": ("Top 10 Customer.xlsx", _xlsx(DEBT, author="p"), XLSX)},
                          data={"section": "ops", "slot_key": "cust", "title": "Top customers"})
    assert r.status_code == 201, r.text
    r = await client.post(f"/v1/entities/{eid}/documents/upload", headers=ADMIN,
                          files={"file": ("Top 10 Customer (2).xlsx", _xlsx(DEBT, author="q"), XLSX)},
                          data={"section": "ops", "slot_key": "extra_1", "title": "again"})
    assert r.status_code == 409 and "same content" in r.text


# ----------------------------------------------------------------------------- clean-up
async def test_clean_up_folds_copies_into_the_best_one_and_a_person_can_put_one_back(client: AsyncClient):
    eid = await _entity(client)
    on_row = await _legacy(client, eid, _xlsx(DEBT, author="1"), "Debt Profile.xlsx",
                           section="bank", slot="soa")
    from_mail = await _legacy(client, eid, _xlsx(DEBT, author="2"), "Debt Profile (2).xlsx",
                              section="From email", slot="x_abc123",
                              meta={"sources": [{"kind": "email", "account": "ravi",
                                                 "label": "E-mail: debt"}]})
    from_drive = await _legacy(client, eid, _xlsx(DEBT, author="3"), "Debt Profile (3).xlsx",
                               section="From Drive", slot="x_def456",
                               meta={"sources": [{"kind": "drive", "label": "Drive: Clients/Dup"}]})
    other = await _legacy(client, eid, _xlsx([["Something", "else"], [1, 2]]), "Other.xlsx",
                          section="bank", slot="x_ghi789")

    r = await client.post("/v1/documents/duplicates/check", params={"entity_id": eid}, headers=ADMIN)
    assert r.status_code == 200, r.text
    assert r.json()["folded"] == 2 and r.json()["still_reading"] == 0
    docs = await _docs(client, eid)
    assert docs[on_row]["status"] == "On File", "the copy on the checklist row is the one kept"
    for cid in (from_mail, from_drive):
        assert docs[cid]["status"] == "Superseded" and docs[cid]["superseded_by"] == on_row
        assert docs[cid]["meta"]["duplicate"]["of"] == on_row
    assert {s["kind"] for s in docs[on_row]["meta"]["sources"]} == {"email", "drive"}
    assert docs[other]["status"] == "On File"

    company = (await client.get(f"/v1/documents/duplicates/company/{eid}", headers=ADMIN)).json()
    assert {f["id"] for f in company["folded"]} == {from_mail, from_drive}
    assert all(f["kept"]["id"] == on_row for f in company["folded"])

    r = await client.post(f"/v1/documents/{from_drive}/unfold", headers=ADMIN)
    assert r.status_code == 200 and r.json()["status"] == "On File"
    r = await client.post("/v1/documents/duplicates/check", params={"entity_id": eid}, headers=ADMIN)
    assert r.json()["folded"] == 0, "a copy a person put back is not folded again"
    assert (await _docs(client, eid))[from_drive]["status"] == "On File"

    overview = (await client.get("/v1/documents/duplicates/overview", headers=ADMIN)).json()
    mine = [i for i in overview["items"] if i["entity_id"] == eid]
    assert mine and mine[0]["folded"] == 1


async def test_clean_up_repairs_damaged_pdfs_on_record(client: AsyncClient):
    eid = await _entity(client)
    did = await _legacy(client, eid, _text_pdf(GSTR) + b"\x00" * 2048, "Net worth.pdf",
                        section="prom", slot="x_nw1", ctype="application/pdf")
    await client.post("/v1/documents/duplicates/check", params={"entity_id": eid}, headers=ADMIN)
    doc = (await _docs(client, eid))[did]
    assert doc["meta"]["repaired"] == "padding removed"
    body = (await client.get(f"/v1/documents/{did}/content", headers=ADMIN)).content
    assert not body.endswith(b"\x00") and body.rstrip().endswith(b"%%EOF")


async def test_a_copy_on_another_checklist_row_is_left_alone(client: AsyncClient):
    eid = await _entity(client)
    a = await _legacy(client, eid, _xlsx(DEBT, author="1"), "Debt.xlsx", section="bank", slot="soa")
    b = await _legacy(client, eid, _xlsx(DEBT, author="2"), "Debt copy.xlsx", section="bank", slot="sanc")
    r = await client.post("/v1/documents/duplicates/check", params={"entity_id": eid}, headers=ADMIN)
    assert r.json()["folded"] == 0
    docs = await _docs(client, eid)
    assert docs[a]["status"] == docs[b]["status"] == "On File"


@OCR
async def test_scans_are_copies_only_when_their_numbers_match(client: AsyncClient):
    eid = await _entity(client)
    pdf = "application/pdf"
    # one statement saved twice (re-compressed for e-mail): pages and numbers match
    big = await _legacy(client, eid, _scan_pdf(3, quality=95), "UBI Apr-25.pdf",
                        section="bank", slot="x_s1", ctype=pdf)
    small = await _legacy(client, eid, _scan_pdf(3, quality=60), "UBI Apr-25_compressed.pdf",
                          section="From Drive", slot="x_s2", ctype=pdf,
                          meta={"sources": [{"kind": "drive", "label": "Drive: x"}]})
    # the next month: same bank, same layout, other figures — a different document
    may = await _legacy(client, eid, _scan_pdf(3, numbers=77), "UBI May-25.pdf",
                        section="bank", slot="x_s3", ctype=pdf)
    # two people's ITR-Vs: one form with a big emblem, other figures — different documents
    r1 = await _legacy(client, eid, _scan_pdf(5, pages=1, logo=True), "ITRV Reeta AY 24-25.pdf",
                       section="prom", slot="x_r1", ctype=pdf)
    r2 = await _legacy(client, eid, _scan_pdf(5, pages=1, numbers=55, logo=True), "Sandeep ITRV AY 24-25.pdf",
                       section="prom", slot="x_r2", ctype=pdf)
    # the same name, pages alike, nothing readable on them: a person is asked
    q1 = await _legacy(client, eid, _scan_pdf(9, pages=2, numbers=0), "Site plan.pdf",
                       section="proj", slot="x_q1", ctype=pdf)
    q2 = await _legacy(client, eid, _scan_pdf(9, pages=2, numbers=0, quality=50), "Site plan (2).pdf",
                       section="proj", slot="x_q2", ctype=pdf)
    r = await client.post("/v1/documents/duplicates/check", params={"entity_id": eid}, headers=ADMIN)
    assert r.json()["folded"] == 1, "only the statement saved twice"
    docs = await _docs(client, eid)
    assert docs[small]["status"] == "Superseded" and docs[small]["superseded_by"] == big
    assert docs[small]["meta"]["duplicate"]["how"] == "same scan"
    assert all(docs[i]["status"] == "On File" for i in (may, r1, r2, q1, q2))

    check = (await client.get(f"/v1/documents/duplicates/company/{eid}", headers=ADMIN)).json()["check"]
    assert [{d["id"] for d in g["documents"]} for g in check] == [{q1, q2}], \
        "only the unreadable same-name pair"
    r = await client.post("/v1/documents/duplicates/keep", headers=ADMIN, json={"keep": q1, "remove": [q2]})
    assert r.status_code == 200, r.text
    after = (await client.get(f"/v1/documents/duplicates/company/{eid}", headers=ADMIN)).json()
    assert after["check"] == [] and {f["id"] for f in after["folded"]} == {small, q2}


async def test_duplicates_follow_the_company_scope(client: AsyncClient):
    eid = await _entity(client)
    analyst = {"X-User-Email": "an@evamfinance.com", "X-User-Roles": "Analyst"}
    r = await client.get("/v1/documents/duplicates/overview", headers=analyst)
    assert r.status_code == 403
    r = await client.get(f"/v1/documents/duplicates/company/{eid}", headers=analyst)
    assert r.status_code == 403


# ----------------------------------------------------------------------------- versions (release 403)
LONG = [["Lender", "Facility", "Limit"]] + [[f"Bank {i}", "CC", 10 + i] for i in range(20)]


def test_the_sketch_says_how_much_two_versions_share():
    a = fingerprint.analyse(_xlsx(LONG), "Debt.xlsx")
    b = fingerprint.analyse(_xlsx([*LONG[:-1], ["Bank 19", "CC", 99]]), "Debt (2).xlsx")
    c = fingerprint.analyse(_xlsx([["Something", "else", i] for i in range(20)]), "Debt (3).xlsx")
    assert a["modified"].startswith("2026-03-11")
    assert fingerprint.similarity(a["sig"], b["sig"]) > 0.85
    assert fingerprint.similarity(a["sig"], c["sig"]) < 0.2


async def test_unread_files_are_never_asked_about(client: AsyncClient):
    eid = await _entity(client)
    await _legacy(client, eid, _xlsx(DEBT, author="1"), "Password.xlsx", section="bank", slot="x_pw1")
    await _legacy(client, eid, _xlsx(DEBT, author="2"), "Password.xlsx", section="From Drive", slot="x_pw2")
    before = (await client.get(f"/v1/documents/duplicates/company/{eid}", headers=ADMIN)).json()
    assert before["check"] == [] and before["still_reading"] == 2, "not read yet: nothing to ask"
    r = (await client.post("/v1/documents/duplicates/check", params={"entity_id": eid}, headers=ADMIN)).json()
    assert r["folded"] == 1 and r["still_reading"] == 0, "once read, the exact copy is put away"
    after = (await client.get(f"/v1/documents/duplicates/company/{eid}", headers=ADMIN)).json()
    assert after["check"] == [] and len(after["folded"]) == 1


async def test_a_file_whose_content_differs_is_never_a_duplicate(client: AsyncClient):
    """Same name, different cells (an older version, another month): not a duplicate —
    never put away, never asked about."""
    eid = await _entity(client)
    a = await _legacy(client, eid, _xlsx(LONG, saved="2026-03-01T09:00:00"), "Pending Data.xlsx",
                      section="bank", slot="x_v1")
    b = await _legacy(client, eid, _xlsx([*LONG[:-1], ["Bank 19", "CC", 99]], saved="2026-03-20T09:00:00"),
                      "Pending Data (2).xlsx", section="bank", slot="x_v2")
    c = await _legacy(client, eid, _xlsx(LONG, saved="2026-04-01T09:00:00", author="z"),
                      "Pending Data (3).xlsx", section="From email", slot="x_v3")
    r = (await client.post("/v1/documents/duplicates/check", params={"entity_id": eid}, headers=ADMIN)).json()
    assert r["folded"] == 1, "only (3), which says exactly what the first says"
    docs = await _docs(client, eid)
    assert docs[c]["status"] == "Superseded" and docs[c]["meta"]["duplicate"]["how"] == "content"
    assert docs[a]["status"] == docs[b]["status"] == "On File"
    assert (await client.get(f"/v1/documents/duplicates/company/{eid}", headers=ADMIN)).json()["check"] == []


async def test_a_file_that_stops_the_reader_is_tried_three_times_then_left(client: AsyncClient, db_session):
    from sqlalchemy import text

    from app.repositories import dedupe

    eid = await _entity(client)
    did = await _legacy(client, eid, _xlsx(DEBT), "Hard.xlsx", section="bank", slot="x_h1")
    tid = (await db_session.execute(text("SELECT tenant_id FROM entities WHERE id = :e"),
                                    {"e": eid})).scalar()
    await db_session.execute(text("SELECT set_config('app.current_tenant', :t, true)"), {"t": str(tid)})
    for _ in range(3):
        ids = await dedupe.claim(db_session, tid, 500)
        assert uuid.UUID(did) in ids
        # the reader "stopped": the claim is never finished; make it look old
        await db_session.execute(text(
            "UPDATE documents SET meta = meta || "
            "jsonb_build_object('fp_claim', '2000-01-01T00:00:00+00:00') WHERE id = :i"),
            {"i": did})
    ids = await dedupe.claim(db_session, tid, 500)
    assert uuid.UUID(did) not in ids
    meta = (await db_session.execute(text("SELECT meta FROM documents WHERE id = :i"), {"i": did})).scalar()
    assert meta["fp_note"] == "could not be read" and "fp_claim" not in meta
    await db_session.rollback()


async def test_a_document_stored_before_prism_kept_details_is_read_too(client: AsyncClient, db_session):
    """Production's uploads up to release 369 have NO meta (NULL, not ``{}``). `meta ? key`
    on NULL is NULL, so the reader's "not being read by someone else" test left every one
    of them out: never fingerprinted, never named, never given its year."""
    from sqlalchemy import text

    from app.repositories import dedupe

    eid = await _entity(client)
    did = await _legacy(client, eid, _xlsx(DEBT), "Old upload.xlsx", section="bank", slot="x_old1")
    tid = (await db_session.execute(text("SELECT tenant_id FROM entities WHERE id = :e"),
                                    {"e": eid})).scalar()
    await db_session.execute(text("SELECT set_config('app.current_tenant', :t, true)"), {"t": str(tid)})
    await db_session.execute(text("UPDATE documents SET meta = NULL WHERE id = :i"), {"i": did})
    assert await dedupe.pending_count(db_session, tid, uuid.UUID(eid)) == 1
    assert uuid.UUID(did) in await dedupe.claim(db_session, tid, 500)
    await db_session.rollback()


async def test_0038_puts_back_what_prism_folded_as_the_same_scan_or_an_older_version(
        client: AsyncClient, db_session):
    import subprocess

    from sqlalchemy import text

    eid = await _entity(client)
    keep = await _legacy(client, eid, _xlsx(DEBT), "A.xlsx", section="bank", slot="x_m0")
    ids = {}
    for how, by in (("same scan", "PRISM"), ("older version", "PRISM"), ("content", "PRISM"),
                    ("same scan", "ravi")):
        ids[(how, by)] = await _legacy(client, eid, _xlsx([[how, by, 1]]), f"{how} {by}.xlsx", section="bank",
                                       slot=f"x_m{len(ids) + 1}")
        await db_session.execute(text(
            "UPDATE documents SET status = 'Superseded', superseded_by = CAST(:k AS uuid), meta = meta || "
            "jsonb_build_object('duplicate', jsonb_build_object('of', CAST(:k AS text), 'was', 'On File', "
            "'by', CAST(:by AS text), 'how', CAST(:how AS text))) WHERE id = CAST(:i AS uuid)"),
            {"k": keep, "by": by, "how": how, "i": ids[(how, by)]})
    await db_session.commit()
    root = os.path.dirname(os.path.dirname(__file__))
    for cmd in (["alembic", "downgrade", "0037"], ["alembic", "upgrade", "head"]):
        res = subprocess.run(cmd, env={**os.environ}, capture_output=True, cwd=root)
        assert res.returncode == 0, res.stderr.decode()[-1500:]
    docs = await _docs(client, eid)
    assert docs[ids[("same scan", "PRISM")]]["status"] == "On File"
    assert docs[ids[("older version", "PRISM")]]["status"] == "On File"
    assert docs[ids[("same scan", "PRISM")]]["meta"]["unfolded_by"] == "0038"
    assert docs[ids[("content", "PRISM")]]["status"] == "Superseded", "same content stays put away"
    assert docs[ids[("same scan", "ravi")]]["status"] == "Superseded", "a person's own choice stays"


# --------------------------------------------------------------------------- release 425
def test_the_day_a_copy_was_downloaded_is_not_part_of_what_it_says():
    """Two analysts download the same bank statement months apart: only "Statement
    Request/Download Date" differs (found on staging — both copies were kept)."""
    from app.repositories import fingerprint as fp

    body = ["ICICI BANK LIMITED", "Detailed Statement", "Name: ACME STEELS PRIVATE LIMITED",
            "Transaction Period: 01/04/2025 to 31/03/2026", "01/04/2025 NEFT INWARD 1,25,000.00 CR",
            "02/04/2025 RTGS OUTWARD 4,10,000.00 DR", "Closing balance 12,45,600.10"]
    april = fp.analyse(_text_pdf(["Statement Request/Download Date: 15/04/2026", *body]), "a.pdf")
    october = fp.analyse(_text_pdf(["Statement Request/Download Date: 23/10/2026", *body]), "b.pdf")
    assert april["content_key"] and april["content_key"] == october["content_key"]
    # a different period, or a different balance, is a different statement
    other = fp.analyse(_text_pdf(["Statement Request/Download Date: 23/10/2026", *body[:-1],
                                  "Closing balance 12,45,600.11"]), "c.pdf")
    assert other["content_key"] != april["content_key"]
    for stamp in ("Generated on 12-Apr-2026 10:42:11 AM IST", "Printed on: 2026-04-12 10:42",
                  "Downloaded at 3 May 2026, 09:15", "Statement Request/Download Date: 15/04/2026"):
        assert fp._stable(f"x {stamp} y").split() == ["x", "y"], stamp
    for kept in ("Date: 12/04/2026 Dear Sir", "for the period 01/04/2025 to 31/03/2026",
                 "Value Date 12/04/2026", "generation of power 12 MW in 2026", "print 3 pages 2025",
                 "Date of sanction 04-May-2026"):
        assert fp._stable(kept) == kept, kept


@pytest.mark.asyncio
async def test_the_same_statement_downloaded_twice_is_one_document(client: AsyncClient):
    eid = await _entity(client)
    body = ["HDFC BANK LTD", "STATEMENT OF ACCOUNT", "Account No 5020001234 for the period",
            "From 01/04/2025 To 30/09/2025", "Name: ACME STEELS PRIVATE LIMITED, Plot 10, Pashamylaram",
            "01/04/2025 NEFT INWARD FROM ORBIT TRADERS 1,25,000.00 CR",
            "02/04/2025 RTGS OUTWARD TO VISHAL METALS 4,10,000.00 DR",
            "05/04/2025 CASH DEPOSIT SELF 50,000.00 CR", "Closing balance 9,10,000.00"]
    april = _text_pdf(["Generated on 05/10/2025 11:02", *body])
    november = _text_pdf(["Generated on 19/11/2025 16:40", *body])
    one = await _ingest(client, eid, april, "HDFC Apr-Sep.pdf", kind="email", ref="s-1", section="bank")
    two = await _ingest(client, eid, november, "HDFC statement H1.pdf", kind="drive", ref="s-2",
                        section="bank")
    assert (one["outcome"], two["outcome"]) == ("new", "duplicate")
    assert two["document"]["id"] == one["document"]["id"]
