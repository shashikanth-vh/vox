"""What a Sarvam call costs, by Sarvam's own billing rules.

Every service that calls Sarvam prices the call here, so a CAM, a risk grade, a Chitti
answer and an OCR job are all counted in the same rupees.

Sarvam's rules (docs.sarvam.ai, "Pricing & Credits", read 24 Dec 2026):

* Chat models bill per 1M tokens in three parts: **input**, **cached input** (prompt
  tokens Sarvam served from its prefix cache, reported as
  ``usage.prompt_tokens_details.cached_tokens``) and **output**. Cached input is the rest
  of the prompt's price at a much lower rate (sarvam-105b: ₹0.25 against ₹10).
* **Reasoning tokens are billed as output.** They are part of ``completion_tokens``;
  ``completion_tokens_details.reasoning_tokens`` says how many of them were reasoning.
* ``prompt_tokens_details`` is ``null`` on a cache miss. A missing object and
  ``cached_tokens: 0`` are kept apart (``cache_reported``) so hit rates stay honest.
* Document AI bills per page processed: Parse ₹0.50 (Digitise is Parse's old name),
  Extract ₹1 (basic) or ₹2.50 (advanced), Split ₹0.75, Classify ₹0.50.

Prices are pay-as-you-go, excluding GST. sarvam-105b's price is "introductory through
the end of 2026"; when it changes, set ``SARVAM_PRICES`` (JSON, merged over the table
below, e.g. ``{"sarvam-105b": [15, 5, 60], "doc_ai:parse": 0.5}``) rather than
editing code. A model the table does not know is reported as unpriced — never as free.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

# ₹ per 1M tokens: (input, cached input, output).
CHAT_PRICES: dict[str, tuple[float, float, float]] = {
    "sarvam-105b": (10.0, 0.25, 25.0),
    "sarvam-105b-conversations": (10.0, 0.25, 25.0),
    "glm5.3": (126.0, 20.0, 390.0),
    "glm5.3-flash": (13.5, 2.5, 45.0),
    "gemma4": (35.0, 10.0, 90.0),
    "deepseekv4.1-flash-1017": (14.0, 0.25, 55.0),
    "deepseekv4.1-flash-1017-interactive": (25.0, 0.5, 105.0),
    "deepseekv4.1-flash-1214": (14.0, 0.25, 55.0),
    "deepseekv4-pro": (115.0, 4.0, 350.0),
    "kimi-k3.1-pro": (200.0, 20.0, 950.0),
    "qwen38-27b": (18.0, 5.0, 230.0),
}

# ₹ per page processed.
DOC_AI_PRICES: dict[str, float] = {
    "parse": 0.50,
    "digitise": 0.50,
    "extract_basic": 1.00,
    "extract_advanced": 2.50,
    "split": 0.75,
    "classify": 0.50,
}

# ₹ per minute of audio (billed per second).
STT_PER_MINUTE = 0.49


def _overrides() -> dict[str, Any]:
    raw = os.environ.get("SARVAM_PRICES", "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def chat_price(model: str) -> tuple[float, float, float] | None:
    """(input, cached, output) ₹ per 1M tokens for a model, or None when unknown. A
    provider prefix ("sarvam:glm5.3") is ignored."""
    name = (model or "").split(":", 1)[-1].strip().lower()
    got = _overrides().get(name)
    if isinstance(got, (list, tuple)) and len(got) == 3:
        try:
            return float(got[0]), float(got[1]), float(got[2])
        except (TypeError, ValueError):
            pass
    return CHAT_PRICES.get(name)


def doc_ai_price(operation: str) -> float | None:
    """₹ per page for a Document AI operation ("parse", "extract_basic" …)."""
    op = (operation or "").strip().lower()
    got = _overrides().get(f"doc_ai:{op}")
    if isinstance(got, (int, float)):
        return float(got)
    return DOC_AI_PRICES.get(op)


@dataclass(frozen=True)
class TokenUse:
    """One call's tokens, split the way Sarvam bills them."""

    prompt: int = 0
    cached: int = 0
    output: int = 0
    reasoning: int = 0
    # Whether the provider said anything about its cache (a miss reports nothing).
    cache_reported: bool = False

    @property
    def uncached(self) -> int:
        return max(self.prompt - self.cached, 0)


def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def tokens_of(usage: dict[str, Any] | None) -> TokenUse:
    """Read a usage report in the OpenAI dialect Sarvam speaks (and the Responses API's
    ``input_tokens``/``output_tokens`` spelling)."""
    u = usage or {}
    prompt = _int(u.get("prompt_tokens") or u.get("input_tokens"))
    output = _int(u.get("completion_tokens") or u.get("output_tokens"))
    pdet = u.get("prompt_tokens_details") or u.get("input_tokens_details")
    cdet = u.get("completion_tokens_details") or u.get("output_tokens_details")
    cached = _int(pdet.get("cached_tokens")) if isinstance(pdet, dict) else 0
    reasoning = _int(cdet.get("reasoning_tokens")) if isinstance(cdet, dict) else 0
    return TokenUse(prompt=prompt, cached=min(cached, prompt), output=output,
                    reasoning=min(reasoning, output), cache_reported=isinstance(pdet, dict))


def chat_cost(model: str, usage: dict[str, Any] | TokenUse | None) -> dict[str, Any]:
    """What one chat call cost: ``{"inr", "input_inr", "cached_inr", "output_inr",
    "reasoning_inr", "priced"}``. Unpriced models give ``inr: None``."""
    t = usage if isinstance(usage, TokenUse) else tokens_of(usage)
    price = chat_price(model)
    if price is None:
        return {"inr": None, "input_inr": None, "cached_inr": None, "output_inr": None,
                "reasoning_inr": None, "priced": False}
    p_in, p_cached, p_out = price
    input_inr = t.uncached * p_in / 1e6
    cached_inr = t.cached * p_cached / 1e6
    output_inr = t.output * p_out / 1e6
    return {"inr": round(input_inr + cached_inr + output_inr, 6),
            "input_inr": round(input_inr, 6), "cached_inr": round(cached_inr, 6),
            "output_inr": round(output_inr, 6),
            # Already inside output_inr: shown so the price of thinking is visible.
            "reasoning_inr": round(t.reasoning * p_out / 1e6, 6), "priced": True}


def doc_ai_cost(operation: str, pages: int) -> float | None:
    """₹ for ``pages`` pages processed by a Document AI operation, or None if unknown."""
    price = doc_ai_price(operation)
    return None if price is None else round(max(int(pages or 0), 0) * price, 4)


def stt_cost(seconds: float) -> float:
    """₹ for speech-to-text audio, billed per second at the per-minute rate."""
    return round(max(float(seconds or 0.0), 0.0) / 60.0 * STT_PER_MINUTE, 4)


def cache_saving(model: str, usage: dict[str, Any] | TokenUse | None) -> float | None:
    """₹ the prefix cache saved on this call (cached tokens at the full input rate,
    minus what they were billed at)."""
    t = usage if isinstance(usage, TokenUse) else tokens_of(usage)
    price = chat_price(model)
    if price is None:
        return None
    return round(t.cached * (price[0] - price[1]) / 1e6, 6)
