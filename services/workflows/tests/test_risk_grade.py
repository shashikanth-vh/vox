"""Company 360 risk grade — PRISM's half: the company, its Data Register files and
its PULSE news are gathered AS the caller, the grade is computed by Chitti on the
AI host, cached per company and per visible-section set, and served as a report."""

from __future__ import annotations

import io
import zipfile

import httpx
from test_cam_workbench import _app, _call

from app import risk_grade as rg

OLE2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
PANORAMA = {
    "anchor": {"entity_id": "e-1", "name": "Macwin Solar Energy Private Limited"},
    "restricted": [], "stats": {"documents": 5, "deals_in_flight": 1},
    "interactions": [{"notes": "x" * 5000, "type": "Call"} for _ in range(50)],
    "lending": [{"tracker_no": "L078"}],
    "contacts": [{"name": "R. Kumar"}],
}
DOCS = [  # the Data Register list, as the Register returns it
    # Stored as the UI's section codes (fin, bank, kyc) — and a display name, both accepted.
    {"id": "d1", "section": "fin", "status": "On File", "title": "Audited financials",
     "original_filename": "Macwin Audited Fins FY 2024-25 signed.pdf"},
    {"id": "d2", "section": "fin", "status": "On File", "title": "Projections / CMA data",
     "original_filename": "Macwin_CMA Axis - Company.xls"},
    {"id": "d3", "section": "fin", "status": "Pending", "title": "ITR acknowledgements"},
    {"id": "d4", "section": "kyc", "status": "Verified", "title": "PAN",
     "original_filename": "PAN.pdf"},
    {"id": "d5", "section": "Banking & Debt", "status": "Verified", "title": "Debtors",
     "original_filename": "Debtors Aging 30.6.25.csv"},
]
CONTENT = {"d1": ("application/pdf", b"%PDF-1.4 audited"),
           "d2": ("application/vnd.ms-excel", OLE2 + b"cma workbook"),
           "d4": ("application/pdf", b"%PDF-1.4 pan"),
           # A CSV that a Windows browser labelled as Excel: text, not a workbook.
           "d5": ("application/vnd.ms-excel", b"Debtor,Days\nNTPC,45\n")}
GRADE = {"rating": "AMBER", "provisional": True, "label": "AMBER – PROVISIONAL",
         "score": 52, "company": "Macwin Solar Energy Private Limited",
         "engine": "chitti:zai.glm-5", "confidence_pct": 64,
         "confidence_detail": {"data_coverage": 70, "agreement": 55, "spread": 9},
         "runs": [{"score": 50}, {"score": 52}, {"score": 59}],
         "pillars": [{"key": "A", "name": "Financial strength", "weight": 30, "score": 6,
                      "weighted": 18, "available": True, "evidence": "Revenue ₹61 Cr | FY25"}],
         "hard_triggers": [{"trigger": "NCLT", "status": "Clear", "evidence": ""}],
         "risks": ["thin banking"], "mitigants": ["audited"], "data_gaps": ["Bank statements"],
         "move_up": "bank statements", "move_down": "a decline", "action": "Hold",
         "adjustments": [], "inputs": {"lending_lines": 1}, "prompt": "ATLAS.md",
         "prompt_version": "abc", "generated_at": "2026-09-29T10:00:00+00:00"}


RECORDS = {  # the Register's own records about the company, as its lists return them
    "/v1/interactions": [{"id": "i1", "tenant_id": "EVAM", "occurred_at": "2026-09-01",
                          "interaction_type": "Meeting", "summary": "Plant visit",
                          "notes": "Promoter says the BOI CC is fully drawn. " * 60}],
    "/v1/external-intelligence": [
        {"id": "x1", "intel_type": "Regulatory", "source": "IBBI", "signal": "RED",
         "title": "CIRP admitted against a group company", "observed_at": "2026-07-01"},
        {"id": "x2", "intel_type": "News", "title": "Old story", "is_dismissed": True}],
    "/v1/financials": [{"id": "f1", "statement_type": "PnL", "fiscal_year": "FY25",
                        "period_end": "2025-03-31", "is_audited": True}],
    "/v1/monitoring": [],
}


