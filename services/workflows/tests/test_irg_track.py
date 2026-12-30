"""A living IRG (Dec 2026): each grade kept with what it was built from; Company 360 is
told what changed since, which changes can move the grade, and what data is due. Who
starts a regrade does not change — a person, one company per click."""

from __future__ import annotations

from datetime import date

import httpx
from test_cam_workbench import _call
from test_irg_report import _run
from test_risk_grade import _AiHost, _grading_app, _Register

from app import irg_track as t
from app.risk_grade import kind_of

PANO = {"lending": [{"tracker_no": "L011", "stage": "Note Circulated", "pending_with": "Client",
                     "amount_cr": 2.0}],
        "post_disbursement": {"ews": []}}
ROWS = [{"id": "d1", "original_filename": "FY25 Audited Financials.pdf", "section": "fin",
         "checksum": "a1", "created_at": "2026-06-10T00:00:00Z"},
        {"id": "d2", "original_filename": "HDFC bank statement Apr-Jun.pdf", "section": "bank",
         "checksum": "b1", "created_at": "2026-07-01T00:00:00Z"}]
RECORDS = {"interactions": [{"created_at": "2026-10-01T09:00:00", "occurred_at": "2026-10-01",
                             "interaction_type": "Call", "summary": "Spoke to CFO"}],
           "monitoring": [{"created_at": "2026-09-01T00:00:00", "due_date": "2026-11-30",
                           "record_type": "Covenant", "covenant_name": "DSCR ≥ 1.2", "breached": False}]}
NEWS = [{"headline": "Sunrise Agro wins state order", "severity": "GREEN", "when": "20261001"}]


def _m(**over):  # noqa: ANN003, ANN202
    args = {"panorama": PANO, "rows": ROWS, "records": RECORDS, "news": NEWS, "kind_of": kind_of}
    return t.manifest(**{**args, **over})


def test_nothing_new_means_no_changes_and_no_regrade():
    s = t.summary({"manifest": _m(), "version_no": 3, "created_at": "2026-12-01T10:00:00Z"},
                  _m(), date(2026, 12, 24))
    assert s["changes"] == [] and s["material"] == 0 and s["regrade_due"] is False
    assert s["last"]["version_no"] == 3 and s["age_days"] == 23


def test_each_change_is_named_tagged_with_its_pillar_and_judged_material():
    old = _m()
    new = _m(
        rows=[ROWS[0] | {"checksum": "a2"},                                         # replaced
              ROWS[1],
              {"id": "d3", "original_filename": "CIBIL CMR Nov 2026.pdf", "section": "comp",
               "checksum": "c1", "created_at": "2026-11-20T00:00:00Z"}],            # added
        panorama={"lending": [{"tracker_no": "L011", "stage": "Sanctioned", "pending_with": "Credit"}],
                  "post_disbursement": {"ews": [{"title": "Cheque bounce", "severity": "High",
                                                 "status": "Open"}]}},
        news=[*NEWS, {"headline": "Sunrise Agro raided by GST", "severity": "RED"},
              {"headline": "Sunrise Agro opens office", "severity": "GREEN"}],
        records={"interactions": [*RECORDS["interactions"],
                                  {"created_at": "2026-12-02T09:00:00", "occurred_at": "2026-12-02",
                                   "interaction_type": "Meeting", "summary": "Site visit"}],
                 "monitoring": [RECORDS["monitoring"][0] | {"breached": True, "status": "Breached"}]})
    found = t.changes(old, new)
    by = {c["what"]: c for c in found}
    assert by["File replaced: FY25 Audited Financials.pdf (financial statements)"]["pillar"] == "A"
    assert by["File added: CIBIL CMR Nov 2026.pdf (credit bureau report)"]["material"] is True
    assert by["Lending L011: Note Circulated → Sanctioned"]["material"] is True
    assert by["Early warning opened: Cheque bounce (High)"]["pillar"] == "B"
    assert by["News (RED): Sunrise Agro raided by GST"]["material"] is True
    assert by["News (GREEN): Sunrise Agro opens office"]["material"] is False
    assert by["1 new interaction(s) logged"]["material"] is False
    assert by["Updated monitoring record: DSCR ≥ 1.2"]["material"] is True
    # A changed "pending with" alone is not a change of grade.
    assert not any("pending" in c["what"].lower() for c in found)
    # Material first, so the desk reads what matters before the rest.
    flags = [c["material"] for c in found]
    assert flags == sorted(flags, reverse=True)


def test_a_file_taken_off_the_record_is_said():
    found = t.changes(_m(), _m(rows=ROWS[1:]))
    assert found[0]["what"] == "File no longer on record: FY25 Audited Financials.pdf (financial statements)"
    assert found[0]["material"] is True


def test_data_expected_by_now_is_named():
    due = {d["what"]: d for d in t.expected(_m(), date(2026, 12, 24))}
    # After 30 Sep 2026 the FY2025-26 accounts are due; the newest on file is FY25.
    assert "Financial statements for FY2025-26" in due
    assert "the newest on file is for 2025" in due["Financial statements for FY2025-26"]["why"]
    # The bank statement was filed 1 Jul — 176 days, past the 90 expected.
    assert "176 days ago" in due["A recent bank statement"]["why"]
    assert due["A fresh credit-bureau report"]["why"] == "none on file"
    assert "Recent GST returns" not in due                   # not asked of every borrower
    # Before 30 Sep, last year's accounts are what is due.
    early = {d["what"] for d in t.expected(_m(), date(2026, 8, 1))}
    assert "Financial statements for FY2025-26" not in early


