"""Studio: the Admin's chat bench over Sarvam's APIs.

What must hold: only an Admin gets in, and only where the deployment opted in; only the
Sarvam / GLM catalogue is reachable; the stream carries reasoning apart from the answer
and ends with the token counts Sarvam reported (never an estimate); every call — failed
and stopped ones too — lands in the usage ledger; long text is cut at sentence
boundaries for the language APIs; a file part that cannot be read is named.
"""

from __future__ import annotations

import base64
import io
import json
import wave
import zipfile

import httpx

from app.config import get_settings
from app.studio import MODELS, chunks, usage_fields, wav_seconds


def _app(monkeypatch, *, enabled: bool = True, secret: str = ""):
    monkeypatch.setenv("WORKFLOWS_API_KEYS", "k")
    monkeypatch.setenv("WORKFLOWS_SARVAM_API_KEY", "sk-test")
    monkeypatch.setenv("WORKFLOWS_STUDIO_ENABLED", "true" if enabled else "false")
    monkeypatch.setenv("WORKFLOWS_INTERNAL_SIGNING_SECRET", secret)
    monkeypatch.setenv("WORKFLOWS_DOCRAG_URL", "")
    get_settings.cache_clear()
    from app.api import create_app

    app = create_app()
    app.state.oidc = None
    app.state.temporal = None
    return app


class _Stream:
    def __init__(self, status: int, lines: list[str], ctype: str = "text/event-stream"):
        self.status_code = status
        self.headers = {"content-type": ctype}
        self._lines = lines

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):  # noqa: ANN002
        return False

    async def aread(self) -> bytes:
        return "\n".join(self._lines).encode()

    async def aiter_lines(self):
        for line in self._lines:
            yield line


class _Sarvam:
    """Sarvam as Studio sees it: a streamed chat, and JSON for the language APIs."""

    def __init__(self, chat: _Stream | None = None) -> None:
        self.chat = chat
        self.sent: list[tuple[str, dict]] = []

    # Sarvam's /v2/models as the desk's key saw it (Nov 2026): Kimi and DeepSeek V4 Pro
    # are beta and not enabled for the key. None = the listing cannot be read.
    models: list[dict] | None = [
        {"id": i, "whitelisted": True} for i in (
            "glm5.3", "glm5.3-flash", "sarvam-105b", "sarvam-105b-conversations",
            "deepseekv4.1-flash-1017")] + [
        {"id": "deepseekv4-pro", "beta": True, "whitelisted": False},
        {"id": "kimi-k3", "beta": True, "whitelisted": False}]

    async def get(self, url, **kw):  # noqa: ANN001, ANN003
        req = httpx.Request("GET", str(url))
        if self.models is None:
            return httpx.Response(503, request=req)
        return httpx.Response(200, json={"data": self.models}, request=req)

    def stream(self, method, url, **kw):  # noqa: ANN001, ANN003
        self.sent.append((str(url), kw.get("json") or {}))
        return self.chat

    async def post(self, url, **kw):  # noqa: ANN001, ANN003
        u = str(url)
        self.sent.append((u, kw.get("json") or kw.get("data") or {}))
        req = httpx.Request("POST", u)
        if u.endswith("/translate"):
            text = kw["json"]["input"]
            return httpx.Response(200, json={"translated_text": f"<{len(text)}>",
                                             "source_language_code": "en-IN"}, request=req)
        if u.endswith("/speech-to-text"):
            return httpx.Response(200, json={"transcript": f"part{len(self.sent)}",
                                             "language_code": "hi-IN"}, request=req)
        if u.endswith("/text-lid"):
            return httpx.Response(400, json={"error": {"message": "input too short"}},
                                  request=req)
        return httpx.Response(404, request=req)


def _sse(*events: dict) -> list[str]:
    return [f"data: {json.dumps(e)}" for e in events] + ["data: [DONE]"]


async def _call(app, method: str, path: str, roles: str = "Admin", **kw):  # noqa: ANN001, ANN003
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://orch") as c:
        return await c.request(method, path, headers={
            "X-API-Key": "k", "X-Tenant": "EVAM", "X-User-Email": "admin@evamfinance.com",
            "X-User-Roles": roles}, **kw)


def _lines(resp: httpx.Response) -> list[dict]:
    return [json.loads(x) for x in resp.text.splitlines() if x.strip()]