class _Register:
    def __init__(self, restricted=(), docs=DOCS, records=None):  # noqa: ANN001
        self.restricted, self.docs = list(restricted), docs
        self.records = RECORDS if records is None else records
        self.reads: list[str] = []

    async def get(self, url, **kw):  # noqa: ANN001, ANN003
        u = str(url)
        self.reads.append(u)
        req = httpx.Request("GET", u)
        if u.endswith("/v1/panorama"):
            return httpx.Response(200, json={**PANORAMA, "restricted": self.restricted},
                                  request=req)
        params = kw.get("params") or {}
        if u.endswith("/v1/documents") and params.get("entity_id") == "e-1":
            return httpx.Response(200, json={"items": self.docs}, request=req)
        for path, rows in self.records.items():
            if u.endswith(path) and params.get("entity_id") == "e-1":
                return httpx.Response(200, json={"items": rows}, request=req)
        if u.endswith("/content"):
            ctype, body = CONTENT[u.split("/v1/documents/")[1].split("/")[0]]
            return httpx.Response(200, content=body, headers={"content-type": ctype},
                                  request=req)
        if "/v1/news/search" in u:
            q = kw["params"]["q"].strip('"')
            # PULSE's real shape: "title", and its verdicts as words. The second hit is
            # the kind of noise a name search returns — it does not name the firm.
            return httpx.Response(200, json={"articles": [
                {"title": f"{q} in the news", "source": "ET", "when": "20260920",
                 "severity": "GOOD"},
                {"title": "Solar stocks rally on budget", "source": "ET", "severity": "GOOD"}]},
                request=req)
        raise AssertionError(f"unexpected read {u}")

    async def post(self, url, **kw):  # noqa: ANN001, ANN003
        """A finished IRG is kept in the Register's history (POST /v1/irg-versions)."""
        u = str(url)
        if u.endswith("/v1/irg-versions"):
            self.versions = [*getattr(self, "versions", []), kw["json"]]
            return httpx.Response(201, json={"version_no": len(self.versions), "document_id": "doc-irg-1",
                                             "filing_note": None},
                                  request=httpx.Request("POST", u))
        raise AssertionError(f"unexpected write {u}")


class _AiHost:
    """The AI host edge: DocRAG /v1/extract and Chitti /v1/risk-grade."""

    def __init__(self, status=200, body=None):  # noqa: ANN001
        self.status, self.body = status, body if body is not None else GRADE
        self.extracts: list[str] = []
        self.grades: list[tuple[str, dict]] = []

    async def post(self, url, **kw):  # noqa: ANN001, ANN003
        u = str(url)
        if u.endswith("/v1/extract"):
            name = kw["files"]["file"][0]
            self.extracts.append(name)
            return httpx.Response(200, json={"markdown": f"# text of {name}",
                                             "extraction_engines": ["opendataloader"],
                                             "cached": False},
                                  request=httpx.Request("POST", u))
        self.grades.append((u, kw))
        return httpx.Response(self.status, json=self.body, request=httpx.Request("POST", u))


def _grading_app(monkeypatch, ai=None, register=None, *, pulse=True, docrag=True):  # noqa: ANN001
    monkeypatch.setenv("WORKFLOWS_CHITTI_URL", "https://ai-host:8443")
    monkeypatch.setenv("WORKFLOWS_CHITTI_API_KEY", "gw-key")
    monkeypatch.setenv("WORKFLOWS_PULSE_URL", "http://pulse:8000" if pulse else "")
    monkeypatch.setenv("WORKFLOWS_PULSE_API_KEY", "pulse-key")
    monkeypatch.setenv("WORKFLOWS_DOCRAG_URL", "https://ai-host:8443/docrag" if docrag else "")
    app = _app(monkeypatch)
    app.state.http = register or _Register()
    app.state.docrag_http = ai or _AiHost()
    return app


BODY = {"entity_id": "e-1", "company": "Macwin Solar Energy Private Limited",
        "news": [{"headline": "From the dialog", "source": "ET", "severity": "GREEN"}]}


