"""Sarvam chat completions with tools, streamed.

Sarvam speaks the OpenAI chat-completions dialect (``/v1`` for sarvam-105b, ``/v2`` for
glm5.3) including ``tools`` / ``tool_calls``, streamed deltas and prompt caching. Plain
httpx rather than the OpenAI SDK so the two things Sarvam does differently stay visible:
it wants BOTH auth headers, and it reports an exhausted credit as HTTP 402 — which must
reach the user as "Sarvam credit is exhausted", not as a generic failure.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx


class ModelError(Exception):
    """The model call failed; ``reason`` is safe to show a user."""

    def __init__(self, reason: str, *, status: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str = ""

    def args(self) -> dict[str, Any] | None:
        """The parsed arguments; None when they are not a JSON object — the tool is then
        not run (a lost 'owner' must not turn into a whole-desk read)."""
        try:
            value = json.loads(self.arguments or "{}")
        except json.JSONDecodeError:
            return None
        return value if isinstance(value, dict) else None


@dataclass
class Turn:
    """One model call: text it wrote, tools it asked for, and what it cost."""

    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    first_token_ms: float | None = None
    elapsed_ms: float = 0.0
    finish_reason: str | None = None


def _reason(status: int, body: str) -> str:
    if status == 402:
        return "Sarvam credit is exhausted, so Chitti cannot write answers until it is topped up."
    if status == 401 or status == 403:
        return "Chitti's Sarvam key was refused."
    if status == 429:
        return "Sarvam is rate-limiting requests right now."
    if status >= 500:
        return "Sarvam is having trouble right now."
    detail = ""
    try:
        detail = str((json.loads(body).get("error") or {}).get("message") or "")[:160]
    except (ValueError, AttributeError):
        detail = ""
    return f"Sarvam refused the request (HTTP {status}){': ' + detail if detail else ''}."


class SarvamChat:
    """A pooled client for one model. ``stream`` yields text deltas as they arrive and
    returns the whole turn (tool calls assembled from their streamed fragments)."""

    def __init__(self, *, base_url: str, api_key: str, model: str,
                 reasoning_effort: str = "", max_tokens: int = 8192,
                 timeout_s: float = 45.0, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.model = model
        self.max_tokens = max_tokens
        self.reasoning_effort = reasoning_effort
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=httpx.Timeout(timeout_s, connect=5.0),
            headers={"Authorization": f"Bearer {api_key}", "api-subscription-key": api_key},
            transport=transport)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def stream(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
                     on_text: Any = None, *, attempts: int = 2, tool_choice: str = "auto",
                     reasoning_effort: str | None = None) -> Turn:
        """Run one call. ``on_text(str)`` is awaited for each text delta. A transient
        failure (network, 429, 5xx) BEFORE any text was emitted is retried once.
        ``tool_choice="none"`` keeps the tools declared but forbids calling them: Sarvam
        refuses (400) a conversation holding tool messages when no tools are declared.
        ``reasoning_effort`` overrides the client's own for this call (a hard turn may
        reason when ordinary ones do not)."""
        last: ModelError | None = None
        for attempt in range(attempts):
            emitted = False

            async def relay(text: str) -> None:
                nonlocal emitted
                emitted = True
                if on_text is not None:
                    await on_text(text)

            try:
                effort = self.reasoning_effort if reasoning_effort is None else reasoning_effort
                return await self._once(messages, tools, relay, tool_choice, effort)
            except ModelError as exc:
                last = exc
                transient = exc.status is None or exc.status == 429 or exc.status >= 500
                if emitted or not transient or attempt == attempts - 1:
                    raise
        raise last or ModelError("Sarvam did not answer.")

    async def _once(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
                    on_text: Any, tool_choice: str = "auto", effort: str = "") -> Turn:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "stream": True,
                                "temperature": 0.2, "max_tokens": self.max_tokens,
                                "stream_options": {"include_usage": True}}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice
        if effort == "none":
            # sarvam-105b reasons by default; only a JSON null turns it off (the string
            # "none" is refused with 400: "Input should be 'low', 'medium' or 'high'").
            body["reasoning_effort"] = None
        elif effort:
            body["reasoning_effort"] = effort
        turn = Turn()
        calls: dict[int, ToolCall] = {}
        started = time.perf_counter()
        try:
            async with self._client.stream("POST", "/chat/completions", json=body) as resp:
                if resp.status_code >= 300:
                    raw = (await resp.aread()).decode("utf-8", "replace")
                    raise ModelError(_reason(resp.status_code, raw), status=resp.status_code)
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        continue
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if chunk.get("usage"):
                        turn.usage = chunk["usage"]
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if choice.get("finish_reason"):
                            turn.finish_reason = choice["finish_reason"]
                        for frag in delta.get("tool_calls") or []:
                            idx = int(frag.get("index", len(calls)))
                            call = calls.setdefault(idx, ToolCall(id="", name=""))
                            if frag.get("id"):
                                call.id = frag["id"]
                            fn = frag.get("function") or {}
                            if fn.get("name"):
                                call.name = fn["name"]
                            if fn.get("arguments"):
                                call.arguments += fn["arguments"]
                        # reasoning_content (sarvam-105b's thinking) is never shown.
                        text = delta.get("content")
                        if text:
                            if turn.first_token_ms is None:
                                turn.first_token_ms = (time.perf_counter() - started) * 1000
                            turn.content += text
                            await on_text(text)
        except httpx.TimeoutException as exc:
            raise ModelError("Sarvam took too long to answer.") from exc
        except httpx.HTTPError as exc:
            raise ModelError("Chitti could not reach Sarvam.") from exc
        turn.tool_calls = [c for _, c in sorted(calls.items()) if c.name]
        for i, c in enumerate(turn.tool_calls):
            c.id = c.id or f"call_{i}"
        turn.elapsed_ms = (time.perf_counter() - started) * 1000
        return turn