async def test_only_an_admin_gets_in_and_only_where_studio_is_enabled(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    assert (await _call(app, "GET", "/v1/studio/config", roles="Management")).status_code == 403
    ok = await _call(app, "GET", "/v1/studio/config")
    assert ok.status_code == 200, ok.text
    # Sarvam's own models and GLM — nothing else is offered.
    # Models on Sarvam's API only — its own, GLM, DeepSeek and Kimi.
    assert {m["family"] for m in ok.json()["models"]} == {"Sarvam", "GLM", "DeepSeek", "Kimi"}

    off = _app(monkeypatch, enabled=False)
    off.state.http = _Sarvam()
    assert (await _call(off, "GET", "/v1/studio/config")).status_code == 404
    # A non-Admin is refused before learning whether the deployment runs Studio.
    assert (await _call(off, "GET", "/v1/studio/config", roles="BDRM")).status_code == 403


async def test_a_forged_role_header_does_not_open_studio_in_production(monkeypatch):
    # With the signed context on, roles come only from the gateway's token.
    app = _app(monkeypatch, secret="s" * 32)
    app.state.http = _Sarvam()
    assert (await _call(app, "GET", "/v1/studio/config")).status_code == 403


async def test_chat_streams_reasoning_apart_from_the_answer_and_counts_tokens(monkeypatch):
    app = _app(monkeypatch)
    sarvam = _Sarvam(_Stream(200, _sse(
        {"choices": [{"delta": {"reasoning_content": "Think"}}]},
        {"choices": [{"delta": {"content": "Hello"}}]},
        {"choices": [{"delta": {"content": " there"}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 19, "completion_tokens": 18,
                                  "total_tokens": 37,
                                  "completion_tokens_details": {"reasoning_tokens": 10}}})))
    app.state.http = sarvam
    r = await _call(app, "POST", "/v1/studio/chat", json={
        "model": "glm5.3", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200, r.text
    events = _lines(r)
    assert [e["type"] for e in events] == ["start", "reasoning", "text", "text", "usage", "done"]
    assert "".join(e["text"] for e in events if e["type"] == "text") == "Hello there"
    usage = events[-2]
    assert (usage["reported"], usage["prompt_tokens"], usage["completion_tokens"],
            usage["reasoning_tokens"], usage["total_tokens"]) == (True, 19, 18, 10, 37)
    # GLM is always sent an effort (without one it reasons until the budget is spent).
    url, body = sarvam.sent[0]
    assert url.endswith("/v2/chat/completions") and body["reasoning_effort"] == "low"
    ledger = app.state.studio_ledger.snapshot("admin@evamfinance.com")
    assert ledger["you"]["total_tokens"] == 37
    assert ledger["you"]["by_model"]["glm5.3"]["calls"] == 1


async def test_usage_sarvam_did_not_report_is_said_so_not_guessed(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam(_Stream(200, _sse(
        {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})))
    r = await _call(app, "POST", "/v1/studio/chat", json={
        "model": "sarvam-105b-conversations", "messages": [{"role": "user", "content": "x"}]})
    usage = next(e for e in _lines(r) if e["type"] == "usage")
    assert usage["reported"] is False and "total_tokens" not in usage


async def test_a_sarvam_refusal_reaches_the_screen_in_its_own_words(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam(_Stream(400, [json.dumps(
        {"error": {"message": "'reasoning_effort' must be one of low, high, max."}})],
        ctype="application/json"))
    r = await _call(app, "POST", "/v1/studio/chat", json={
        "model": "glm5.3", "messages": [{"role": "user", "content": "x"}]})
    err = next(e for e in _lines(r) if e["type"] == "error")
    assert "HTTP 400" in err["message"] and "must be one of" in err["message"]
    assert app.state.studio_ledger.snapshot("admin@evamfinance.com")["you"]["failed"] == 1


async def test_reasoning_that_eats_the_budget_is_named(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam(_Stream(200, _sse(
        {"choices": [{"delta": {"reasoning_content": "hmm"}, "finish_reason": "length"}]})))
    r = await _call(app, "POST", "/v1/studio/chat", json={
        "model": "sarvam-105b", "max_tokens": 100,
        "messages": [{"role": "user", "content": "x"}]})
    err = next(e for e in _lines(r) if e["type"] == "error")
    assert "100 tokens" in err["message"] and "reasoning" in err["message"]


async def test_the_catalogue_and_each_models_limits_are_enforced(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    msg = [{"role": "user", "content": "x"}]
    assert (await _call(app, "POST", "/v1/studio/chat", json={
        "model": "gemma4", "messages": msg})).status_code == 422
    assert (await _call(app, "POST", "/v1/studio/chat", json={
        "model": "glm5.3", "reasoning_effort": "medium", "messages": msg})).status_code == 422
    pic = [{"role": "user", "content": "what is this", "images": ["data:image/png;base64,AA=="]}]
    refused = await _call(app, "POST", "/v1/studio/chat", json={"model": "glm5.3",
                                                              "messages": pic})
    assert refused.status_code == 422 and "GLM 5.3 Flash" in refused.text
    assert MODELS["glm5.3-flash"]["images"] is True


async def test_long_text_is_translated_in_sentence_pieces_and_joined(monkeypatch):
    app = _app(monkeypatch)
    sarvam = _Sarvam()
    app.state.http = sarvam
    text = ("The loan was sanctioned. " * 120).strip()
    r = await _call(app, "POST", "/v1/studio/translate", json={
        "input": text, "source_language_code": "en-IN", "target_language_code": "ta-IN"})
    assert r.status_code == 200, r.text
    sent = [b["input"] for u, b in sarvam.sent if u.endswith("/translate")]
    assert len(sent) == r.json()["pieces"] > 1
    assert all(len(p) <= 1800 and p.endswith(".") for p in sent)
    assert app.state.studio_ledger.snapshot("x")["everyone"]["characters"] == len(text)


async def test_mayura_is_refused_a_language_it_does_not_read(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    r = await _call(app, "POST", "/v1/studio/translate", json={
        "input": "x", "model": "mayura:v1", "target_language_code": "sa-IN"})
    assert r.status_code == 422 and "sarvam-translate" in r.text


async def test_a_language_api_refusal_is_reported_and_counted(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    r = await _call(app, "POST", "/v1/studio/detect-language", json={"input": "a"})
    assert r.status_code == 502 and "input too short" in r.text
    assert app.state.studio_ledger.recent[0]["ok"] is False


def _wav(seconds: float) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * seconds))
    return buf.getvalue()


async def test_a_long_recording_is_transcribed_clip_by_clip_and_timed(monkeypatch):
    app = _app(monkeypatch)
    sarvam = _Sarvam()
    app.state.http = sarvam
    clips = [base64.b64encode(_wav(s)).decode() for s in (25.0, 5.5)]
    r = await _call(app, "POST", "/v1/studio/transcribe", json={"clips_b64": clips})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["clips"] == 2 and body["audio_seconds"] == 30.5
    assert body["transcript"] == "part1 part2" and body["language"] == "Hindi"
    assert sarvam.sent[0][1]["model"] == "saarika:v2.5"


async def test_files_are_read_and_an_unreadable_part_is_named(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("notes.txt", "Revenue grew 20%.")
        z.writestr("photo.bin", b"\x00\x01\x02 binary")
    r = await _call(app, "POST", "/v1/studio/files", json={
        "name": "pack.zip", "data_b64": base64.b64encode(buf.getvalue()).decode()})
    assert r.status_code == 200, r.text
    body = r.json()
    assert "Revenue grew 20%." in body["text"] and "pack.zip / notes.txt" in body["text"]
    assert [s["file"] for s in body["skipped"]] == ["pack.zip / photo.bin"]
    assert body["skipped"][0]["reason"]


def test_chunks_cut_at_boundaries_and_never_exceed_the_limit():
    text = "First paragraph here.\n\n" + "Sentence one. Sentence two! " * 40 + "tail"
    pieces = chunks(text, 200)
    assert all(0 < len(p) <= 200 for p in pieces)
    assert " ".join(pieces).replace("\n\n", " ").split() == text.split()
    assert chunks("short", 200) == ["short"] and chunks("   ", 10) == []
    # No boundary at all still splits, at the limit.
    assert [len(p) for p in chunks("x" * 450, 200)] == [200, 200, 50]


def test_usage_fields_and_wav_seconds():
    assert usage_fields(None)["total_tokens"] == 0
    assert usage_fields({"prompt_tokens": 3, "completion_tokens": 4})["total_tokens"] == 7
    assert wav_seconds(_wav(1.25)) == 1.25 and wav_seconds(b"OggS....") is None


_MASTER = "\n".join([
    "BLOCK A: RULES", "Rs. lakh, one decimal.",
    "BLOCK B: SECTIONS",
    "SECTION 1: EXECUTIVE SUMMARY (300-400 words)", "Summarise the credit.",
    "SECTION 2: FINANCIAL ANALYSIS", "Analyse the statements.",
    "SECTION 3: RECOMMENDATION", "Recommend.",
])


async def test_the_playground_shows_the_prompts_the_pipeline_really_sends(monkeypatch):
    from app import cam_pipeline as cp

    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    r = await _call(app, "GET", "/v1/studio/prompts")
    assert r.status_code == 200, r.text
    body = r.json()
    stages = {s["id"]: s["template"] for s in body["stages"]}
    assert stages["digest"] == cp.DIGEST_TASK and stages["repair"] == cp.REPAIR_TASK
    # The IRG's own sections, composed by the same section_task the pipeline uses.
    irg = body["irg"]
    assert irg["sections"] and irg["system"].startswith(body["cam_system"])
    assert all(s["instruction"].startswith("Write ONLY this part") for s in irg["sections"])
    assert (await _call(app, "GET", "/v1/studio/prompts", roles="BDRM")).status_code == 403


async def test_a_master_prompt_is_split_into_section_instructions(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    r = await _call(app, "POST", "/v1/studio/prompts/master", json={"text": _MASTER})
    assert r.status_code == 200, r.text
    body = r.json()
    assert [s["heading"] for s in body["sections"]] == [
        "SECTION 1: EXECUTIVE SUMMARY", "SECTION 2: FINANCIAL ANALYSIS",
        "SECTION 3: RECOMMENDATION"]
    first = body["sections"][0]
    assert first["words"] == [300, 400] and "Summarise the credit." in first["instruction"]
    assert "Rs. lakh, one decimal." in body["system"]
    flat = await _call(app, "POST", "/v1/studio/prompts/master", json={"text": "Just write."})
    assert flat.status_code == 422 and "SECTION" in flat.text


async def test_a_master_prompt_on_the_register_is_read_as_the_admin(monkeypatch):
    app = _app(monkeypatch)
    seen: list[dict] = []

    class _Register(_Sarvam):
        async def get(self, url, **kw):  # noqa: ANN001, ANN003
            seen.append(kw.get("headers") or {})
            return httpx.Response(200, content=_MASTER.encode(),
                                  headers={"content-type": "text/markdown"},
                                  request=httpx.Request("GET", str(url)))

    app.state.http = _Register()
    r = await _call(app, "POST", "/v1/studio/prompts/master", json={"doc_id": "p-1"})
    assert r.status_code == 200, r.text
    assert len(r.json()["sections"]) == 3
    # The register read carries the Admin, not just the service key.
    assert seen[0].get("X-User-Email") == "admin@evamfinance.com"


async def test_a_playground_run_is_counted_as_a_prompt(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam(_Stream(200, _sse(
        {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6}})))
    r = await _call(app, "POST", "/v1/studio/chat", json={
        "model": "glm5.3", "purpose": "prompt", "system": "sys",
        "messages": [{"role": "user", "content": "x"}]})
    assert r.status_code == 200
    assert app.state.studio_ledger.recent[0]["api"] == "prompt"


async def test_a_beta_model_the_key_cannot_use_is_named_not_called(monkeypatch):
    app = _app(monkeypatch)
    sarvam = _Sarvam(_Stream(200, _sse(
        {"choices": [{"delta": {"content": "Red"}, "finish_reason": "stop"}]})))
    app.state.http = sarvam
    offer = {m["id"]: m for m in (await _call(app, "GET", "/v1/studio/config")).json()["models"]}
    assert offer["kimi-k3"]["available"] is False and "beta" in offer["kimi-k3"]["access_note"]
    assert offer["deepseekv4.1-flash-1017"]["available"] is True
    r = await _call(app, "POST", "/v1/studio/chat", json={
        "model": "kimi-k3", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 409 and "Sarvam support" in r.text
    assert not [u for u, _ in sarvam.sent if "chat/completions" in u]   # nothing spent
    # DeepSeek Flash is enabled: it reads pictures and can be told not to think.
    ok = await _call(app, "POST", "/v1/studio/chat", json={
        "model": "deepseekv4.1-flash-1017", "reasoning_effort": "none",
        "messages": [{"role": "user", "content": "colour?",
                      "images": ["data:image/png;base64,AA=="]}]})
    assert ok.status_code == 200 and "Red" in ok.text
    assert sarvam.sent[-1][1]["reasoning_effort"] == "none"


async def test_an_unreadable_model_listing_offers_everything_and_lets_sarvam_decide(monkeypatch):
    app = _app(monkeypatch)
    sarvam = _Sarvam(_Stream(400, [json.dumps(
        {"error": {"message": "This model is currently in beta and not available."}})],
        ctype="application/json"))
    sarvam.models = None
    app.state.http = sarvam
    offer = (await _call(app, "GET", "/v1/studio/config")).json()["models"]
    assert all(m["available"] is None for m in offer)
    r = await _call(app, "POST", "/v1/studio/chat", json={
        "model": "kimi-k3", "messages": [{"role": "user", "content": "hi"}]})
    err = next(e for e in _lines(r) if e["type"] == "error")
    assert "currently in beta" in err["message"]


async def test_each_language_api_offers_and_takes_only_what_sarvam_covers(monkeypatch):
    # Found live (23 Nov 2026): transliteration and Saarika answer a bare 400 for the
    # twelve smaller languages; Saaras v3 hears all 23; Bulbul's twelve are a beta.
    app = _app(monkeypatch)
    sarvam = _Sarvam()
    app.state.http = sarvam
    cfg = (await _call(app, "GET", "/v1/studio/config")).json()
    assert len(cfg["transliterate_languages"]) == 11 and "ur-IN" not in cfg["transliterate_languages"]
    assert len(cfg["tts_languages"]) == 11
    assert len(cfg["stt_languages"]["saarika:v2.5"]) == 11
    assert len(cfg["stt_languages"]["saaras:v3"]) == 23

    r = await _call(app, "POST", "/v1/studio/transliterate", json={
        "input": "namaste", "source_language_code": "en-IN", "target_language_code": "ur-IN"})
    assert r.status_code == 422 and "Telugu" in r.text
    clip = base64.b64encode(_wav(1.0)).decode()
    r = await _call(app, "POST", "/v1/studio/transcribe", json={
        "clips_b64": [clip], "model": "saarika:v2.5", "language_code": "ur-IN"})
    assert r.status_code == 422 and "saaras:v3" in r.text
    assert not sarvam.sent   # refused here, before anything was sent to Sarvam
    ok = await _call(app, "POST", "/v1/studio/transcribe", json={
        "clips_b64": [clip], "model": "saaras:v3", "language_code": "ur-IN"})
    assert ok.status_code == 200, ok.text


async def test_an_empty_upload_is_named_not_called_invalid(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    r = await _call(app, "POST", "/v1/studio/files", json={"name": "blank.txt", "data_b64": ""})
    assert r.status_code == 422 and "blank.txt is empty" in r.text


async def test_a_master_prompt_with_too_few_headings_is_told_what_the_pipeline_needs(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    two = "SECTION 1: SUMMARY\nSum up.\n\nANNEXURE A: RATIOS\nTabulate."
    r = await _call(app, "POST", "/v1/studio/prompts/master", json={"text": two})
    assert r.status_code == 422
    assert "three or more" in r.text and "Roman" in r.text


async def test_only_efforts_that_change_the_answer_are_offered(monkeypatch):
    # Measured live (23 Nov 2026): Sarvam 105B takes any effort word and low / medium /
    # high reasoned the same; only "none" changes it. GLM's three each reason more.
    assert MODELS["sarvam-105b"]["efforts"] == ["none"]
    assert MODELS["glm5.3"]["efforts"] == ["low", "high", "max"]
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    r = await _call(app, "POST", "/v1/studio/chat", json={
        "model": "sarvam-105b", "reasoning_effort": "high",
        "messages": [{"role": "user", "content": "x"}]})
    assert r.status_code == 422 and "takes none" in r.text


async def test_the_picture_hint_names_only_models_this_key_can_call(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()   # Kimi K3 is a beta the key cannot use
    r = await _call(app, "POST", "/v1/studio/chat", json={"model": "glm5.3", "messages": [
        {"role": "user", "content": "?", "images": ["data:image/png;base64,AA=="]}]})
    assert r.status_code == 422 and "GLM 5.3 Flash" in r.text and "Kimi" not in r.text