async def test_the_grade_reads_the_data_register_the_cam_way(monkeypatch):
    ai = _AiHost()
    app = _grading_app(monkeypatch, ai)
    r = await _call(app, "POST", "/v1/panorama/risk-grade", json=BODY)
    assert r.status_code == 200, r.text
    g = r.json()
    assert g["label"] == "AMBER – PROVISIONAL" and g["cached"] is False
    assert g["generated_by"] == "bhavana@evamfinance.com" and g["entity_id"] == "e-1"
    # Financials, Banking & Debt, Compliance & Bureau and KYC: the Pending slot is not
    # read. PDFs and the real .xls go through DocRAG; the CSV-labelled-Excel is text.
    assert ai.extracts == ["d1.pdf", "d4.pdf", "d2.xls"]
    url, kw = ai.grades[0]
    assert url == "https://ai-host:8443/v1/risk-grade" and kw["headers"]["X-API-Key"] == "gw-key"
    sent = kw["json"]
    # Hard actuals first, the CMA projection last (it is what a tight budget cuts).
    assert [d["name"] for d in sent["documents"]] == [
        "Macwin Audited Fins FY 2024-25 signed.pdf", "Debtors Aging 30.6.25.csv",
        "PAN.pdf", "Macwin_CMA Axis - Company.xls"]
    assert sent["documents"][1]["text"].startswith("Debtor,Days")
    # PULSE, server-side: the firm and its key person; the dialog's news is not needed.
    assert [n["headline"] for n in sent["news"]] == [
        "macwin solar energy in the news", "R. Kumar in the news"]
    assert sent["news"][0]["severity"] == "GREEN" and sent["news"][1]["about"] == "R. Kumar"
    assert len(sent["panorama"]["interactions"]) == 30
    fates = {d["name"]: d for d in g["inputs"]["documents"]}
    assert all(f["used"] for f in fates.values()) and len(fates) == 4
    assert fates["Macwin_CMA Axis - Company.xls"]["section"] == "Financial Statements & Tax"
    assert sent["documents"][0]["section"] == "Financial Statements & Tax"

    again = await _call(app, "POST", "/v1/panorama/risk-grade", json=BODY)
    assert again.json()["cached"] is True and len(ai.grades) == 1
    got = await _call(app, "GET", "/v1/panorama/risk-grade",
                      params={"company": BODY["company"], "entity_id": "e-1"})
    assert got.status_code == 200 and got.json()["score"] == 52
    # Regrade re-reads everything; with nothing new it is the same grade (next test).
    fresh = await _call(app, "POST", "/v1/panorama/risk-grade", json={**BODY, "refresh": True})
    assert fresh.json()["unchanged"] is True and len(ai.grades) == 1


async def test_without_pulse_the_dialogs_news_is_the_fallback(monkeypatch):
    ai = _AiHost()
    app = _grading_app(monkeypatch, ai, pulse=False)
    r = await _call(app, "POST", "/v1/panorama/risk-grade", json=BODY)
    assert r.status_code == 200
    assert [n["headline"] for n in ai.grades[0][1]["json"]["news"]] == ["From the dialog"]
    assert "PULSE not configured" in r.json()["inputs"]["news_note"]


async def test_the_report_downloads_as_word(monkeypatch):
    app = _grading_app(monkeypatch)
    none = await _call(app, "GET", "/v1/panorama/risk-grade/report",
                       params={"company": BODY["company"], "entity_id": "e-1"})
    assert none.status_code == 404
    await _call(app, "POST", "/v1/panorama/risk-grade", json=BODY)
    r = await _call(app, "GET", "/v1/panorama/risk-grade/report",
                    params={"company": BODY["company"], "entity_id": "e-1"})
    assert r.status_code == 200
    assert "Risk grade - Macwin Solar Energy Private Limited - 2026-09-29.docx" in \
        r.headers["content-disposition"]
    xml = zipfile.ZipFile(io.BytesIO(r.content)).read("word/document.xml").decode()
    assert "AMBER – PROVISIONAL" in xml and "64%" in xml and "Macwin Audited Fins" in xml


def test_the_report_explains_the_confidence_and_the_evidence():
    md = rg.report_markdown({**GRADE, "generated_by": "a@b", "inputs": {
        "documents": [{"name": "x.pdf", "section": "Financials", "engines": ["sarvam_docai"],
                       "used": True}]}})
    assert "64% = 60% × data coverage (70%" in md and "spread 9 points" in md
    assert "| A. Financial strength | 30% | 6 | 18 | Revenue ₹61 Cr / FY25 |" in md
    assert "| x.pdf | Financials | sarvam_docai | yes |" in md
    # The rubric's working is the appendix, after what a reader acts on.
    assert md.index("Hard red triggers") < md.index("Appendix A — How the score was built")