def test_no_grade_on_record_is_a_regrade_due():
    s = t.summary(None, _m(), date(2026, 12, 24))
    assert s["regrade_due"] is True and s["last"] is None and "No IRG" in s["why_due"]


# ---- the endpoint and the job, end to end --------------------------------------------
class _History(_Register):
    """The fake Register with an IRG history: what POST keeps, GET returns."""

    def __init__(self, **kw) -> None:  # noqa: ANN003
        super().__init__(**kw)
        self.versions: list[dict] = []

    async def get(self, url, **kw):  # noqa: ANN001, ANN003
        u = str(url)
        if u.endswith("/v1/irg-versions/latest"):
            if not self.versions:
                return httpx.Response(404, json={}, request=httpx.Request("GET", u))
            return httpx.Response(200, json={**self.versions[-1], "version_no": len(self.versions),
                                             "created_at": "2026-12-20T10:00:00Z"},
                                  request=httpx.Request("GET", u))
        if u.endswith("/v1/irg-versions"):
            items = [{"version_no": i + 1, "rating": v.get("rating")} for i, v in enumerate(self.versions)]
            return httpx.Response(200, json={"items": items[::-1]}, request=httpx.Request("GET", u))
        if "/v1/templates/" in u:
            return httpx.Response(404, json={}, request=httpx.Request("GET", u))
        return await super().get(url, **kw)


async def test_changes_endpoint_from_no_history_to_a_recorded_grade(monkeypatch):
    import test_irg_report
    monkeypatch.setattr(test_irg_report, "_NoTemplate", _History)
    # Before any grade: a regrade is due, and there is no history.
    bare = _grading_app(monkeypatch, _AiHost(), _History())
    first = await _call(bare, "GET", "/v1/panorama/risk-grade/changes?entity_id=e-1")
    assert first.status_code == 200, first.text
    assert first.json()["last"] is None and first.json()["regrade_due"] is True
    assert first.json()["history"] == []
    # A real IRG run keeps version 1 with its manifest; asked again with the same inputs,
    # nothing has changed and no regrade is due.
    app, _eng, job = await _run(monkeypatch, _AiHost())
    assert job["version"] == 1
    same = (await _call(app, "GET", "/v1/panorama/risk-grade/changes?entity_id=e-1")).json()
    assert same["last"]["version_no"] == 1 and same["history"][0]["version_no"] == 1
    assert same["changes"] == [] and same["regrade_due"] is False
    # A new bank statement lands: named, on pillar B, material — a regrade is due.
    reg = app.state.http
    reg.docs = [*reg.docs, {"id": "new-bs", "title": "ICICI bank statement Nov 2026",
                            "original_filename": "ICICI bank statement Nov 2026.pdf",
                            "section": "bank", "status": "Received", "checksum": "zz",
                            "size_bytes": 10}]
    moved = (await _call(app, "GET", "/v1/panorama/risk-grade/changes?entity_id=e-1")).json()
    assert moved["regrade_due"] is True and moved["material"] == 1
    [c] = moved["changes"]
    assert c["what"] == "File added: ICICI bank statement Nov 2026.pdf (bank statement)"
    assert c["pillar"] == "B" and c["material"] is True
    # Neither company nor id: refused plainly, not passed on to the Register.
    assert (await _call(app, "GET", "/v1/panorama/risk-grade/changes")).status_code == 422


async def test_a_finished_irg_is_kept_with_its_manifest(monkeypatch):
    app, _eng, job = await _run(monkeypatch, _AiHost())
    assert job["status"] == "done" and job["version"] == 1 and job.get("version_note") is None
    assert job["filed_document"] == "doc-irg-1"
    reg = app.state.http
    [kept] = reg.versions
    assert kept["entity_id"] == "e-1" and kept["rating"] == "AMBER – PROVISIONAL"
    assert kept["manifest"]["documents"] and kept["report_md"]
    assert kept["pillars"][0]["key"] == "A"
    # 429: the Word report travels with the version, for the Register to file in Cipher › IRG
    import base64

    assert base64.b64decode(kept["report_docx_b64"])[:2] == b"PK"


async def test_a_history_that_cannot_be_kept_never_costs_the_report(monkeypatch):
    class _Refuses(_Register):
        async def get(self, url, **kw):  # noqa: ANN001, ANN003
            if "/v1/templates/" in str(url):
                return httpx.Response(404, json={}, request=httpx.Request("GET", str(url)))
            return await super().get(url, **kw)

        async def post(self, url, **kw):  # noqa: ANN001, ANN003, ARG002
            return httpx.Response(403, json={}, request=httpx.Request("POST", str(url)))

    import test_irg_report
    monkeypatch.setattr(test_irg_report, "_NoTemplate", _Refuses)
    _app, _eng, job = await _run(monkeypatch, _AiHost())
    assert job["status"] == "done" and job["report_md"]
    assert job["version_note"] == "not kept in the IRG history (the Register answered HTTP 403)"
