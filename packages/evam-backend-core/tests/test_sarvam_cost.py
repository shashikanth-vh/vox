"""Sarvam's billing rules, applied: cached input at its own rate, reasoning as output,
unknown models never priced as free."""

from __future__ import annotations

import pytest

from evam_backend_core import sarvam_cost as sc


def test_cached_input_is_billed_at_the_cached_rate_and_the_rest_at_full_rate():
    usage = {"prompt_tokens": 10_000, "completion_tokens": 2_000,
             "prompt_tokens_details": {"cached_tokens": 6_000}}
    cost = sc.chat_cost("sarvam-105b", usage)
    # 4,000 uncached at ₹10/M + 6,000 cached at ₹0.25/M + 2,000 out at ₹25/M
    assert cost["input_inr"] == pytest.approx(0.04)
    assert cost["cached_inr"] == pytest.approx(0.0015)
    assert cost["output_inr"] == pytest.approx(0.05)
    assert cost["inr"] == pytest.approx(0.0915)
    assert sc.cache_saving("sarvam-105b", usage) == pytest.approx(6_000 * 9.75 / 1e6)


def test_reasoning_is_output_and_is_shown_separately():
    usage = {"prompt_tokens": 1_000, "completion_tokens": 3_000,
             "completion_tokens_details": {"reasoning_tokens": 2_500}}
    t = sc.tokens_of(usage)
    assert (t.output, t.reasoning) == (3_000, 2_500)
    cost = sc.chat_cost("sarvam:sarvam-105b", usage)
    assert cost["output_inr"] == pytest.approx(0.075)
    assert cost["reasoning_inr"] == pytest.approx(0.0625)


def test_a_cache_miss_and_a_zero_hit_are_told_apart():
    miss = sc.tokens_of({"prompt_tokens": 5, "prompt_tokens_details": None})
    zero = sc.tokens_of({"prompt_tokens": 5, "prompt_tokens_details": {"cached_tokens": 0}})
    assert not miss.cache_reported and zero.cache_reported
    assert miss.cached == zero.cached == 0


def test_an_unknown_model_is_unpriced_not_free():
    cost = sc.chat_cost("some-new-model", {"prompt_tokens": 100})
    assert cost["priced"] is False and cost["inr"] is None


def test_prices_can_be_overridden_when_introductory_pricing_ends(monkeypatch):
    monkeypatch.setenv("SARVAM_PRICES", '{"sarvam-105b": [15, 5, 60], "doc_ai:parse": 0.4}')
    assert sc.chat_price("sarvam-105b") == (15.0, 5.0, 60.0)
    assert sc.doc_ai_cost("parse", 10) == pytest.approx(4.0)
    monkeypatch.setenv("SARVAM_PRICES", "not json")
    assert sc.chat_price("sarvam-105b") == (10.0, 0.25, 25.0)


def test_document_ai_and_speech_are_priced_per_page_and_per_second():
    assert sc.doc_ai_cost("digitise", 40) == pytest.approx(20.0)
    assert sc.doc_ai_cost("extract_advanced", 2) == pytest.approx(5.0)
    assert sc.doc_ai_cost("unknown-op", 3) is None
    assert sc.stt_cost(90) == pytest.approx(0.735)


def test_glm_costs_more_than_105b_for_the_same_tokens():
    usage = {"prompt_tokens": 1_000_000, "completion_tokens": 100_000}
    assert sc.chat_cost("glm5.3", usage)["inr"] == pytest.approx(165.0)
    assert sc.chat_cost("sarvam-105b", usage)["inr"] == pytest.approx(12.5)
