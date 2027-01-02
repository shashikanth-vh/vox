"""The model call: one conversation in, one structured note out.

Engines, chosen by ``PULSE_MAIL_ENGINE``:
  sarvam:<model>      Sarvam's OpenAI-compatible chat endpoint (SARVAM key) — the desk's
                      choice for mail (Dec 2026): sarvam-105b-conversations
  anthropic:<model>   Claude via the Messages API (ANTHROPIC key) — only when named
                      explicitly; ``auto`` never picks it
  stub                no model: the subject and the latest message become the note
  auto                sarvam if its key is set, else stub

The note's shape is fixed (``NOTE_KEYS``) so the filing step and the UI never
depend on which engine wrote it. A reply that is not JSON, or JSON of the wrong
shape, raises ``ExtractError``; the reader keeps the conversation for the next run.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import httpx
from evam_backend_core.sarvam_cost import chat_cost, tokens_of

from app.mail.threads import Thread

log = logging.getLogger("pulse.mail")

NOTE_KEYS = ("summary", "discussed", "decisions", "asks", "amounts", "next_step",
             "next_step_date", "signal", "signal_reason", "counterparty_name", "evidence_quote")
SIGNALS = ("RED", "AMBER", "GREEN", "NONE")

PROMPT = """You read one e-mail conversation between a climate-finance advisory desk (Evam Finance) \
and an outside party, and write the desk's record of it. Answer with ONE JSON object and nothing \
else, with exactly these keys:
- "summary": one or two sentences (max 280 characters) a colleague reads to know what this \
conversation is about and where it stands.
- "discussed": list of short phrases, the topics actually discussed.
- "decisions": list of short phrases, decisions or agreements reached (empty if none).
- "asks": list of short phrases, what each side asked the other for.
- "amounts": list of short phrases quoting any amounts, rates, tenors or terms with their context.
- "next_step": the next concrete action and who owns it, or null.
- "next_step_date": that action's date as YYYY-MM-DD if the mail names or implies one, else null.
- "signal": "RED" if the conversation carries a credit or reputational risk (default, dispute, \
regulator, fraud, delay in payments, withdrawal), "AMBER" if a concern worth watching, "GREEN" if \
clearly positive news for the relationship (mandate won, sanction received, funds raised), else "NONE".
- "signal_reason": one sentence on why, or null.
- "counterparty_name": the outside person's name as written, or null.
- "evidence_quote": one short verbatim quote (max 200 characters) from the mail that best \
supports the summary.
Quote facts from the mail; do not invent amounts or dates. Do not describe the e-mail \
("the sender writes"); state what was discussed."""


class ExtractError(RuntimeError):
    pass


class EngineUnavailableError(ExtractError):
    """The model refused for the whole ACCOUNT, not for this conversation: no credit
    left, a bad or revoked key, a quota or rate limit, an outage. Every conversation
    would fail the same way, so the reader pauses instead of using up retries."""


def _account_wide(status: int, msg: str) -> bool:
    return (status in (401, 402, 403, 429) or status >= 500
            or (status == 400 and bool(re.search(r"credit balance|billing|quota|insufficient|"
                                                 r"exceeded|plans? (&|and) billing", msg or "", re.I))))


SARVAM_DEFAULT_MODEL = "sarvam-105b-conversations"
SARVAM_TOKEN_CEILING = 16384     # the most room an answer is ever given


def resolve_engine(engine: str, anthropic_key: str, sarvam_key: str) -> str:
    e = (engine or "auto").strip()
    if e == "sarvam":
        return f"sarvam:{SARVAM_DEFAULT_MODEL}"
    if e != "auto":
        return e
    # The desk reads its mail with Sarvam (Dec 2026); Claude only when named.
    if sarvam_key.strip():
        return f"sarvam:{SARVAM_DEFAULT_MODEL}"
    return "stub"


_MEETING_HEAD = (
    "This is NOT an e-mail exchange: it is the AI-written notes (Google Gemini) of a "
    "MEETING. Write the desk's record of the meeting itself: what was discussed and "
    "agreed, and the next steps. \"counterparty_name\" is the main outside attendee, "
    "if the notes name one.\n")


_ONLY = (
    "This was the desk's OWN meeting and it covered more than one matter. Write the record "
    "for {company} ONLY: what was said about {company}, what was agreed about it and the next "
    "steps for it. Leave out every other company and every internal matter (people, leave, "
    "pay, the office). If almost nothing was said about {company}, say that little and no more.\n")


def _about(t: Thread, name: str, cap: int = 12_000) -> str:
    """Long notes, cut to their opening and the passages that name the company — so its
    part is what the model reads, wherever in the meeting it came up."""
    raw = t.text(400_000)
    if len(raw) <= cap:
        return raw
    keep = [(0, 2500)]
    rx = re.compile(r"\W+".join(re.escape(w) for w in name.split()), re.I)
    for m in rx.finditer(raw):
        keep.append((max(0, m.start() - 1200), min(len(raw), m.end() + 1800)))
    keep.sort()
    spans: list[list[int]] = []
    for a, b in keep:
        if spans and a <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    return "\n[…]\n".join(raw[a:b] for a, b in spans)[:cap]


def _conversation(t: Thread, company: str | None, *, meeting: bool = False, only: str = "") -> str:
    if meeting:
        head = _MEETING_HEAD + f"Meeting: {t.meeting_title}\nDate: {t.first.date.strftime('%Y-%m-%d')}\n"
    else:
        head = f"Subject: {t.subject}\n"
    if company and only:
        return head + _ONLY.format(company=company) + "\n" + _about(t, only)
    if company:
        head += f"The desk believes this {'meeting' if meeting else 'conversation'} concerns: {company}\n"
    return head + "\n" + t.text()


def _answer_text(message: dict[str, Any], key: str = "summary") -> str:
    """The answer in a chat reply: ``content`` without any <think> block; when the
    model left its answer inside ``reasoning_content`` instead, the JSON object in it."""
    content = re.sub(r"<think>.*?</think>", "", str(message.get("content") or ""), flags=re.S).strip()
    if content:
        return content
    reasoning = re.sub(r"<think>|</think>", "", str(message.get("reasoning_content") or ""))
    dec = json.JSONDecoder()
    best = ""
    i = 0
    while (j := reasoning.find("{", i)) >= 0:
        try:
            obj, end = dec.raw_decode(reasoning[j:])
        except ValueError:
            i = j + 1
            continue
        if isinstance(obj, dict) and key in obj:
            best = reasoning[j:j + end]
        i = j + end
    return best


def _parse(raw: str) -> dict[str, Any]:
    return normalise_note(_raw_json(raw))


def _raw_json(raw: str) -> dict[str, Any]:
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ExtractError("the model did not answer with JSON")
    try:
        obj = json.loads(text[start:end + 1])
    except ValueError as exc:
        # Release 444: the model sometimes writes its answer and then MORE — the same
        # object a second time, or a remark with a brace in it ("Extra data: line 2
        # column 1", a 50-interaction brief in production, 2 Jan 2027). The answer is
        # there and whole: it is read, and what follows it is left.
        obj = _whole_object(text)
        if obj is None:
            raise ExtractError(f"the model's JSON did not parse: {exc}") from exc
    if not isinstance(obj, dict):
        raise ExtractError("the model's answer is not an object")
    return obj


def _whole_object(text: str) -> dict[str, Any] | None:
    """The fullest complete JSON object in a reply that holds more than one thing (the
    first of them when two are as long, as when the answer is written twice)."""
    dec = json.JSONDecoder()
    best: dict[str, Any] | None = None
    size, i = 0, 0
    while (j := text.find("{", i)) >= 0:
        try:
            obj, end = dec.raw_decode(text[j:])
        except ValueError:
            i = j + 1
            continue
        if isinstance(obj, dict) and end > size:
            best, size = obj, end
        i = j + end
    return best


def normalise_note(obj: dict[str, Any]) -> dict[str, Any]:
    note: dict[str, Any] = {}
    note["summary"] = str(obj.get("summary") or "").strip()[:280]
    for k in ("discussed", "decisions", "asks", "amounts"):
        v = obj.get(k) or []
        if isinstance(v, str):
            v = [v]
        note[k] = [str(x).strip() for x in v if str(x).strip()][:12]
    ns = obj.get("next_step")
    note["next_step"] = str(ns).strip()[:300] if ns else None
    d = obj.get("next_step_date")
    note["next_step_date"] = d if isinstance(d, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) else None
    sig = str(obj.get("signal") or "NONE").strip().upper()
    note["signal"] = sig if sig in SIGNALS else "NONE"
    sr = obj.get("signal_reason")
    note["signal_reason"] = str(sr).strip()[:300] if sr else None
    cn = obj.get("counterparty_name")
    note["counterparty_name"] = str(cn).strip()[:200] if cn else None
    q = obj.get("evidence_quote")
    note["evidence_quote"] = str(q).strip()[:200] if q else None
    if not note["summary"]:
        raise ExtractError("the model's note has no summary")
    return note


def stub_note(t: Thread) -> dict[str, Any]:
    """No model: an honest, plain note so the pipeline works offline (tests, a box
    without keys). Marked as such in the summary."""
    last = t.last
    excerpt = re.sub(r"\s+", " ", last.text)[:180]
    return normalise_note({
        "summary": f"{t.subject}: {excerpt}" if excerpt else t.subject,
        "discussed": [t.subject], "decisions": [], "asks": [], "amounts": [],
        "next_step": None, "next_step_date": None, "signal": "NONE", "signal_reason": None,
        "counterparty_name": None,   # the reader names the outside party itself
        "evidence_quote": excerpt[:200] or None,
    })


class Extractor:
    def __init__(self, engine: str, *, anthropic_key: str = "", sarvam_key: str = "",
                 sarvam_base_url: str = "https://api.sarvam.ai/v1",
                 http: httpx.AsyncClient | None = None, timeout_s: float = 180.0,
                 sarvam_max_tokens: int = 4096) -> None:
        self.engine = resolve_engine(engine, anthropic_key, sarvam_key)
        self.sarvam_max_tokens = max(1024, int(sarvam_max_tokens))
        self.anthropic_key = anthropic_key.strip()
        self.sarvam_key = sarvam_key.strip()
        self.sarvam_base_url = sarvam_base_url.rstrip("/")
        self._http = http or httpx.AsyncClient(timeout=timeout_s)
        self._own_http = http is None
        self.calls = 0
        self.tokens_in = 0
        self.tokens_out = 0
        # Sarvam's bill for these notes, by its price list; None once a call is on a model
        # the list does not price (never counted as free).
        self.inr: float | None = 0.0

    async def aclose(self) -> None:
        if self._own_http:
            await self._http.aclose()

    @property
    def provider(self) -> str:
        return self.engine.split(":", 1)[0]

    @property
    def model(self) -> str:
        return self.engine.split(":", 1)[1] if ":" in self.engine else ""

    async def note(self, t: Thread, company: str | None = None, *, meeting: bool = False,
                   only: str = "") -> dict[str, Any]:
        """``only`` (the company's name as the notes write it): the desk's own meeting,
        which may cover several matters — the record keeps to what was said about
        ``company``."""
        if self.provider == "stub":
            return stub_note(t)
        convo = _conversation(t, company, meeting=meeting, only=only)
        self.calls += 1
        if self.provider == "anthropic":
            return await self._anthropic(convo)
        if self.provider == "sarvam":
            return await self._sarvam(convo)
        raise ExtractError(f"unknown engine '{self.engine}'")

    async def ask_json(self, system: str, content: str, *, key: str,
                       max_tokens: int = 1024) -> dict[str, Any]:
        """Any one-shot question answered with a JSON object holding ``key`` (the
        document placer's). Raises EngineUnavailableError / ExtractError like ``note``."""
        if self.provider == "stub":
            raise EngineUnavailableError("no model engine (stub)")
        self.calls += 1
        if self.provider == "anthropic":
            return await self._anthropic(content, system=system, parse=_raw_json, max_tokens=max_tokens)
        if self.provider == "sarvam":
            return await self._sarvam(content, system=system, parse=_raw_json, key=key,
                                      max_tokens=max_tokens)
        raise ExtractError(f"unknown engine '{self.engine}'")

    async def _anthropic(self, convo: str, *, system: str = "", parse: Any = None,
                         max_tokens: int = 1200) -> dict[str, Any]:
        if not self.anthropic_key:
            raise EngineUnavailableError("ANTHROPIC key is not set for the mail engine")
        r = await self._http.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": self.anthropic_key, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"},
            # No temperature: the current Claude models refuse the parameter outright
            # ("`temperature` is deprecated for this model", HTTP 400, staging 3 Nov).
            json={"model": self.model, "max_tokens": max_tokens,
                  "system": system or PROMPT, "messages": [{"role": "user", "content": convo}]})
        body = _json(r)
        if r.status_code != 200:
            err = (body.get("error") or {}).get("message") or r.text[:200]
            kind = EngineUnavailableError if _account_wide(r.status_code, err) else ExtractError
            raise kind(f"Claude refused the request (HTTP {r.status_code}): {err}")
        usage = body.get("usage") or {}
        self.tokens_in += int(usage.get("input_tokens") or 0)
        self.tokens_out += int(usage.get("output_tokens") or 0)
        text = "".join(str(c.get("text") or "") for c in body.get("content") or []
                       if c.get("type") == "text")
        return (parse or _parse)(text)

    async def _sarvam(self, convo: str, *, system: str = "", parse: Any = None, key: str = "summary",
                      max_tokens: int | None = None) -> dict[str, Any]:
        """Sarvam's chat endpoint, with what VOCX learned in the field: one auth header
        at a time (both at once can itself be refused), NO reasoning_effort field (its
        presence switches sarvam-105b into thinking mode), the answer salvaged from
        reasoning_content when content is empty, and a bigger budget when the model
        reasoned past it."""
        if not self.sarvam_key:
            raise EngineUnavailableError("SARVAM_API_KEY is not set for the mail engine")
        body: dict[str, Any] = {
            "model": self.model or SARVAM_DEFAULT_MODEL, "temperature": 0,
            "max_tokens": max(max_tokens or 0, self.sarvam_max_tokens),
            "messages": [{"role": "system", "content": system or PROMPT}, {"role": "user", "content": convo}]}
        styles = [{"api-subscription-key": self.sarvam_key},
                  {"Authorization": f"Bearer {self.sarvam_key}"}]
        style = 0
        transient = 2
        while True:
            try:
                r = await self._http.post(f"{self.sarvam_base_url}/chat/completions",
                                          headers={**styles[style], "content-type": "application/json"},
                                          json=body)
            except httpx.HTTPError as exc:
                if transient:
                    transient -= 1
                    await asyncio.sleep(3)
                    continue
                raise EngineUnavailableError(f"Sarvam could not be reached: {exc}") from exc
            payload = _json(r)
            if r.status_code in (401, 403) and style == 0:
                style = 1                       # the other header style, once
                continue
            if (r.status_code >= 500 or r.status_code == 429) and transient:
                transient -= 1
                await asyncio.sleep(3 if r.status_code >= 500 else 10)
                continue
            if r.status_code != 200:
                err = payload.get("error") or {}
                msg = err.get("message") if isinstance(err, dict) else str(err)
                why = msg or r.text[:200]
                kind = EngineUnavailableError if _account_wide(r.status_code, why) else ExtractError
                raise kind(f"Sarvam refused the request (HTTP {r.status_code}): {why}")
            usage = payload.get("usage") or {}
            self.tokens_in += int(usage.get("prompt_tokens") or 0)
            self.tokens_out += int(usage.get("completion_tokens") or 0)
            used, cost = tokens_of(usage), chat_cost(body["model"], usage)["inr"]
            self.inr = None if cost is None or self.inr is None else self.inr + cost
            log.info("mail_llm_call engine=%s input_tokens=%d cached_tokens=%d output_tokens=%d "
                     "reasoning_tokens=%d inr=%s", self.engine, used.prompt, used.cached, used.output,
                     used.reasoning, "-" if cost is None else f"{cost:.4f}",
                     extra={"event": "mail_llm_call", "engine": self.engine,
                            "input_tokens": used.prompt, "cached_tokens": used.cached,
                            "output_tokens": used.output, "reasoning_tokens": used.reasoning,
                            "inr": cost, "inr_total": None if self.inr is None else round(self.inr, 4)})
            choices = payload.get("choices") or []
            choice = choices[0] if choices else {}
            text = _answer_text(choice.get("message") or {}, key)
            cut = choice.get("finish_reason") == "length"
            roomy = body["max_tokens"] < SARVAM_TOKEN_CEILING
            if text:
                try:
                    return (parse or _parse)(text)
                except ExtractError:
                    # Release 443: an answer that STOPPED AT THE BUDGET is half a JSON
                    # object ("Unterminated string…", a long company's brief in
                    # production, 2 Jan 2027). It is asked again with twice the room, as
                    # an empty answer always was; only an answer the model finished and
                    # still got wrong is an error.
                    if not cut:
                        raise
                    if not roomy:
                        raise ExtractError(
                            "Sarvam's answer was cut off at its length limit "
                            f"({body['max_tokens']} tokens) before it was complete") from None
            if cut and roomy:
                body["max_tokens"] = min(body["max_tokens"] * 2, SARVAM_TOKEN_CEILING)
                continue
            raise ExtractError("Sarvam answered without content"
                               + (" (it used the whole token budget)" if cut else ""))


def _json(r: httpx.Response) -> dict[str, Any]:
    try:
        body = r.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