def test_a_file_in_two_slots_is_read_once_and_actuals_come_first():
    rows = [{"id": "a", "title": "Projections / CMA data", "original_filename": "CMA.xls",
             "size_bytes": 10},
            {"id": "b", "title": "Audited financials", "original_filename": "BS FY25.pdf",
             "size_bytes": 20},
            {"id": "c", "title": "Debt profile", "original_filename": "Debt profile.xlsx",
             "size_bytes": 30}]
    assert [r["id"] for r in sorted(rows, key=rg.read_order)] == ["b", "c", "a"]


def test_news_must_name_the_firm_or_the_person():
    assert rg.name_core("Fractal Energy Private Limited") == "fractal energy"
    assert not rg.mentions("A fractal universe connects us all", "Fractal Energy")
    assert rg.mentions("Fractal Energy bags 40 MW EPC order", "Fractal Energy Pvt. Ltd.")
    assert rg.mentions("R. Kumar steps down as director", "R. Kumar", person=True)


def test_only_a_real_workbook_goes_to_docrag_as_xls():
    assert rg.docrag_suffix("application/vnd.ms-excel", OLE2 + b"x", "cma.xls") == ".xls"
    assert rg.docrag_suffix("application/vnd.ms-excel", b"a,b\n1,2", "cma.xls") is None
    assert rg.docrag_suffix("application/pdf", b"%PDF-1.4", "a.pdf") == ".pdf"


async def test_a_role_with_fewer_sections_never_gets_anothers_grade(monkeypatch):
    app = _grading_app(monkeypatch)
    await _call(app, "POST", "/v1/panorama/risk-grade", json=BODY)
    app.state.http = _Register(restricted=["lending"])
    got = await _call(app, "GET", "/v1/panorama/risk-grade",
                      params={"company": BODY["company"], "entity_id": "e-1"})
    assert got.status_code == 404


async def test_ai_host_errors_are_passed_on_by_name(monkeypatch):
    ai = _AiHost(502, {"error": {"title": "Grading failed",
                                 "detail": "the model did not return the rubric's JSON"}})
    app = _grading_app(monkeypatch, ai)
    r = await _call(app, "POST", "/v1/panorama/risk-grade", json=BODY)
    assert r.status_code == 502 and "rubric's JSON" in r.json()["error"]["detail"]
    r2 = await _call(app, "GET", "/v1/panorama/risk-grade",
                     params={"company": BODY["company"], "entity_id": "e-1"})
    assert r2.status_code == 404                     # a failure is not cached


