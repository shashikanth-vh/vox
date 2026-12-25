"""POST /v1/fields — KYC fields with Sarvam Extract's confidence. Every name and number
is made up."""

from __future__ import annotations

import json

import pytest
from conftest import covenants_xlsx, new_client, scanned_pdf

from app import fields as fields_mod
from app.knowledge import sarvam_client
from app.knowledge.sarvam_client import SarvamError, SarvamExtractResult

pytestmark = pytest.mark.asyncio


def _card(calls: list[dict]):
    def fake(path, schema, mode="basic", language="en-IN"):
        calls.append({"schema": schema, "mode": mode})
        return SarvamExtractResult(
            fields={"pan": "ABDPK1234Q", "name": "ASHA K", "aadhaar_last4": None},
            annotations={"pan": {"confidence": 0.977, "pages": [1]},
                         "aadhaar_last4": {"confidence": 0.0, "pages": []}},
            status="completed", job_id="x-1", pages=1, seconds=1.2)
    return fake


async def test_a_card_gives_its_fields_with_confidence_and_is_paid_for_once(monkeypatch):
    monkeypatch.setenv("DOCRAG_SARVAM_API_KEY", "sk-test")
    calls: list[dict] = []
    monkeypatch.setattr(fields_mod, "extract_fields", _card(calls))
    card = scanned_pdf()
    async with new_client() as c:
        first = await c.post("/v1/fields", files={"file": ("pan.pdf", card)})
        again = await c.post("/v1/fields", files={"file": ("copy.pdf", card)})
        advanced = await c.post("/v1/fields", files={"file": ("pan.pdf", card)},
                                data={"mode": "advanced"})
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["fields"]["pan"] == "ABDPK1234Q"
    assert body["annotations"]["pan"]["confidence"] == 0.977
    assert body["telemetry"] == {"cached": False, "pages": 1, "inr": 1.0, "seconds": 1.2}
    # The full Aadhaar number is never asked for.
    props = calls[0]["schema"]["properties"]
    assert "aadhaar" not in props and "LAST FOUR" in props["aadhaar_last4"]["description"]
    assert again.json()["cached"] is True and again.json()["telemetry"]["inr"] == 0.0
    assert advanced.json()["cached"] is False and advanced.json()["telemetry"]["inr"] == 2.5
    assert len(calls) == 2


async def test_a_sarvam_failure_is_a_503_and_is_not_cached(monkeypatch):
    monkeypatch.setenv("DOCRAG_SARVAM_API_KEY", "sk-test")

    def boom(*a, **kw):
        raise SarvamError("HTTP 402: credit exhausted")

    monkeypatch.setattr(fields_mod, "extract_fields", boom)
    card = scanned_pdf()
    async with new_client() as c:
        r = await c.post("/v1/fields", files={"file": ("pan.pdf", card)})
        calls: list[dict] = []
        monkeypatch.setattr(fields_mod, "extract_fields", _card(calls))
        retry = await c.post("/v1/fields", files={"file": ("pan.pdf", card)})
    assert r.status_code == 503 and "credit exhausted" in r.text
    assert retry.json()["cached"] is False and len(calls) == 1


async def test_wrong_kind_a_workbook_or_no_key_is_refused(client, monkeypatch):
    r = await client.post("/v1/fields", files={"file": ("pan.pdf", scanned_pdf())})
    assert r.status_code == 503 and "DOCRAG_SARVAM_API_KEY" in r.text
    monkeypatch.setenv("DOCRAG_SARVAM_API_KEY", "sk-test")
    async with new_client() as c:
        bad = await c.post("/v1/fields", files={"file": ("pan.pdf", scanned_pdf())},
                           data={"kind": "invoice"})
        sheet = await c.post("/v1/fields", files={"file": ("a.xlsx", covenants_xlsx())})
    assert bad.status_code == 422 and sheet.status_code == 415


def test_the_extract_request_sends_the_schema_as_json_and_reads_confidence(monkeypatch, tmp_path):
    monkeypatch.setenv("DOCRAG_SARVAM_API_KEY", "sk-test")
    from app.config import get_settings

    get_settings.cache_clear()
    sent: dict = {}

    class _Resp:
        def __init__(self, code: int, body: dict) -> None:
            self.status_code, self._body, self.text = code, body, json.dumps(body)

        def json(self) -> dict:
            return self._body

    def post(url, headers, files, data, timeout):  # noqa: ANN001
        sent.update(url=url, data=data)
        return _Resp(202, {"job_id": "j-9"})

    def get(url, headers, timeout):  # noqa: ANN001
        if url.endswith("/status"):
            return _Resp(200, {"status": "completed", "usage": {"pages_succeeded": 1}})
        return _Resp(200, {"result": {"pan": "ABDPK1234Q"}, "annotations": {
            "pan": {"confidence": 0.98, "sources": [{"page_num": 1, "bbox_norm": [0, 0, 1, 1]}]}}})

    monkeypatch.setattr(sarvam_client.requests, "post", post)
    monkeypatch.setattr(sarvam_client.requests, "get", get)
    f = tmp_path / "pan.pdf"
    f.write_bytes(scanned_pdf())
    got = sarvam_client.extract_fields(str(f), {"type": "object"}, mode="advanced")
    assert sent["url"].endswith("/doc-ai/v1/job/extract")
    assert json.loads(sent["data"]["schema"]) == {"type": "object"}
    assert sent["data"]["mode"] == "advanced" and sent["data"]["language"] == "en-IN"
    assert got.fields == {"pan": "ABDPK1234Q"} and got.pages == 1
    assert got.annotations["pan"] == {"confidence": 0.98, "pages": [1]}
