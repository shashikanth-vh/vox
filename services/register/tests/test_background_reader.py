"""Release 422: the background reading of files is ONE reader for the whole service."""

from __future__ import annotations

import contextlib

from httpx import AsyncClient

from app.repositories import dedupe, fingerprint


async def test_only_one_worker_reads_files_at_a_time(client: AsyncClient):
    """Every worker process runs the same loop. Each used to read a file at the same time
    as the others — with OCR, every core of the server at 100% for hours after an upgrade."""
    async with dedupe.one_runner("dedupe-run:test") as first:
        assert first is True
        async with dedupe.one_runner("dedupe-run:test") as second:
            assert second is False, "another worker is reading: this one leaves it"
        async with dedupe.one_runner("dedupe-run:another-tenant") as other:
            assert other is True, "a different tenant's files are a different pass"
    # the pass ended (or its process did): the next one may run
    async with dedupe.one_runner("dedupe-run:test") as again:
        assert again is True


def test_ocr_is_asked_to_use_one_thread():
    assert fingerprint._ocr_env()["OMP_THREAD_LIMIT"] == "1"
    assert "PATH" in fingerprint._ocr_env(), "the rest of the environment is kept"


async def test_the_background_pass_still_reads_what_is_waiting(client: AsyncClient, monkeypatch):
    """The loop itself, once round: under the one-reader lock it reads the file that waits."""
    import asyncio

    from app import main
    from tests.test_duplicates import ADMIN, _docs, _entity, _legacy, _text_pdf

    eid = await _entity(client)
    page = [
        "ACME STEELS PRIVATE LIMITED",
        "Balance Sheet as at 31st March 2024",
        "Equity and liabilities shareholders funds share capital 1,00,000 reserves 23,45,678",
    ]
    doc = await _legacy(
        client, eid, _text_pdf(page), "Accounts.pdf", section="fin", slot="x_bg1", ctype="application/pdf"
    )
    assert "fp_v" not in ((await _docs(client, eid))[doc]["meta"] or {})

    class RoundDoneError(Exception):
        pass

    real, long_waits = asyncio.sleep, []

    async def sleep(seconds):
        if seconds >= 60:  # the wait before it starts, then the wait for the next round
            long_waits.append(seconds)
            if len(long_waits) > 1:
                raise RoundDoneError
        await real(0)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    with contextlib.suppress(RoundDoneError):
        await main._dedupe_loop(1800)
    monkeypatch.undo()
    meta = (await _docs(client, eid))[doc]["meta"]
    assert meta["fp_v"] == fingerprint.FINGERPRINT_VERSION and meta["fy_read"] == 2024
    # and the lock was given back for the next round
    tenant = (await client.get("/v1/entities/" + eid, headers=ADMIN)).json()["tenant_id"]
    async with dedupe.one_runner(f"dedupe-run:{tenant}") as free:
        assert free is True
