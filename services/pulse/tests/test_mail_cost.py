"""What a mail note cost on Sarvam: tokens and rupees per call, a running total, and a
model off the price list counted as unpriced rather than free."""

from __future__ import annotations

import json

import httpx
import pytest

from app.mail.extract import Extractor

pytestmark = pytest.mark.asyncio

NOTE = {"summary": "Asked for the bank statements.", "status": "waiting"}


def _sarvam(usage: dict) -> httpx.AsyncClient:
    def reply(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(NOTE)}}],
                                         "usage": usage})
    return httpx.AsyncClient(transport=httpx.MockTransport(reply))


async def test_each_sarvam_note_is_costed_and_totalled():
    usage = {"prompt_tokens": 2000, "completion_tokens": 400,
             "prompt_tokens_details": {"cached_tokens": 1000}}
    ex = Extractor("sarvam:sarvam-105b-conversations", sarvam_key="k" * 30, http=_sarvam(usage))
    await ex._sarvam("Subject: statements")
    await ex._sarvam("Subject: statements")
    one = (1000 * 10 + 1000 * 0.25 + 400 * 25) / 1e6
    assert ex.inr is not None and abs(ex.inr - 2 * one) < 1e-4
    assert (ex.tokens_in, ex.tokens_out) == (4000, 800)


async def test_a_model_off_the_price_list_makes_the_total_unpriced():
    ex = Extractor("sarvam:brand-new-model", sarvam_key="k" * 30,
                   http=_sarvam({"prompt_tokens": 10, "completion_tokens": 5}))
    await ex._sarvam("Subject: x")
    assert ex.inr is None
