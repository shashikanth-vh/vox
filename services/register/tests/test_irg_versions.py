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
