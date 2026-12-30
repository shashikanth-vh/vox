"""IRG versions: each finished grade kept, numbered, append-only, readable by whoever
can see the company — the IRG is a living grade, so its history is the point."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.asyncio


def _as(email: str, roles: str, uid: uuid.UUID | None = None) -> dict:
    h = {"X-User-Email": email, "X-User-Roles": roles}
    if uid:
        h["X-User-Id"] = str(uid)
    return h


ADMIN = _as("admin@evamfinance.com", "Admin")
CREDIT_HEAD = _as("credithead@evamfinance.com", "Credit Head")
STRANGER_RM = _as("stranger@evamfinance.com", "BDRM", uuid.uuid4())

MANIFEST = {"documents": [{"id": "d1", "name": "FY26 audited.pdf", "kind": "financial statements",
                           "checksum": "abc"}], "news": [], "lines": []}


def _body(eid: str, **over) -> dict:
    return {"entity_id": eid, "company": "Sunrise Agro", "rating": "AMBER", "score": 58.5,
            "confidence_pct": 72, "action": "Approve with conditions",
            "pillars": [{"key": "A", "name": "Financial strength", "score": 6, "available": True}],
            "report_md": "# IRG\n\nBody.", "qa": {"passed": True}, "manifest": MANIFEST,
            "fingerprint": "f" * 64, **over}


async def test_grades_are_numbered_and_listed_newest_first(client: AsyncClient):
    eid = (await client.post("/v1/entities", json={"code": "IRG-1", "legal_name": "Sunrise Agro"},
                             headers=ADMIN)).json()["id"]
    first = await client.post("/v1/irg-versions", json=_body(eid), headers=ADMIN)
    assert first.status_code == 201, first.text
    assert first.json()["version_no"] == 1 and first.json()["created_by"]
    second = await client.post("/v1/irg-versions", json=_body(eid, rating="RED", score=41),
                               headers=CREDIT_HEAD)
    # A Credit Head is read-only on clients but runs IRGs: they may record the grade.
    assert second.status_code == 201, second.text
    assert second.json()["version_no"] == 2

    hist = (await client.get(f"/v1/irg-versions?entity_id={eid}", headers=ADMIN)).json()["items"]
    assert [h["version_no"] for h in hist] == [2, 1]
    assert "report_md" not in hist[0] and "manifest" not in hist[0]   # summaries only
    latest = (await client.get(f"/v1/irg-versions/latest?entity_id={eid}", headers=CREDIT_HEAD)).json()
    assert latest["version_no"] == 2 and latest["rating"] == "RED" and latest["score"] == 41.0
    assert latest["manifest"] == MANIFEST and latest["report_md"].startswith("# IRG")
    one = (await client.get(f"/v1/irg-versions/{first.json()['id']}", headers=ADMIN)).json()
    assert one["version_no"] == 1 and one["manifest"] == MANIFEST


async def test_history_is_append_only_and_kept_from_outsiders(client: AsyncClient):
    eid = (await client.post("/v1/entities", json={"code": "IRG-2", "legal_name": "Kaveri"},
                             headers=ADMIN)).json()["id"]
    v = (await client.post("/v1/irg-versions", json=_body(eid, company="Kaveri"), headers=ADMIN)).json()
    assert (await client.put(f"/v1/irg-versions/{v['id']}", json={"rating": "GREEN"},
                             headers=ADMIN)).status_code in (404, 405)
    assert (await client.delete(f"/v1/irg-versions/{v['id']}", headers=ADMIN)).status_code in (404, 405)
    # A scoped RM with no tie to this company can neither record nor read its grades.
    assert (await client.post("/v1/irg-versions", json=_body(eid), headers=STRANGER_RM)).status_code == 403
    assert (await client.get(f"/v1/irg-versions?entity_id={eid}", headers=STRANGER_RM)).status_code == 403
    assert (await client.get(f"/v1/irg-versions/{v['id']}", headers=STRANGER_RM)).status_code == 403
    # No grade yet for a company: a plain 404, not an empty success.
    other = (await client.post("/v1/entities", json={"code": "IRG-3", "legal_name": "Nilgiri"},
                               headers=ADMIN)).json()["id"]
    assert (await client.get(f"/v1/irg-versions/latest?entity_id={other}", headers=ADMIN)).status_code == 404
    # A machine caller records nothing: a grade is always someone's.
    assert (await client.post("/v1/irg-versions", json=_body(eid))).status_code == 403


async def test_the_report_is_filed_in_the_companys_cipher_irg_folder(client: AsyncClient):
    """Release 429. A finished IRG was kept as a version and offered as a download; the
    Cipher › IRG folder made for it stayed empty. The Register files the report there with
    the version — as PRISM's own paper, so a Credit Head who cannot upload still gets it."""
    import base64
    import io
    import zipfile

    eid = (await client.post("/v1/entities", json={"code": "IRG-9", "legal_name": "Sunrise Agro"},
                             headers=ADMIN)).json()["id"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", "<w:document>IRG report for Sunrise Agro</w:document>")
    word = base64.b64encode(buf.getvalue()).decode()

    first = await client.post("/v1/irg-versions", json=_body(eid, report_docx_b64=word), headers=CREDIT_HEAD)
    assert first.status_code == 201, first.text
    assert first.json()["document_id"] and first.json()["filing_note"] is None
    # an older orchestrator sends no Word file: the report's text is filed instead
    second = await client.post("/v1/irg-versions", json=_body(eid, rating="RED", score=41), headers=ADMIN)
    assert second.json()["document_id"], second.text
    # no report at all: the version is kept and the reason is told
    third = await client.post("/v1/irg-versions", json=_body(eid, report_md=None), headers=ADMIN)
    assert third.status_code == 201 and third.json()["document_id"] is None
    assert "nothing was filed" in third.json()["filing_note"]

    docs = {d["id"]: d for d in (await client.get(f"/v1/entities/{eid}/documents", headers=ADMIN)).json()}
    one, two = docs[first.json()["document_id"]], docs[second.json()["document_id"]]
    assert one["section"] == "cipher_irg" and one["doc_type"] == "IRG" and one["status"] == "On File"
    assert one["title"].startswith("IRG v1 – AMBER (58.5) – ") and one["meta"]["irg_version"] == 1
    assert one["original_filename"].startswith("IRG v1 - Sunrise Agro - ")
    assert one["original_filename"].endswith(".docx")
    assert two["original_filename"].endswith(".md") and two["title"].startswith("IRG v2 – RED (41) – ")
    places = (await client.get(f"/v1/entities/{eid}/documents/places", headers=ADMIN)).json()["places"]
    assert places[one["id"]]["path"] == ["Evam Intelligence", "Cipher", "IRG"]
    # the folder lists a version as an entry only when it has no file
    rec = (await client.get(f"/v1/entities/{eid}/documents/records", headers=ADMIN)).json()["records"]
    assert [r["title"] for r in rec["cipher_irg"]] == ["IRG version 3: AMBER (58.5)"]
    # the history is unchanged
    hist = (await client.get(f"/v1/irg-versions?entity_id={eid}", headers=ADMIN)).json()["items"]
    assert [h["version_no"] for h in hist] == [3, 2, 1] and "report_docx_b64" not in hist[0]