async def test_without_the_ai_host_there_is_no_grade(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Register()
    r = await _call(app, "POST", "/v1/panorama/risk-grade", json=BODY)
    assert r.status_code == 409 and "WORKFLOWS_CHITTI_URL" in r.json()["error"]["detail"]


def test_trim_keeps_the_panorama_shape():
    t = rg.trim_panorama({"anchor": {"name": "X"}, "lending": [{"a": 1}] * 40})
    assert t["anchor"] == {"name": "X"} and len(t["lending"]) == 25


# --------------------------------------------------------------------------- bridge TLS
async def test_the_index_bridge_uploads_through_the_client_that_trusts_the_ai_host(monkeypatch):
    """DocRAG sits behind the AI host's private-CA edge; the default client fails every
    upload on TLS. The bridge must use app.state.docrag_http (the CAM's)."""
    monkeypatch.setenv("WORKFLOWS_DOCRAG_URL", "https://ai-host:8443/docrag")
    app = _app(monkeypatch)

    class _Reg:
        async def get(self, url, **kw):
            u = str(url)
            if u.endswith("/content"):
                return httpx.Response(200, content=b"%PDF-1.4",
                                      headers={"content-type": "application/pdf"},
                                      request=httpx.Request("GET", u))
            return httpx.Response(200, json={"items": [
                {"id": "d1", "original_filename": "GST.pdf"}]}, request=httpx.Request("GET", u))

        async def post(self, url, **kw):
            raise AssertionError("DocRAG upload went through the default client")

    class _DocRag:
        posted: list[str] = []
        listed: list[str] = []

        # The bridge lists first (to skip what DocRAG already holds) — through
        # the SAME trusting client, on the same edge.
        async def get(self, url, **kw):
            self.listed.append(str(url))
            return httpx.Response(200, json={"items": []},
                                  request=httpx.Request("GET", str(url)))

        async def post(self, url, **kw):
            self.posted.append(str(url))
            return httpx.Response(200, json={"id": "x", "duplicate": False},
                                  request=httpx.Request("POST", str(url)))

    app.state.http, app.state.docrag_http = _Reg(), _DocRag()
    r = await _call(app, "POST", "/v1/panorama/index-documents",
                    json={"entity_id": "entity-0001", "company": "Aapaavani"})
    assert r.status_code == 200, r.text
    assert [i["file"] for i in r.json()["indexed"]] == ["GST.pdf"]
    assert app.state.docrag_http.posted == ["https://ai-host:8443/docrag/v1/documents"]
    assert app.state.docrag_http.listed == ["https://ai-host:8443/docrag/v1/documents"]


async def test_the_report_renders_the_grade_on_screen_even_after_a_restart(monkeypatch):
    # A restart empties the saved grades; the screen still holds its grade and sends it.
    app = _grading_app(monkeypatch)
    r = await _call(app, "POST", "/v1/panorama/risk-grade/report",
                    json={"grade": {**GRADE, "generated_by": "bhavana@evamfinance.com"}})
    assert r.status_code == 200
    assert "Risk grade - Macwin Solar Energy Private Limited - 2026-09-29.docx" in \
        r.headers["content-disposition"]
    xml = zipfile.ZipFile(io.BytesIO(r.content)).read("word/document.xml").decode()
    assert "AMBER – PROVISIONAL" in xml and "64%" in xml
    bad = await _call(app, "POST", "/v1/panorama/risk-grade/report", json={"grade": {"x": 1}})
    assert bad.status_code == 422


async def test_a_regrade_with_nothing_new_returns_the_same_grade(monkeypatch):
    ai = _AiHost()
    app = _grading_app(monkeypatch, ai)
    first = (await _call(app, "POST", "/v1/panorama/risk-grade", json=BODY)).json()
    again = (await _call(app, "POST", "/v1/panorama/risk-grade",
                         json={**BODY, "refresh": True})).json()
    # Same records, files and news: no second model run, the same grade, said plainly.
    assert len(ai.grades) == 1 and again["unchanged"] is True
    assert again["score"] == first["score"] and first["unchanged"] is False
    # A new file on the Data Register is new information: graded afresh.
    app.state.http = _Register(docs=[*DOCS, {"id": "d1", "section": "bank",
                                             "status": "On File", "title": "Bank statements",
                                             "original_filename": "HDFC 12m.pdf"}])
    fresh = (await _call(app, "POST", "/v1/panorama/risk-grade",
                         json={**BODY, "refresh": True})).json()
    assert len(ai.grades) == 2 and fresh["unchanged"] is False


async def test_a_regrade_with_nothing_new_reads_no_file_again(monkeypatch):
    # The reclick was minutes: every file downloaded and re-read only to learn that
    # nothing changed. The Register's listing answers that before any file is read.
    ai, reg = _AiHost(), _Register()
    app = _grading_app(monkeypatch, ai, reg)
    await _call(app, "POST", "/v1/panorama/risk-grade", json=BODY)
    ai.extracts.clear()
    reg.reads.clear()
    again = (await _call(app, "POST", "/v1/panorama/risk-grade",
                         json={**BODY, "refresh": True})).json()
    assert again["unchanged"] is True and len(ai.grades) == 1
    assert ai.extracts == [] and not any(u.endswith("/content") for u in reg.reads)
    # A replaced file (same slot, new checksum) is new information: read and graded.
    reg.docs = [{**DOCS[0], "checksum": "new"}, *DOCS[1:]]
    fresh = (await _call(app, "POST", "/v1/panorama/risk-grade",
                         json={**BODY, "refresh": True})).json()
    assert fresh["unchanged"] is False and len(ai.grades) == 2 and ai.extracts


class _FlakyDocrag(_AiHost):
    """DocRAG answering 502 for the first ``fails`` reads of the audited financials
    (d1.pdf) — a worker restarting under it."""

    def __init__(self, fails: int) -> None:
        super().__init__()
        self.fails = fails

    async def post(self, url, **kw):  # noqa: ANN001, ANN003
        if (str(url).endswith("/v1/extract") and kw["files"]["file"][0] == "d1.pdf"
                and self.fails > 0):
            self.fails -= 1
            return httpx.Response(502, text="bad gateway", request=httpx.Request("POST", url))
        return await super().post(url, **kw)


async def test_a_docrag_blip_is_retried_once(monkeypatch):
    monkeypatch.setattr(rg, "_RETRY_S", 0)
    ai = _FlakyDocrag(fails=1)
    app = _grading_app(monkeypatch, ai)
    g = (await _call(app, "POST", "/v1/panorama/risk-grade", json=BODY)).json()
    assert all(d["used"] for d in g["inputs"]["documents"])
    assert len(ai.grades[0][1]["json"]["documents"]) == 4


async def test_a_short_handed_grade_is_never_replayed_as_unchanged(monkeypatch):
    # DocRAG down through the retry: the file is named with its reason, and the next
    # regrade reads again instead of answering "unchanged" with the short-handed grade.
    monkeypatch.setattr(rg, "_RETRY_S", 0)
    ai = _FlakyDocrag(fails=2)
    app = _grading_app(monkeypatch, ai)
    first = (await _call(app, "POST", "/v1/panorama/risk-grade", json=BODY)).json()
    unread = [d for d in first["inputs"]["documents"] if not d["used"]]
    assert len(unread) == 1 and unread[0]["reason"] == "document AI refused it (HTTP 502)"
    again = (await _call(app, "POST", "/v1/panorama/risk-grade",
                         json={**BODY, "refresh": True})).json()
    assert again["unchanged"] is False and len(ai.grades) == 2
    assert all(d["used"] for d in again["inputs"]["documents"])


def test_every_file_gets_a_share_of_the_budget():
    # Two statement dumps first in read order used to eat the whole budget and drop
    # every file after them. Now short files go in whole and the big ones share the rest.
    shares = rg.share_budget([1_380_000, 180_000, 6_000, 25_000, 2_000], 40_000, 100_000)
    assert shares[2:] == [6_000, 25_000, 2_000]
    assert shares[0] == shares[1] == (100_000 - 33_000) // 2
    assert sum(shares) <= 100_000 and all(s > 0 for s in shares)
    # Never above the per-file cap, whatever is left.
    assert rg.share_budget([90_000], 40_000, 200_000) == [40_000]


def test_a_clipped_file_keeps_its_beginning_and_its_end():
    text = "OPENING " + "x" * 50_000 + " CLOSING BALANCE 12,34,567"
    cut = rg.clip_middle(text, 2_000)
    assert len(cut) <= 2_000 and cut.startswith("OPENING")
    assert cut.endswith("CLOSING BALANCE 12,34,567") and "characters left out here" in cut
    assert rg.clip_middle("short", 2_000) == "short"


async def test_no_file_is_left_out_when_the_files_are_large(monkeypatch):
    # Big reads (a 1.4 MB bank-statement dump) no longer push later files out.
    monkeypatch.setenv("WORKFLOWS_RISK_GRADE_DOC_MAX_CHARS", "3000")
    monkeypatch.setenv("WORKFLOWS_RISK_GRADE_DOCS_TOTAL_CHARS", "5000")

    class _BigReads(_AiHost):
        async def post(self, url, **kw):  # noqa: ANN001, ANN003
            if str(url).endswith("/v1/extract"):
                name = kw["files"]["file"][0]
                self.extracts.append(name)
                return httpx.Response(200, json={"markdown": f"HEAD {name} " + "9" * 20_000
                                                 + f" TAIL {name}"},
                                      request=httpx.Request("POST", url))
            return await super().post(url, **kw)

    ai = _BigReads()
    app = _grading_app(monkeypatch, ai)
    g = (await _call(app, "POST", "/v1/panorama/risk-grade", json=BODY)).json()
    fates = g["inputs"]["documents"]
    assert len(fates) == 4 and all(f["used"] for f in fates)
    sent = ai.grades[0][1]["json"]["documents"]
    assert len(sent) == 4 and sum(len(d["text"]) for d in sent) <= 5000
    assert all(d["text"].rstrip().endswith(("TAIL d1.pdf", "TAIL d2.xls", "TAIL d4.pdf",
                                            "NTPC,45"))
               for d in sent)
    assert any("clipped" in (f.get("note") or "") for f in fates)


def test_newest_audit_report_is_read_first():
    rows = [{"title": "Audited financials", "original_filename": "Audit Report F.Y. 2022'23.pdf"},
            {"title": "", "original_filename": "Audit Report F.Y. 2024'25_.pdf"},
            {"title": "", "original_filename": "Audit Report F.Y. 2023'24_.pdf"},
            {"title": "ITR acknowledgements", "original_filename": "USP_ITR F.Y.2024'25.pdf"}]
    assert [r["original_filename"][:24] for r in sorted(rows, key=rg.read_order)] == [
        "Audit Report F.Y. 2024'2", "Audit Report F.Y. 2023'2", "Audit Report F.Y. 2022'2",
        "USP_ITR F.Y.2024'25.pdf"]


# ------------------------------------------------------------- zips, facts, coverage
def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


BSA_TEXT = ("|  | CC/OD Limit | 25000000.0 |\n|  | - Analysed by Evam Finance |\n"
            "## Sheet: Overview-Month Wise\n|  | No. of days limit over-drawn |  | 15.0 |\n"
            "|  | Peak overdrawing amount |  | -26712345.50 |\n"
            "## Sheet: Cheque Return\n"
            "| 2025-05-20 00:00:00 | REJECT:408812:FUNDS INSUFFICIENT | Funds Insufficient "
            "| 252000.0 | - |\n## Sheet: EOD\nPromoter PAN ABCPK1234D on file")


class _ZipHost(_AiHost):
    """DocRAG reading each file inside the zip: the first is a BOI bank-statement
    analysis, the second a plain scan."""

    async def post(self, url, **kw):  # noqa: ANN001, ANN003
        if str(url).endswith("/v1/extract"):
            name = kw["files"]["file"][0]
            self.extracts.append(name)
            md = BSA_TEXT if name == "z1-0.xlsx" else f"# text of {name}"
            return httpx.Response(200, json={"markdown": md, "extraction_engines": ["x"]},
                                  request=httpx.Request("POST", url))
        return await super().post(url, **kw)


def _zip_register() -> _Register:
    reg = _Register(docs=[*DOCS, {"id": "z1", "section": "bank", "status": "On File",
                                  "title": "Bank statements",
                                  "original_filename": "Bank Statements.zip"},
                          {"id": "z2", "section": "comp", "status": "On File",
                           "title": "GST returns", "original_filename": "GSTR3B Reports.zip"}])
    CONTENT["z1"] = ("application/x-zip-compressed", _zip({
        "BOI - a_BSA_Report.xlsx": b"PK\x03\x04xl/ workbook", "BOB Apr-Jun.pdf": b"%PDF-1.4",
        "readme.txt": b"hello",
        "Kotak Apr.html": b"<html><style>p{x:y}</style><body><p>Kotak statement April</p></body></html>"}))
    CONTENT["z2"] = ("application/zip", _zip({"notes.docx": b"x"}))
    return reg


async def test_a_zip_is_opened_and_each_file_in_it_read_on_its_own(monkeypatch):
    ai = _ZipHost()
    app = _grading_app(monkeypatch, ai, _zip_register())
    g = (await _call(app, "POST", "/v1/panorama/risk-grade", json=BODY)).json()
    fates = {d["name"]: d for d in g["inputs"]["documents"]}
    assert fates["Bank Statements.zip / BOI - a_BSA_Report.xlsx"]["used"]
    assert fates["Bank Statements.zip / BOB Apr-Jun.pdf"]["used"]
    # Text and Word inside a zip are read in-process, not refused for DocRAG's sake;
    # a broken .docx is named with why.
    assert "reason" not in fates["Bank Statements.zip / readme.txt"]
    assert "reason" not in fates["Bank Statements.zip / Kotak Apr.html"]
    assert ".docx" in fates["GSTR3B Reports.zip / notes.docx"]["reason"]
    sent = ai.grades[0][1]["json"]
    assert "Bank Statements.zip / BOB Apr-Jun.pdf" in [d["name"] for d in sent["documents"]]


async def test_prism_reads_the_flags_itself_and_tells_the_grader_what_was_not_read(monkeypatch):
    ai = _ZipHost()
    app = _grading_app(monkeypatch, ai, _zip_register())
    g = (await _call(app, "POST", "/v1/panorama/risk-grade", json=BODY)).json()
    flags = {f["title"]: f for f in g["evidence"]["flags"]}
    assert flags["BOI CC/OD overdrawn beyond its limit"]["severity"] == "red"
    assert "₹2.52 L on 2025-05-20" in \
        flags["1 payment(s) returned for insufficient funds (BOI)"]["detail"]
    cov = {r["area"]: r for r in g["evidence"]["coverage"]}
    assert cov["Banking"]["checked_by_prism"] is True
    assert cov["GST & statutory"]["status"] == "not read"
    sent = ai.grades[0][1]["json"]
    assert sent["facts"]["flags"] and "GSTR3B Reports.zip" in sent["facts"]["unread_files"]
    assert "Bank Statements.zip / BOB Apr-Jun.pdf" in sent["facts"]["read_files"]
    # An ID number never leaves PRISM; the bank figures do.
    bsa = next(d for d in sent["documents"] if "BSA" in d["name"])
    assert "ABCPK1234D" not in bsa["text"] and "[PAN]" in bsa["text"]


def test_the_report_leads_with_coverage_flags_and_figures():
    g = {**GRADE, "generated_by": "a@b", "hard_triggers": [
        {"trigger": "Statutory dues default", "status": "Unknown", "evidence": "not read"}],
        "evidence": {
            "flags": [{"severity": "red", "area": "Banking", "title": "BOI CC overdrawn",
                       "detail": "15 day(s).", "source": "BOI BSA.xlsx"}],
            "key_figures": {"source": "CMA.xlsx", "unit": "₹ lakh", "years": ["2025", "2026 (Prov)"],
                            "rows": {"revenue": {"2025": 1102.55, "2026 (Prov)": 1876.30},
                                     "tol_tnw": {"2026 (Prov)": 3.40}}},
            "coverage": [{"area": "Bureau", "status": "not read", "read": [],
                          "unread": [{"name": "W-1.pdf", "reason": "no text"}]}]}}
    md = rg.report_markdown(g)
    order = [md.index(h) for h in ("What the grade stands on", "Red flags", "Key figures",
                                   "Hard red triggers", "Appendix A")]
    assert order == sorted(order)
    assert "🔴 **BOI CC overdrawn**" in md and "| Revenue (₹ lakh) | 1,102.55 | 1,876.30 |" in md
    assert "| TOL / TNW | — | 3.40× |" in md and "| Unverified |" in md
    assert "W-1.pdf — on file but not read (no text)" in md


def test_the_data_registers_new_folders_have_names_here():
    """Release 414: a document can carry one of the new folders' codes. The IRG names the
    folder each file it read came from, and takes a KYC paper's kind from its folder."""
    import json
    import pathlib

    from app import risk_grade as rg

    ui = pathlib.Path(__file__).resolve().parents[2] / "atlas/ui/src/services/folderTemplate.ts"
    ts = ui.read_text(encoding="utf-8")
    tpl = json.loads(ts[ts.index("{"):ts.rindex("}") + 1])
    codes: set[str] = set()

    def walk(items):
        for it in items:
            if "code" in it:
                codes.add(it["code"])
            walk(it.get("children", []))
            walk(it.get("products", []))

    walk(tpl["tops"])
    assert set(rg.NEW_SECTION_NAMES) == codes
    assert rg.section_name("op_bank") == "Operational Data › Bank Statements"
    assert rg.section_name("bank") == "Banking & Existing Borrowings", "the older codes keep their names"
    assert rg.kind_of("scan_0041.pdf", "kyc_promoter") == "KYC"
