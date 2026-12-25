"""
core.server — the VOX web panel backend (step 5).

Read endpoints over the register plus the panel page. The routing core
(`VoxApp.handle`) is framework-agnostic — (method, path, query, body) -> (status,
content_type, bytes) — so it drops into the existing atlas_serve.py, and a stdlib
http.server adapter is included for standalone dev use. Logging reuses the
service JSON-stdout logging configuration (no file handlers in containers),
per the "reuse, don't rebuild" note.

Endpoints:
  GET  /                         -> the panel (vox_panel.html)
  GET  /health                   -> {ok:true}
  GET  /v1/interactions     -> search (company,user,from,to,type,ref_type,q,limit,offset,sort)
  GET  /v1/facets           -> facet counts under the same filters
  GET  /v1/entity?code=CODE -> one entity + its interactions
  GET  /v1/interaction_types-> enum for the panel dropdown
  POST /v1/capture          -> run process_capture on {transcript, rm, capture_ts?}
                                    (plan-only preview; never auto-writes here)
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.vocx.core import gate as vocx_gate
from app.vocx.core.atlas import AtlasStore
from app.vocx.core.resolve import load_config
from app.vocx.core.search import InteractionSearch

HERE = os.path.dirname(os.path.abspath(__file__))


def _dual_engines() -> bool:
    """Both structuring engines read every take when the box can serve both.
    VOCX_DUAL_ENGINES=0 switches back to one engine per take (the recorder's
    picker returns) without a rebuild."""
    if not (os.environ.get("SARVAM_API_KEY") or "").strip():
        return False
    return (os.environ.get("VOCX_DUAL_ENGINES") or "1").strip().lower() not in ("0", "false", "no", "off")

# Input bounds: a 30-minute meeting is ~4-6k words; these caps are generous while keeping
# a malformed client (or an attack) from parking megabytes in the extraction path.
MAX_TRANSCRIPT_CHARS = 40_000
MAX_AUDIO_BYTES = 25 * 1024 * 1024
# The VOX door's own bound: a 90-minute live take at the recorder's 32 kbps
# opus is ~22 MB, so 64 MB is generous headroom while still refusing a runaway
# or malicious upload. (Mind the front proxy: nginx client_max_body_size must
# be >= this or the edge rejects the take before this code ever sees it.)
MAX_VOX_AUDIO_BYTES = 64 * 1024 * 1024


def _gps_meta(get) -> dict:
    """Capture-side facts (GPS fix, spoken-language hint) → _meta → the interaction's
    structured columns. `get` maps a key to a raw string/None; bad numbers are dropped
    (a capture must never fail because the phone sent a junk coordinate)."""
    out: dict = {}
    for key in ("gps_lat", "gps_lng"):
        raw = get(key)
        if raw not in (None, ""):
            try:
                v = float(raw)
                if abs(v) <= (90 if key == "gps_lat" else 180):
                    out[key] = v
            except (TypeError, ValueError):
                pass
    loc = get("location")
    if loc:
        out["location"] = str(loc)[:200]
    lang = get("language")
    if lang:
        out["language"] = str(lang)[:20]
    return out


def _stamp_capture_id(extraction, supplied) -> None:
    if not isinstance(extraction, dict):
        return
    import uuid as _uuid
    meta = extraction.setdefault("_meta", {})
    meta["capture_id"] = str(supplied or meta.get("capture_id") or _uuid.uuid4())


def _logger(config: dict[str, Any]) -> logging.Logger:
    # Twelve-factor: the service configures JSON logging to stdout at startup and this
    # logger inherits it. The PoC's rotating vox.log file is gone — containers must not
    # log to local files (it also leaked a stray vox.log into the working directory).
    return logging.getLogger("vocx")



def _sarvam_answer_text(message: dict) -> str:
    """The answer sarvam actually produced. content first; when the model left
    it inside reasoning_content instead, salvage it — but only a VALID JSON
    object counts. The naive first-to-last-brace lift once grabbed a schema
    snippet the model was quoting in its thinking ({"value": ..., literally})
    and fed garbage to the validator; candidates are now parsed, and the one
    that looks like the report (detected_use_cases) wins, else the largest."""
    import json as _json
    import re

    def _candidates(text: str) -> list[str]:
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
        dec = _json.JSONDecoder()
        out: list[str] = []
        i = tries = 0
        while tries < 40:
            j = text.find("{", i)
            if j < 0:
                break
            tries += 1
            try:
                obj, end = dec.raw_decode(text[j:])
            except ValueError:
                i = j + 1
                continue
            if isinstance(obj, dict):
                out.append(text[j:j + end])
                i = j + end
            else:
                i = j + 1
        return out

    def _best(cands: list[str], fallback: str = "") -> str:
        if not cands:
            return fallback
        for c in cands:
            if '"detected_use_cases"' in c:
                return c
        return max(cands, key=len)

    content = str(message.get("content") or "")
    if content.strip():
        stripped = re.sub(r"<think>.*?</think>", "", content,
                          flags=re.DOTALL).strip()
        # content IS the answer; a parseable object inside it beats the prose
        # around it, but unparseable content still goes to the repair round.
        return _best(_candidates(content), stripped)
    return _best(_candidates(str(message.get("reasoning_content") or "")))


def ask_sarvam(model: str, system: str, user: str) -> str:
    """Sarvam through the OpenAI-compatible chat API — the EXCLUSIVE
    alternative to Claude when VOCX_STRUCTURE_PROVIDER=sarvam. Text-only (no
    forced tool call), so the contract validator + repair round downstream are
    the wall, exactly as the text fallback always was.

    Production posture, each point paid for in the field:
    * transient failures (network, 429, 5xx) retry twice with backoff before
      failing into the pipeline's own retry path — a blip never kills a take;
    * every refusal carries Sarvam's response BODY, never a bare status;
    * the two auth header styles are tried one at a time (both at once may
      itself 400);
    * the PRESENCE of reasoning_effort is what switches sarvam-105b into
      thinking mode ('low' still reasoned past an 8192 budget; the desk's
      prototype, sending no field, answered directly) — the default request
      OMITS it, and SARVAM_REASONING_EFFORT=low/medium/high opts thinking
      back in deliberately; max_tokens defaults to 8192 (SARVAM_MAX_TOKENS
      tunes);
    * per-call token usage is logged, so the desk can reconcile the Sarvam
      dashboard spend against conversations."""
    import logging
    import time

    import httpx
    _slog = logging.getLogger("vox.pipeline")
    key = (os.environ.get("SARVAM_API_KEY") or "").strip()
    if not key:
        raise RuntimeError(
            "VOCX_STRUCTURE_PROVIDER=sarvam but SARVAM_API_KEY is empty — set it in "
            "deploy/compose/.env, or set the provider back to anthropic")
    base = ((os.environ.get("SARVAM_BASE_URL") or "").strip()
            or "https://api.sarvam.ai/v1").rstrip("/")
    try:
        max_tokens = int(os.environ.get("SARVAM_MAX_TOKENS") or 8192)
    except ValueError:
        max_tokens = 8192
    try:
        ceiling = int(os.environ.get("SARVAM_MAX_TOKENS_CEILING") or 24576)
    except ValueError:
        ceiling = 24576
    body = {"model": model, "temperature": 0.0, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}]}
    effort = (os.environ.get("SARVAM_REASONING_EFFORT") or "").strip().lower()
    if effort in ("low", "medium", "high"):
        body["reasoning_effort"] = effort

    auth_styles = ({"Authorization": f"Bearer {key}"}, {"api-subscription-key": key})
    style = 0
    transient_left = 2
    failures: list[str] = []
    t0 = time.monotonic()
    while True:
        try:
            r = httpx.post(f"{base}/chat/completions", headers=auth_styles[style],
                           json=body, timeout=180.0)
        except httpx.HTTPError as exc:
            if transient_left:
                transient_left -= 1
                time.sleep(3)
                continue
            raise RuntimeError(f"Sarvam unreachable after retries: {exc}") from exc
        if r.status_code < 300:
            payload = r.json()
            choice = (payload.get("choices") or [{}])[0]
            content = _sarvam_answer_text(choice.get("message") or {})
            if not content:
                if choice.get("finish_reason") == "length":
                    # The model reasoned past the whole budget (seen twice live,
                    # even at effort=low with 8192): SELF-HEAL by doubling the
                    # budget and retrying, up to the ceiling — only then fail,
                    # naming the remedy.
                    if body["max_tokens"] < ceiling:
                        body["max_tokens"] = min(body["max_tokens"] * 2, ceiling)
                        _slog.warning("sarvam reasoned past the budget; retrying "
                                      "with max_tokens=%s", body["max_tokens"])
                        continue
                    raise RuntimeError(
                        "Sarvam spent the whole token budget reasoning and never "
                        f"produced the answer, even at max_tokens={body['max_tokens']} "
                        "(finish_reason=length, content null) — raise "
                        "SARVAM_MAX_TOKENS_CEILING, or try SARVAM_REASONING_EFFORT="
                        f"off / another SARVAM_MODEL. Response head: {r.text[:200]}")
                raise RuntimeError(
                    f"Sarvam answered without content: {r.text[:300]}")
            if choice.get("finish_reason") == "length":
                # The answer arrived but generation was cut at the budget — the
                # salvage layer found a complete JSON object inside. Worth a
                # warning: a call that pins the cap every run is burning
                # tokens on trailing output nobody reads.
                _slog.warning("sarvam answer hit max_tokens=%s; a complete "
                              "JSON object was still salvaged", body["max_tokens"])
            usage = payload.get("usage") or {}
            _slog.info("sarvam call: model=%s prompt_tokens=%s completion_tokens=%s "
                       "total_tokens=%s in %.1fs", model, usage.get("prompt_tokens"),
                       usage.get("completion_tokens"), usage.get("total_tokens"),
                       time.monotonic() - t0)
            return str(content)
        if r.status_code == 429 or r.status_code >= 500:
            if transient_left:
                transient_left -= 1
                time.sleep(5 if r.status_code == 429 else 3)
                continue
            raise RuntimeError(
                f"Sarvam kept failing: HTTP {r.status_code} {r.text[:300]}")
        failures.append(f"[{'/'.join(auth_styles[style])} -> HTTP {r.status_code}] "
                        f"{r.text[:300]}")
        if r.status_code in (400, 401, 403) and style == 0:
            style = 1
            continue
        break
    raise RuntimeError("Sarvam refused the request — " + " | ".join(failures))


class VocxApp:
    def __init__(self, store: AtlasStore | None = None, config: dict[str, Any] | None = None,
                 transcriber: Any = None, writer_factory: Any = None):
        self.config = config or load_config()
        self.store = store or self._load_store()
        self.search = InteractionSearch(self.store, self.config)
        self.log = _logger(self.config)
        self._transcriber = transcriber          # injected in tests; else built lazily
        self.writer_factory = writer_factory      # (rm, store, config) -> writer; None -> MockWriter
        # The VOX pipeline (spec build): a runner per process, in-flight ids tracked so a
        # double-tap spawns one worker, not two. Built lazily; injectable for tests.
        self._vox_runner = None
        self._vox_inflight: set[str] = set()
        self._vox_lock = __import__("threading").Lock()
        # Concurrency ceiling for pipeline WORK (transcription + structuring are
        # CPU/API-heavy). Take 151 spawns 151 threads either way — cheap, blocked —
        # but only this many run at once; the rest hold in `queued`/`processing`,
        # which the status machine, Queue screen and resume logic already treat as
        # normal life. Size to the box: ~half the cores when STT runs in-process
        # (default 3 suits an 8-vCPU host sharing the whole stack), more when STT
        # is a remote service.
        workers = int(os.environ.get("VOCX_PIPELINE_WORKERS", "3") or 3)
        self._vox_workers = __import__("threading").BoundedSemaphore(max(1, workers))
        # THE PRIORITY LANE. A 90-minute live take occupies a worker for the
        # better part of an hour; two at once must never starve the five-minute
        # post-meeting notes that are the desk's daily bread. Long takes pass
        # through this second, smaller gate first — at most workers-1 of them
        # run concurrently, so one worker slot is always reachable only by the
        # fast lane. Invisible to users: nothing is deferred, long takes start
        # immediately when capacity is free.
        self._vox_slow_workers = __import__("threading").BoundedSemaphore(max(1, workers - 1))
        self._vox_long_take_s = int(os.environ.get("VOCX_LONG_TAKE_SECONDS", "1500") or 1500)
        self._segments = None  # lazy SegmentStore (streamed in-progress takes)

    def _quick_path(self, ref: str) -> str:
        import hashlib
        base = os.path.join(self.config.get("google", {}).get(
            "tokens_dir", "vocx_tokens"), "vox_quick")
        os.makedirs(base, exist_ok=True)
        return os.path.join(base, hashlib.sha1(ref.encode(), usedforsecurity=False).hexdigest())

    def _mark_quick(self, ref: str) -> None:
        """Remember the recorder chose the quick-transcript lane for this audio —
        a marker file keyed by the audio ref, so a retry after a restart still
        transcribes with the model the user picked. Best-effort: losing the
        marker degrades to the accurate default, never to a failure."""
        try:
            with open(self._quick_path(ref), "w", encoding="utf-8") as fh:
                fh.write("small")
        except OSError:
            self.log.warning("quick-lane marker for %s could not be written", ref)

    def _quick_model(self, ref: str) -> str | None:
        try:
            with open(self._quick_path(ref), encoding="utf-8") as fh:
                return fh.read().strip() or "small"
        except OSError:
            return None

    def segment_store(self):
        """Where in-flight recordings stream to, chunk batches at a time — the
        durable cross-device copy of a take that is still being made."""
        if self._segments is None:
            from ..speech.segment_store import SegmentStore
            base = (os.environ.get("VOCX_SEGMENTS_DIR")
                    or os.path.join(self.config.get("google", {}).get(
                        "tokens_dir", "vocx_tokens"), "vox_segments"))
            os.makedirs(base, exist_ok=True)
            self._segments = SegmentStore(base)
        return self._segments

    def transcriber(self):
        if self._transcriber is None:
            from app.vocx.speech import stt as vocx_stt
            self._transcriber = vocx_stt.build_transcriber(self.config)
        return self._transcriber

    def stt_prompt(self) -> str | None:
        """Prime Whisper with OUR vocabulary: finance/climate terms from config plus the
        live client & lead names from the Register corpus. Whisper reads only the LAST
        ~224 tokens of the prompt, so the names — the highest-value words — go last."""
        if not (self.config.get("intelligence", {}) or {}).get("stt_priming", True):
            return None
        stt_cfg = self.config.get("stt", {}) or {}
        terms = [t for t in (stt_cfg.get("vocabulary") or []) if t]
        names: list[str] = []
        try:
            for c in (getattr(self.store, "clients", {}) or {}).values():
                n = (c.get("name") or c.get("display_name") or c.get("legal_name") or "").strip()
                if n:
                    names.append(n)
            for ld in (getattr(self.store, "leads", []) or []):
                n = (ld.get("company") or "").strip()
                if n:
                    names.append(n)
        except Exception:  # noqa: BLE001 — priming is best-effort, never fatal
            pass
        # The two-test diagnostic's worst corruptions were LENDER names (ICAC,
        # Access Bank, Ajit Berla) and the house's own (AVM Finance) — none of
        # which this priming carried: it knew clients and leads only. The desk's
        # lender roster and Evam itself now ride ahead of the client names.
        import re as _re

        from app.vocx.pipeline.glossary import LENDER_GLOSSARY
        lenders: list[str] = []
        for entry in LENDER_GLOSSARY:
            m = _re.match(r"^(.*?)\s*\(", entry)
            lenders.append((m.group(1) if m else entry).strip())
        seen: set[str] = set()
        uniq = [n for n in ["Evam Finance", *lenders, *names]
                if not (n.lower() in seen or seen.add(n.lower()))]
        parts = terms + uniq[:90]
        return (", ".join(parts))[:1500] or None

    # ---- recorded-audio playback -------------------------------------------
    def _audio(self, query):
        """Playback for an archived recording: {"url": presigned} for MinIO refs, raw
        audio bytes for volume refs. Refs outside our bucket/archive are refused."""
        ref = _one(query, "ref")
        if not ref:
            return 400, "application/json", _j({"ok": False, "error": "ref required"})
        store = self.audio_store()
        if store is None:
            return 404, "application/json", _j({"ok": False, "error": "audio_store_off"})
        got = store.playback(ref)
        if got is None:
            return 404, "application/json", _j({"ok": False, "error": "not found"})
        kind, payload = got
        if kind == "url":
            return 200, "application/json", _j({"ok": True, "url": payload})
        # The clip's own magic bytes name the type. It was hardcoded "audio/wav" while
        # the browser records webm/opus — Chromium sniffed past the lie, Edge trusted it
        # and played silence. Sniffing (not the stored extension) also heals every clip
        # archived under the old `.wav` name.
        from app.vocx.speech.audio_store import sniff_audio_type
        return 200, sniff_audio_type(payload), payload

    # ---- server-side report list (drafts → ready → committed) ---------------
    def _reports_list(self, query):
        rm = _one(query, "rm")
        store = self.report_store()
        if not rm:
            return 400, "application/json", _j({"ok": False, "error": "rm required"})
        if store is None:
            return 404, "application/json", _j({"ok": False, "error": "report_store_off"})
        return 200, "application/json", _j({"ok": True, "reports": store.list(rm)})

    def _reports_get(self, query):
        from app.vocx import reports as reports_mod
        rm, cid = _one(query, "rm"), _one(query, "id")
        store = self.report_store()
        if not rm or not reports_mod.valid_id(cid or ""):
            return 400, "application/json", _j({"ok": False, "error": "rm and valid id required"})
        if store is None:
            return 404, "application/json", _j({"ok": False, "error": "report_store_off"})
        doc = store.get(rm, cid)
        if doc is None:
            return 404, "application/json", _j({"ok": False, "error": "not found"})
        return 200, "application/json", _j({"ok": True, "report": doc})

    def _reports_print(self, query):
        """The report as print-ready HTML — open in a browser tab, Ctrl+P → PDF.
        Same lookup rules as /v1/reports/get; renders whatever status the doc is in."""
        from app.vocx import reports as reports_mod
        rm, cid = _one(query, "rm"), _one(query, "id")
        store = self.report_store()
        if not rm or not reports_mod.valid_id(cid or ""):
            return 400, "application/json", _j({"ok": False, "error": "rm and valid id required"})
        if store is None:
            return 404, "application/json", _j({"ok": False, "error": "report_store_off"})
        doc = store.get(rm, cid)
        if doc is None:
            return 404, "application/json", _j({"ok": False, "error": "not found"})
        html = reports_mod.render_print_html(doc, self.config)
        return 200, "text/html; charset=utf-8", html.encode("utf-8")

    def _reports_pdf(self, query):
        """The report as an actual PDF file — the Download button saves this straight
        to the device. Same lookup rules as /v1/reports/print."""
        from app.vocx import reports as reports_mod
        rm, cid = _one(query, "rm"), _one(query, "id")
        store = self.report_store()
        if not rm or not reports_mod.valid_id(cid or ""):
            return 400, "application/json", _j({"ok": False, "error": "rm and valid id required"})
        if store is None:
            return 404, "application/json", _j({"ok": False, "error": "report_store_off"})
        doc = store.get(rm, cid)
        if doc is None:
            return 404, "application/json", _j({"ok": False, "error": "not found"})
        return 200, "application/pdf", reports_mod.render_pdf(doc, self.config)

    def _reports_save(self, body):
        from app.vocx import reports as reports_mod
        if len(body) > reports_mod.MAX_REPORT_BYTES:
            return 413, "application/json", _j({"ok": False, "error": "report too large"})
        try:
            data = json.loads(body or b"{}")
        except json.JSONDecodeError:
            return 400, "application/json", _j({"ok": False, "error": "invalid JSON body"})
        rm, cid = data.get("rm"), data.get("capture_id")
        if not rm or not reports_mod.valid_id(cid or ""):
            return 400, "application/json", _j({"ok": False, "error": "rm and valid capture_id required"})
        store = self.report_store()
        if store is None:
            return 404, "application/json", _j({"ok": False, "error": "report_store_off"})
        existing = store.get(rm, cid) or {}
        if existing.get("status") == "committed":
            return 409, "application/json", _j({"ok": False, "error": "already committed"})
        doc = reports_mod.make_doc(rm, cid, data.get("status") or "ready",
                                   data.get("report") or existing.get("report") or {})
        ok = store.save(rm, cid, doc)
        return ((200, "application/json", _j({"ok": True, "report": reports_mod._summary_of(doc)}))
                if ok else
                (502, "application/json", _j({"ok": False, "error": "save failed — retry"})))

    def _reports_delete(self, body):
        from app.vocx import reports as reports_mod
        try:
            data = json.loads(body or b"{}")
        except json.JSONDecodeError:
            return 400, "application/json", _j({"ok": False, "error": "invalid JSON body"})
        rm, cid = data.get("rm"), data.get("capture_id")
        if not rm or not reports_mod.valid_id(cid or ""):
            return 400, "application/json", _j({"ok": False, "error": "rm and valid capture_id required"})
        store = self.report_store()
        if store is None:
            return 404, "application/json", _j({"ok": False, "error": "report_store_off"})
        ok = store.delete(rm, cid)
        return ((200, "application/json", _j({"ok": True}))
                if ok else (502, "application/json", _j({"ok": False, "error": "delete failed"})))

    def _autosave_draft(self, result: dict[str, Any], rm: str) -> None:
        """Every preview persists as a DRAFT — a dead phone loses nothing. Best-effort:
        a store hiccup must not fail the capture (the preview still returns)."""
        store = self.report_store()
        if store is None:
            return
        from app.vocx import reports as reports_mod
        ext = result.get("extraction") or {}
        cid = (ext.get("_meta") or {}).get("capture_id")
        if not reports_mod.valid_id(cid or ""):
            return
        existing = store.get(rm, cid) or {}
        if existing.get("status") in ("ready", "committed"):
            return                               # never downgrade an edited/committed report
        report = {"extraction": ext, "decision": result.get("decision"),
                  "approval_card": result.get("approval_card"),
                  "write_plan": result.get("write_plan"),
                  "summary": (result.get("extraction") or {}).get("report", {}).get("summary") or ""}
        store.save(rm, cid, reports_mod.make_doc(rm, cid, "draft", report))

    def _log_preview(self, result: dict[str, Any], rm: str) -> None:
        """One structured line per preview: everything needed to see WHY a capture
        resolved (or didn't) without replaying it. DEBUG adds the resolver's scoring."""
        ext = result.get("extraction") or {}
        em = ext.get("entity_match") or {}
        dec = result.get("decision") or {}
        self.log.info(
            "vocx capture=%s rm=%s company=%r -> entity=%s score=%s new_lead=%s "
            "needs_approval=%s ref=%s",
            (ext.get("_meta") or {}).get("capture_id"), rm, ext.get("company_mentioned"),
            em.get("code"), em.get("match_score"), em.get("is_new_lead"),
            dec.get("needs_approval"), (ext.get("_meta") or {}).get("transcript_ref"))
        if self.log.isEnabledFor(logging.DEBUG):
            self.log.debug("vocx capture=%s alternatives=%s gate=%s",
                           (ext.get("_meta") or {}).get("capture_id"),
                           em.get("alternatives"), dec.get("fields"))

    def audio_store(self):
        """Where recorded captures are archived (None = no archiving). PRISM overrides
        this with the MinIO/S3-backed store; the reference it returns becomes the
        capture's transcript_ref and rides into the committed interaction."""
        return None

    def report_store(self):
        """Server-side persistence for pending captures (None = stateless previews).
        PRISM overrides this with the MinIO/S3-backed store, making the RM's report
        list a backend fact instead of browser localStorage."""
        return None

    def _load_store(self) -> AtlasStore:
        path = self.config.get("register_store")
        if path and not os.path.isabs(path):
            path = os.path.join(HERE, path)
        return AtlasStore.from_file(path) if path and os.path.exists(path) else AtlasStore.default()

    def refresh(self) -> None:
        """Reload the register (call after external writes)."""
        self.store = self._load_store()
        self.search = InteractionSearch(self.store, self.config)

    # ---- routing core (framework-agnostic) ---------------------------------
    def handle(self, method: str, path: str, query: dict[str, Any],
               body: bytes = b"") -> tuple[int, str, bytes]:
        try:
            status, ctype, payload = self._route(method, path, query, body)
        except Exception as e:  # noqa: BLE001
            self.log.exception("VOX %s %s failed", method, path)
            return 500, "application/json", _j({"ok": False, "error": str(e)})
        self.log.info("VOX %s %s -> %s", method, path, status)
        return status, ctype, payload

    def _route(self, method, path, query, body):
        if method == "GET" and path in ("/", "/vox", "/index.html"):
            return 200, "text/html; charset=utf-8", _panel_html()
        if method == "GET" and path == "/health":
            return 200, "application/json", _j({"ok": True, "interactions": len(self.store.interactions)})
        if method == "GET" and path == "/v1/interaction_types":
            return 200, "application/json", _j({"types": self.store.interaction_types})
        if method == "GET" and path == "/v1/capabilities":
            return 200, "application/json", _j(self._capabilities())
        if method == "POST" and path == "/v1/vox/process":
            return self._vox_process(body)
        if method == "POST" and path == "/v1/vox/follow_up":
            return self._vox_follow_up(body)
        if method == "POST" and path == "/v1/vox/stream":
            return self._vox_stream_append(query, body)
        if method == "GET" and path == "/v1/vox/stream/unfinished":
            return self._vox_stream_unfinished(query)
        if method == "GET" and path == "/v1/vox/stream/audio":
            return self._vox_stream_audio(query)
        if method == "GET" and path == "/v1/vox/audio/meta":
            return self._vox_review_audio(query, meta_only=True)
        if method == "GET" and path == "/v1/vox/audio":
            return self._vox_review_audio(query)
        if method == "POST" and path == "/v1/vox/stream/finish":
            return self._vox_stream_finish(query)
        if method == "POST" and path == "/v1/vox/stream/discard":
            return self._vox_stream_discard(query)
        if method == "POST" and path == "/v1/vox/capture":
            return self._vox_capture(query, body)
        if method == "GET" and path == "/v1/spec":
            # The registry-driven contract (Phase 0): the review renderer draws its
            # blocks from THIS, so adding a field needs zero renderer changes.
            from ..spec import RegistryError, latest_prompt_version, load_registry
            v = _one(query, "version") or None
            try:
                reg = load_registry(v)
            except RegistryError as exc:
                return 404, "application/json", _j({"ok": False, "error": str(exc)})
            return 200, "application/json", _j({
                "registry": reg,
                "registry_version": reg["registry_version"],
                "prompt_version": latest_prompt_version(),
            })
        if method == "GET" and path == "/v1/interactions":
            return 200, "application/json", _j(self.search.search(**_search_args(query)))
        if method == "GET" and path == "/v1/facets":
            args = _search_args(query)
            args.pop("limit", None); args.pop("offset", None); args.pop("sort", None)
            return 200, "application/json", _j(self.search.facets(**args))
        if method == "GET" and path == "/v1/suggest":
            return self._suggest(query)
        if method == "GET" and path == "/v1/entity":
            code = _one(query, "code")
            if not code:
                return 400, "application/json", _j({"ok": False, "error": "code required"})
            return 200, "application/json", _j(self.search.entity(code))
        if method == "POST" and path == "/v1/capture":
            return self._capture(body)
        # --- mobile (step 6) ---
        if method == "GET" and path in ("/app", "/app/"):
            return 200, "text/html; charset=utf-8", _asset("index.html", b"<h1>VOX app missing</h1>")
        if method == "GET" and path == "/manifest.webmanifest":
            return 200, "application/manifest+json", _asset("manifest.webmanifest")
        if method == "GET" and path == "/sw.js":
            return 200, "text/javascript", _asset("sw.js")
        if method == "GET" and path == "/app/icon.svg":
            return 200, "image/svg+xml", _asset("icon.svg")
        if method == "GET" and path == "/v1/auth/status":
            return self._auth_status(query)
        if method == "GET" and path == "/v1/auth/start":
            return self._auth_start(query)
        if method == "GET" and path == "/v1/auth/callback":
            return self._auth_callback(query)
        if method == "POST" and path == "/v1/capture_audio":
            return self._capture_audio(query, body)
        if method == "GET" and path == "/v1/capture_status":
            return self._capture_status(query)
        if method == "POST" and path == "/v1/commit":
            return self._commit(body)
        if method == "GET" and path == "/v1/calendar/test":
            return self._calendar_test(query)
        if method == "GET" and path == "/v1/audio":
            return self._audio(query)
        if method == "GET" and path == "/v1/reports":
            return self._reports_list(query)
        if method == "GET" and path == "/v1/reports/get":
            return self._reports_get(query)
        if method == "GET" and path == "/v1/reports/print":
            return self._reports_print(query)
        if method == "GET" and path == "/v1/reports/pdf":
            return self._reports_pdf(query)
        if method == "POST" and path == "/v1/reports/save":
            return self._reports_save(body)
        if method == "POST" and path == "/v1/reports/delete":
            return self._reports_delete(body)
        if method == "POST" and path == "/v1/template_fill":
            return self._template_fill(body)
        return 404, "application/json", _j({"ok": False, "error": "not found", "path": path})

    def _suggest(self, query):
        """Company typeahead for the capture UI: rank the live corpus (entities + open
        leads) against what the user has typed so far. `new_company` says the best hit
        is not even a weak match — the UI offers "create <q> as a new company" instead
        of a wrong link. Same scorer as capture-time resolution, so what the typeahead
        suggests is exactly what a commit would resolve to."""
        from app.vocx.core.resolve import EntityResolver
        q = (_one(query, "q") or "").strip()
        if len(q) < 2:
            return 400, "application/json", _j({"ok": False, "error": "q (min 2 chars) required"})
        try:
            limit = max(1, min(int(_one(query, "limit") or 8), 20))
        except ValueError:
            limit = 8
        rm = (_one(query, "rm") or "").strip()
        resolver = EntityResolver(self.store, self.config)
        scored = []
        for cand in resolver._cands:                     # noqa: SLF001 — same-package core
            got = resolver._score_one([q], cand)         # noqa: SLF001
            if got["base"] <= 0.0:
                continue
            score = got["base"]
            if rm and cand.rm and cand.rm.strip().lower() == rm.lower():
                score = min(1.0, score + resolver.boost)
            scored.append({"code": cand.ref_id, "name": cand.name, "kind": cand.kind,
                           "ref_type": cand.ref_type, "rm": cand.rm,
                           # enough context to pick the right line without opening it:
                           # sector/lens for companies, temperature for leads
                           "sector": cand.sector or "",
                           "lens": cand.lens or "",
                           "temperature": (cand.raw or {}).get("temp") or "",
                           # A company can carry several same-named leads; the
                           # number, status and next action are what tell them
                           # apart in the picker — without these, two "Greenpill"
                           # leads render as identical rows and the reviewer can
                           # only guess.
                           "lead_no": (cand.raw or {}).get("lead_no") or "",
                           "status": (cand.raw or {}).get("status") or "",
                           "next_action": (cand.raw or {}).get("next") or "",
                           "next_date": (cand.raw or {}).get("nextDate") or "",
                           "score": round(score, 4), "match_type": got["how"]})
        scored.sort(key=lambda x: x["score"], reverse=True)
        matches = scored[:limit]
        new_company = not matches or matches[0]["score"] < resolver.match_min
        return 200, "application/json", _j({
            "ok": True, "q": q, "matches": matches, "new_company": new_company})

    # --------------------------------------------------------- the VOX pipeline

    def vox_runner(self):
        """The spec-build pipeline runner, wired to the real register, the local
        transcriber and Anthropic — built once, injectable for tests via
        ``self._vox_runner``."""
        if self._vox_runner is None:
            import os

            from ..pipeline import PipelineRunner
            from ..pipeline.register_client import RegisterClient

            register = RegisterClient(
                base_url=os.environ.get("VOCX_REGISTER_BASE_URL", "http://register:8000"),
                api_key=os.environ.get("VOCX_REGISTER_API_KEY", "dev-local-key"),
                tenant=os.environ.get("VOCX_REGISTER_TENANT", "EVAM"),
            )

            def transcribe(audio_ref: str) -> dict:
                # A STREAMED take ("vox-seg:{capture_id}") transcribes segment by
                # segment, in order, transcripts merged — cross-session segments
                # are separate streams and are never byte-concatenated.
                quick_model = self._quick_model(audio_ref)
                if audio_ref.startswith("vox-seg:"):
                    from ..speech.segment_store import transcribe_segments
                    paths = self.segment_store().segment_paths(audio_ref[len("vox-seg:"):])
                    if not paths:
                        raise RuntimeError(f"streamed take {audio_ref!r} holds no audio")
                    return transcribe_segments(paths, self.transcriber(),
                                               prompt=self.stt_prompt(),
                                               model=quick_model)
                # A local-archive ref IS a file path — hand it over as one (so test
                # fixtures' .txt sidecars work too). Anything else (S3 keys) goes
                # through the store's playback, which yields ("bytes"|"url", data).
                if os.path.isfile(audio_ref):
                    audio: Any = audio_ref
                else:
                    store = self.audio_store()
                    playback = store.playback(audio_ref) if store else None
                    if playback is None:
                        raise RuntimeError(f"audio {audio_ref!r} is not in the store")
                    audio = playback[1] if isinstance(playback, tuple) else playback
                stt_kw: dict = {"prompt": self.stt_prompt()}
                if quick_model:
                    stt_kw["model"] = quick_model
                result = self.transcriber().transcribe(audio, **stt_kw)
                if isinstance(result, str):
                    return {"text": result, "segments": [{"text": result}], "language": None}
                segments = result.get("segments") or [{"text": result.get("text", "")}]
                return {"text": result.get("text", ""), "segments": segments,
                        "language": result.get("language")}

            def ask_model(model: str, system: str, user: str, schema: dict | None = None) -> str:
                # Eval/dev fixture: a canned contract object instead of a live model.
                # Set ONLY in test harnesses — never in a deployed environment.
                stub = os.environ.get("VOCX_MODEL_STUB_FILE")
                if stub:
                    with open(stub, encoding="utf-8") as fh:
                        return fh.read()
                # Dispatch on the MODEL NAME: _structure_model resolved the
                # take's engine choice (per-take "regional" outranks the box-wide
                # VOCX_STRUCTURE_PROVIDER default) into a concrete model, and the
                # name says which house serves it — so one box can structure one
                # take with Sarvam and the next with Claude, and the conversation
                # log records what actually ran either way.
                if model.strip().lower().startswith("sarvam"):
                    return ask_sarvam(model, system, user)
                import anthropic  # lazy: offline paths never import the SDK
                client = anthropic.Anthropic(
                    api_key=os.environ[os.environ.get("VOCX_ANTHROPIC_KEY_ENV",
                                                      "ANTHROPIC_API_KEY")])
                # Output budget. The 23 Sep staging incident: a three-lane take
                # with granular bullets grew the report JSON to the old 8000-token
                # cap; the truncated FORCED TOOL CALL degenerated into junk input
                # ({"parameter_name": ...}), the repair round truncated the same
                # way, and the take salvaged to an empty skeleton.
                try:
                    out_budget = int(os.environ.get("VOCX_ANTHROPIC_MAX_TOKENS")
                                     or 16000)
                except ValueError:
                    out_budget = 16000
                kwargs: dict = {"model": model, "max_tokens": out_budget, "system": system,
                                  "messages": [{"role": "user", "content": user}]}

                def _create(**extra):
                    try:
                        # deterministic extraction: temperature 0 removes sampling
                        # drift; an SDK line without the keyword still works
                        return client.messages.create(temperature=0.0, **kwargs, **extra)
                    except TypeError:
                        return client.messages.create(**kwargs, **extra)
                    except anthropic.BadRequestError as e:
                        # Claude 5 family models reject the keyword API-side
                        # ("`temperature` is deprecated for this model") — the
                        # determinism nicety must never fail the take.
                        if "temperature" in str(e).lower():
                            return client.messages.create(**kwargs, **extra)
                        raise

                if schema is not None:
                    # The outer wall (same pattern as the legacy extraction path):
                    # a FORCED tool call — the API validates the model's answer
                    # against the contract schema before we ever see it. Any
                    # SDK/feature failure degrades to the text path below.
                    try:
                        msg = _create(
                            tools=[{"name": "file_report",
                                    "description": "File the structured conversation report.",
                                    "input_schema": schema}],
                            tool_choice={"type": "tool", "name": "file_report"})
                        if getattr(msg, "stop_reason", None) == "max_tokens":
                            self.log.warning(
                                "VOX tool call hit max_tokens=%s — output "
                                "truncated; raise VOCX_ANTHROPIC_MAX_TOKENS if "
                                "this repeats", out_budget)
                        # Accept the tool input only when it is REPORT-shaped:
                        # a truncated forced call can surface a degenerate dict
                        # (seen live: {"parameter_name": ...}) that would sail
                        # to the validator and salvage the take. Anything else
                        # falls through to the text path, which self-heals.
                        expected = set((schema.get("properties") or {}).keys())
                        for blk in msg.content:
                            if getattr(blk, "type", "") == "tool_use" and isinstance(
                                    getattr(blk, "input", None), dict):
                                if not expected or (expected & set(blk.input.keys())):
                                    return json.dumps(blk.input)
                                self.log.warning(
                                    "VOX tool call returned a degenerate input "
                                    "(keys %s) — text fallback",
                                    sorted(blk.input.keys())[:6])
                    except Exception:  # noqa: BLE001 — degrade, never fail the take here
                        self.log.warning("VOX structured tool call unavailable; text fallback")
                msg = _create()
                return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")

            def known_names() -> dict | None:
                # Lender roster + the tenant's live company names (entities and
                # open leads), so structuring can repair STT-mangled spellings.
                # The rendered block goes into the prompt; the structured lender
                # list feeds the post-extraction name resolver.
                from ..pipeline.glossary import LENDER_GLOSSARY, build_known_names_block
                names = [c.name for c in self.store.candidates() if c.name]
                fi = list(getattr(self.store, "fi_names", None) or [])
                return {"block": build_known_names_block(names, fi or None),
                        "lenders": list(dict.fromkeys([*fi, *LENDER_GLOSSARY]))}

            self._vox_runner = PipelineRunner(register, transcribe, ask_model,
                                              alert=lambda m: self.log.error("ADMIN ALERT: %s", m),
                                              known_names=known_names,
                                              dual_engines=_dual_engines())
        return self._vox_runner

    def _vox_follow_up(self, body: bytes):
        """The Approved screen's "Add to Calendar": create the detected follow-up
        on the recorder's CONNECTED Google Calendar with the promised 1-day-before
        reminder. No token yet is a state, not an error — the response carries the
        per-RM auth path and the panel falls back to the .ics download."""
        from urllib.parse import quote
        try:
            data = json.loads(body or b"{}")
        except Exception:  # noqa: BLE001
            return 400, "application/json", _j({"ok": False, "error": "invalid JSON"})
        rm = (data.get("rm") or "").strip() or "RM"
        title = (data.get("title") or "Follow-up").strip()[:200]
        date = (data.get("date") or "").strip()
        if not date:
            return 400, "application/json", _j({"ok": False, "error": "date required"})
        def needs_auth():
            t = self._ticket_mint(rm)
            return {"ok": False, "needs_auth": True,
                    "auth_url": f"/v1/auth/start?ticket={quote(t)}&go=1"}
        if not self.writer_factory:
            return 200, "application/json", _j({"ok": False, "google_off": True,
                "error": "Google writes are off on this server — use the .ics."})
        try:
            writer = self.writer_factory(rm, self.store, self.config)
        except Exception:  # noqa: BLE001 — no token for this RM yet
            return 200, "application/json", _j(needs_auth())
        cal = getattr(writer, "cal", None)
        if cal is None:
            return 200, "application/json", _j(needs_auth())
        try:
            r = cal.create_event(
                title, date, (data.get("time") or "").strip() or None,
                (data.get("mode") or "").strip() or None,
                (data.get("description") or "").strip(),
                reminder_minutes_before=1440)
            return 200, "application/json", _j({"ok": True, "link": r.get("link"),
                                                "meet": r.get("meet")})
        except Exception as e:  # noqa: BLE001 — API refusal is a told truth
            return 200, "application/json", _j({"ok": False, "error": str(e)[:300]})

    # ---- streamed capture: the server-side copy of a take in progress -------

    def _stream_owner_check(self, query, capture_id: str):
        """A streamed take belongs to its RECORDER. The mount binds ?rm= to the
        verified identity, so a mismatch here is someone else's capture id —
        refused, even though the ids are unguessable UUIDs (defence in depth)."""
        rm = (_one(query, "rm") or "").strip().lower()
        m = self.segment_store().manifest(capture_id) if capture_id else None
        owner = ((m or {}).get("rm") or "").strip().lower()
        if m and owner and rm and owner != rm:
            return 403, "application/json", _j({"ok": False,
                "error": "this recording belongs to another user"})
        return None

    def _vox_stream_append(self, query, body: bytes):
        """Append a chunk batch to an in-flight take. Called every few seconds
        while the mic is open — a failure here must never disturb recording, so
        every refusal is a NAMED 4xx the panel can retry or ignore."""
        from ..speech.segment_store import SegmentStoreError
        if len(body) > 4 * 1024 * 1024:
            return 413, "application/json", _j({"ok": False, "error": "batch too large"})
        denied = self._stream_owner_check(query, _one(query, "capture_id") or "")
        if denied:
            return denied
        try:
            got = self.segment_store().append(
                _one(query, "capture_id") or "",
                int(_one(query, "seg") or 0),
                bytes(body),
                rm=_one(query, "rm") or "",
                mime=_one(query, "mime") or "",
                mode=_one(query, "mode") or "",
                consent_id=_one(query, "consent_id") or "",
                elapsed=int(_one(query, "elapsed") or 0),
            )
        except SegmentStoreError as e:
            return 400, "application/json", _j({"ok": False, "error": str(e)})
        except (OSError, ValueError) as e:
            self.log.warning("segment append failed: %s", e)
            return 500, "application/json", _j({"ok": False, "error": "storage hiccup — retry"})
        return 200, "application/json", _j({"ok": True, **got})

    def _vox_stream_unfinished(self, query):
        """The caller's takes that streamed but never finished — the resume card."""
        rm = _one(query, "rm") or ""
        try:
            takes = self.segment_store().unfinished_for(rm)
        except OSError:
            takes = []
        return 200, "application/json", _j({"ok": True, "takes": takes})

    def _vox_stream_audio(self, query):
        """Playback of one stored segment, for the resume card's player."""
        from ..speech.audio_store import sniff_audio_type
        from ..speech.segment_store import SegmentStoreError
        denied = self._stream_owner_check(query, _one(query, "capture_id") or "")
        if denied:
            return denied
        try:
            paths = self.segment_store().segment_paths(_one(query, "capture_id") or "")
            idx = int(_one(query, "seg") or 0)
        except (SegmentStoreError, ValueError):
            return 400, "application/json", _j({"ok": False, "error": "bad request"})
        if not (0 <= idx < len(paths)):
            return 404, "application/json", _j({"ok": False, "error": "no such segment"})
        try:
            with open(paths[idx], "rb") as fh:
                data = fh.read()
        except OSError:
            return 404, "application/json", _j({"ok": False, "error": "segment unreadable"})
        return 200, sniff_audio_type(data), data

    def _vox_review_audio(self, query, meta_only: bool = False):
        """Playback of a CONVERSATION's recording for the review screen. Read
        rights mirror the conversation itself — every signed-in user in the
        tenant reads every conversation, so every one may listen; the recorder-
        only wall applies to takes still being made, not to filed records.
        Erased or audio-swept conversations answer 404, honestly."""
        cid = (_one(query, "conversation_id") or "").strip()
        if not cid:
            return 400, "application/json", _j({"ok": False, "error": "conversation_id required"})
        try:
            row = self.vox_runner().register.get(cid)
        except Exception:  # noqa: BLE001 — register down or unknown id
            return 404, "application/json", _j({"ok": False, "error": "conversation not found"})
        if row.get("erased_at") or row.get("audio_deleted_at"):
            return 404, "application/json", _j({"ok": False, "error": "the audio is no longer stored"})
        ref = row.get("audio_ref") or ""
        if not ref:
            return 404, "application/json", _j({"ok": False, "error": "no audio on this conversation"})
        from ..speech.audio_store import sniff_audio_type
        if ref.startswith("vox-seg:"):
            paths = self.segment_store().segment_paths(ref[len("vox-seg:"):])
            if meta_only:
                return 200, "application/json", _j({"ok": True, "segments": len(paths)})
            try:
                idx = int(_one(query, "seg") or 0)
            except ValueError:
                idx = 0
            if not (0 <= idx < len(paths)):
                return 404, "application/json", _j({"ok": False, "error": "no such segment"})
            try:
                with open(paths[idx], "rb") as fh:
                    data = fh.read()
            except OSError:
                return 404, "application/json", _j({"ok": False, "error": "segment unreadable"})
            return 200, sniff_audio_type(data), data
        if meta_only:
            return 200, "application/json", _j({"ok": True, "segments": 1})
        data = None
        if os.path.isfile(ref):
            try:
                with open(ref, "rb") as fh:
                    data = fh.read()
            except OSError:
                data = None
        if data is None:
            astore = self.audio_store() or getattr(self, "_local_audio", None)
            got = astore.playback(ref) if astore else None
            if got is None:
                return 404, "application/json", _j({"ok": False, "error": "audio not found"})
            kind, payload = got
            if kind == "url":
                return 200, "application/json", _j({"ok": True, "url": payload})
            data = payload
        return 200, sniff_audio_type(data), data

    def _vox_stream_finish(self, query):
        """Finish a STREAMED take: the audio is already here, segment by segment.
        Mark it final, register the conversation with a segment reference, and
        kick the pipeline — same tail as the one-shot capture door."""
        from ..speech.segment_store import SegmentStoreError
        cap_id = _one(query, "capture_id") or ""
        mode = _one(query, "mode") or "post_meeting"
        if mode not in ("post_meeting", "live"):
            return 400, "application/json", _j({"ok": False, "error": "mode must be post_meeting|live"})
        denied = self._stream_owner_check(query, cap_id)
        if denied:
            return denied
        try:
            self.segment_store().finalize(cap_id)
        except SegmentStoreError as e:
            return 400, "application/json", _j({"ok": False, "error": str(e)})
        rm = _one(query, "rm") or "unknown"
        # A finished take is whole, so a DURABLE copy goes to the captures bucket
        # (streams/<capture_id>.webm) — the volume was only ever the appendable
        # scratch space streaming needs. Best-effort: playback, transcription and
        # the register write all keep working from the segments if S3 is down.
        store = self.audio_store()
        if hasattr(store, "archive_stream"):
            try:
                paths = self.segment_store().segment_paths(cap_id)
                store.archive_stream(cap_id, paths)
            except Exception:  # noqa: BLE001 — archival must never fail the capture
                self.log.warning("stream archive skipped for %s", cap_id, exc_info=True)
        return self._vox_register_and_kick(query, mode, rm, f"vox-seg:{cap_id}", cap_id)

    def _vox_stream_discard(self, query):
        from ..speech.segment_store import SegmentStoreError
        denied = self._stream_owner_check(query, _one(query, "capture_id") or "")
        if denied:
            return denied
        try:
            self.segment_store().discard(_one(query, "capture_id") or "")
        except SegmentStoreError as e:
            return 400, "application/json", _j({"ok": False, "error": str(e)})
        return 200, "application/json", _j({"ok": True})

    def _vox_register_and_kick(self, query, mode: str, rm: str, ref: str, cap_id: str):
        """Create (or replay) the register conversation for stored audio and kick
        the pipeline — shared by the one-shot capture door and the streamed
        finish. The audio is SAFE before this runs; failures say so."""
        if (_one(query, "quick") or "").strip().lower() in ("1", "true", "yes"):
            self._mark_quick(ref)
        # The take's ENGINE choice ("default" | "regional"), user-picked in the
        # recorder. Stored on the row so structuring — now or on any later
        # re-analyse — honours it; anything unrecognised falls back to the box
        # default rather than failing a capture whose audio is already safe.
        engine = (_one(query, "engine") or "").strip().lower()
        if engine not in ("default", "regional"):
            engine = None
        try:
            row = self.vox_runner().register.create(
                recording_mode=mode,
                engine=engine,
                recorder_email=_one(query, "email") or None,
                recorder_name=rm if rm != "unknown" else None,
                capture_id=cap_id or None,
                audio_ref=ref,
                duration_seconds=int(_one(query, "duration") or 0) or None,
                latitude=float(_one(query, "lat")) if _one(query, "lat") else None,
                longitude=float(_one(query, "lng")) if _one(query, "lng") else None,
                consent_id=_one(query, "consent_id") or None,
            )
        except Exception as e:  # noqa: BLE001 — the audio is SAFE; say so honestly
            self.log.exception("VOX capture: register create failed")
            return 502, "application/json", _j({
                "ok": False, "stored_audio": ref,
                "error": f"the register did not accept the conversation: {e}"})
        cid = row.get("id")
        if row.get("replayed") and row.get("status") in ("ready", "submitted"):
            return 200, "application/json", _j({"ok": True, "conversation_id": cid,
                                                "replayed": True, "status": row.get("status")})
        code, ctype, payload = self._vox_process(_j({"conversation_id": cid}))
        out = json.loads(payload)
        return 202, "application/json", _j({"ok": True, "conversation_id": cid,
                                            "status": row.get("status"),
                                            "processing": out.get("ok", False)})

    def _vox_capture(self, query, body: bytes):
        """The new-flow capture door, one POST from the panel: store the audio
        locally, create (or REPLAY, by capture_id) the register conversation row,
        and kick the pipeline. The client can vanish the moment this returns —
        everything after is server-side."""
        cap_id = _one(query, "capture_id") or ""
        mode = _one(query, "mode") or "post_meeting"
        if mode not in ("post_meeting", "live"):
            return 400, "application/json", _j({"ok": False, "error": "mode must be post_meeting|live"})
        if not body:
            return 400, "application/json", _j({"ok": False, "error": "no audio payload"})
        if len(body) > MAX_VOX_AUDIO_BYTES:
            return 413, "application/json", _j({"ok": False,
                "error": "audio too large — recordings upload at ~22 MB per 90 minutes"})
        rm = _one(query, "rm") or "unknown"
        astore = self.audio_store()
        if astore is None:
            # Dev/base posture without a configured store: a local archive under the
            # configured directory. PRISM's subclass supplies the MinIO-backed store.
            from ..speech.audio_store import LocalAudioStore
            directory = ((self.config.get("audio") or {}).get("dir")
                         or os.path.join(os.path.expanduser("~"), ".vocx", "audio"))
            astore = self._local_audio = getattr(self, "_local_audio", None) or \
                LocalAudioStore(directory)
        ref = astore.save(bytes(body), _one(query, "ts") or "", rm,
                          _one(query, "content_type") or "")
        if not ref:
            return 500, "application/json", _j({"ok": False, "error": "audio could not be stored"})
        return self._vox_register_and_kick(query, mode, rm, ref, cap_id)

    def _vox_process(self, body: bytes):
        """Kick (or resume) processing for a conversation and return AT ONCE —
        the pipeline continues server-side; the panel polls the register row.
        Idempotent: a ready row is untouched, an in-flight id spawns nothing."""
        try:
            payload = json.loads(body or b"{}")
        except json.JSONDecodeError:
            return 400, "application/json", _j({"ok": False, "error": "invalid JSON"})
        cid = str(payload.get("conversation_id") or "").strip()
        if not cid:
            return 400, "application/json", _j({"ok": False, "error": "conversation_id required"})
        with self._vox_lock:
            if cid in self._vox_inflight:
                return 202, "application/json", _j({"ok": True, "conversation_id": cid,
                                                    "already_running": True})
            self._vox_inflight.add(cid)

        def _work():
            try:
                # The 202 has already been returned; waiting here IS the queue.
                # Classify before taking a slot: long takes queue on the slow
                # gate too, so notes always find a worker.
                slow = False
                try:
                    row = self.vox_runner().register.get(cid)
                    slow = (row.get("duration_seconds") or 0) >= self._vox_long_take_s
                except Exception:  # noqa: BLE001 — classification is best-effort
                    pass
                if slow:
                    with self._vox_slow_workers, self._vox_workers:
                        self.vox_runner().process(cid, reopen=True)
                else:
                    with self._vox_workers:
                        self.vox_runner().process(cid, reopen=True)
            except Exception:  # noqa: BLE001 — the runner logs; the set must clear
                self.log.exception("VOX pipeline run for %s crashed", cid)
            finally:
                with self._vox_lock:
                    self._vox_inflight.discard(cid)

        import threading
        threading.Thread(target=_work, daemon=True, name=f"vox-run-{cid[:8]}").start()
        return 202, "application/json", _j({"ok": True, "conversation_id": cid})

    def _capabilities(self) -> dict[str, Any]:
        """What this server can do right now, so the app can adapt the UI
        (e.g. open straight to typing when voice STT isn't installed)."""
        import importlib.util
        stt_cfg = self.config.get("stt", {}) or {}
        backend = stt_cfg.get("backend", "faster_whisper")
        stt = False
        try:
            if backend == "stub":
                stt = True
            elif backend == "api":
                stt = bool(os.environ.get((stt_cfg.get("api", {}) or {}).get("endpoint_env", "VOX_STT_API_URL")))
            else:
                stt = importlib.util.find_spec("faster_whisper") is not None
        except Exception:  # noqa: BLE001
            stt = False
        gcfg = self.config.get("google", {}) or {}
        secret = gcfg.get("client_secret_file", "client_secret.json")
        # An EMPTY path means "Google off" — os.path.join(HERE, "") is the package
        # directory, which exists, so the unguarded check would report configured=True.
        google_configured = bool(secret) and (os.path.exists(secret) or (
            not os.path.isabs(secret) and os.path.exists(os.path.join(HERE, secret))))
        provider = (os.environ.get("VOCX_STRUCTURE_PROVIDER") or "anthropic").strip().lower()
        if provider == "sarvam":
            extraction = "sarvam" if os.environ.get("SARVAM_API_KEY") else "offline_stub"
        else:
            extraction = "haiku" if os.environ.get(self.config.get("anthropic_api_key_env", "ANTHROPIC_API_KEY")) else "offline_stub"
        astore = self.audio_store()
        # Structuring engines this box can serve: "default" always (Claude);
        # "regional" only when the Sarvam key is configured — the UI hides the
        # picker entirely when there is only one engine to pick.
        engines = ["default"] + (["regional"] if os.environ.get("SARVAM_API_KEY") else [])
        return {"ok": True, "stt": stt, "stt_backend": backend,
                "engines": engines,
                # True = every take is read by both engines and the reviewer
                # swipes between the readings; the record screen hides its picker.
                "dual_engines": _dual_engines(),
                "audio_store": getattr(astore, "kind", None) or "off",
                "google_configured": google_configured, "extraction": extraction,
                "calendar_enabled": gcfg.get("calendar_enabled", True),
                "drive_enabled": gcfg.get("drive_enabled", False),
                "report_templates": self.config.get("report_templates", []),
                # What a report must carry before it may be filed, and what merely
                # helps. Served rather than compiled into a client so the bar can be
                # raised in config without shipping a new UI — the same rule the
                # templates already follow.
                "completeness": self.config.get("completeness", [])}

    def _store_for(self, data: dict[str, Any]) -> AtlasStore:
        """Resolve against the live register the browser posted (its S), if given;
        otherwise the server's own register file."""
        ents = data.get("entities")
        if ents:
            from app.vocx.core.store import MutableAtlasStore
            return MutableAtlasStore.from_entities(ents)
        return self.store

    def _capture(self, body: bytes):
        from app.vocx.core import pipeline as vocx_pipeline
        try:
            data = json.loads(body or b"{}")
        except json.JSONDecodeError:
            return 400, "application/json", _j({"ok": False, "error": "invalid JSON body"})
        rm = (data.get("rm") or "").strip()
        transcript = (data.get("transcript") or "").strip()
        # in-ATLAS path can send audio inline (base64) so one endpoint serves both
        if not transcript and data.get("audio_b64"):
            import base64
            if len(data["audio_b64"]) > MAX_AUDIO_BYTES * 4 // 3 + 4:
                return 413, "application/json", _j({"ok": False, "error": "audio too large"})
            audio = base64.b64decode(data["audio_b64"])
            store = self.audio_store()
            if store is not None:
                data["_transcript_ref"] = store.save(
                    audio, data.get("capture_ts") or "", rm)
            tr = self.transcriber().transcribe(audio, language=data.get("language"),
                                               prompt=self.stt_prompt())
            transcript = tr.get("text", "").strip()
            data["_transcription"] = tr
        if not transcript or not rm:
            return 400, "application/json", _j({"ok": False, "error": "transcript and rm required"})
        if len(rm) > 120 or len(transcript) > MAX_TRANSCRIPT_CHARS:
            return 413, "application/json", _j({"ok": False, "error": "rm or transcript too long"})
        meta_extra = _gps_meta(data.get)
        if data.get("_transcription", {}).get("language"):
            meta_extra.setdefault("language", data["_transcription"]["language"])
        result = vocx_pipeline.process_capture(
            transcript, rm=rm, capture_ts=data.get("capture_ts"),
            transcript_ref=data.get("_transcript_ref"),
            store=self._store_for(data), config=self.config,
            offline=bool(data.get("offline")), execute=False,  # preview only
            meta_extra=meta_extra)
        # A capture id rides in _meta from preview to commit, making the commit's Register
        # writes idempotent. Client-supplied (offline queue replay) or minted here.
        _stamp_capture_id(result.get("extraction"), data.get("capture_id"))
        if data.get("_transcription"):
            result["transcription"] = data["_transcription"]
        self._preserve_audio_ref(result, rm)
        self._autosave_draft(result, rm)
        self._log_preview(result, rm)
        return 200, "application/json", _j({"ok": True, **result})

    def _preserve_audio_ref(self, result: dict[str, Any], rm: str) -> None:
        """A RE-ANALYSED capture keeps its recording. The typed lane rebuilds the
        extraction from text alone, so the new extraction carries no transcript_ref —
        and the draft then autosaves OVER the version that had one, losing the
        report's audio for good. If the stored draft knows the ref and the fresh
        extraction doesn't, it carries over."""
        ext = result.get("extraction") or {}
        meta = ext.setdefault("_meta", {})
        if meta.get("transcript_ref"):
            return
        cid = meta.get("capture_id")
        store = self.report_store()
        if not cid or store is None:
            return
        from app.vocx import reports as reports_mod
        if not reports_mod.valid_id(str(cid)):
            return
        old = ((store.get(rm, cid) or {}).get("report") or {}).get("extraction") or {}
        ref = (old.get("_meta") or {}).get("transcript_ref")
        if ref:
            meta["transcript_ref"] = ref

    # ---- mobile: audio capture -> pipeline preview -------------------------
    def _capture_audio(self, query, body):
        from app.vocx.core import pipeline as vocx_pipeline
        from app.vocx.speech import stt as vocx_stt
        rm = (_one(query, "rm") or "").strip()
        if not rm or len(rm) > 120:
            return 400, "application/json", _j({"ok": False, "error": "rm required"})
        if not body:
            return 400, "application/json", _j({"ok": False, "error": "empty audio body"})
        if len(body) > MAX_AUDIO_BYTES:
            return 413, "application/json", _j({"ok": False, "error": "audio too large"})
        cid = (_one(query, "capture_id") or "").strip()[:80]
        _set_capture_stage(cid, "received")
        ref = None
        astore = self.audio_store()
        if astore is not None:
            ref = astore.save(bytes(body), _one(query, "ts") or "", rm,
                              content_type=_one(query, "ct") or "")
        try:
            result = vocx_pipeline.process_audio_capture(
                bytes(body), rm=rm, capture_ts=_one(query, "ts"),
                transcript_ref=ref, content_type=_one(query, "ct") or "",
                transcriber=self.transcriber(), store=self.store, config=self.config,
                execute=False,  # preview; the RM confirms via /commit
                stt_prompt=self.stt_prompt(),
                on_stage=lambda s: _set_capture_stage(cid, s),
                meta_extra=_gps_meta(lambda k: _one(query, k)))
        except vocx_stt.SttTimeoutError as e:
            # ANSWER, rather than leave the caller to time out on us. The decode ran past
            # the budget this capture was given, which is a fact about how long the clip
            # needs — not a fault anyone can retry into working. Said plainly here it
            # reaches the recorder as a sentence; left unsaid, the browser aborts on its
            # own clock and reports "VocX did not answer in time", which names nothing.
            # `ref` goes with it: the audio IS stored, and the reference proves it.
            return 504, "application/json", _j({"ok": False, "error": str(e), "ref": ref})
        _stamp_capture_id(result.get("extraction"), _one(query, "capture_id"))
        self._autosave_draft(result, rm)
        self._log_preview(result, rm)
        _set_capture_stage(cid, "done")
        return 200, "application/json", _j({"ok": True, **result})

    def _capture_status(self, query):
        """Where an in-flight capture is in the pipeline — polled by the recorder UI
        while /v1/capture_audio runs. Only a stage word leaks; unknown ids simply
        answer 'unknown' (the poll starts before the upload lands)."""
        cid = (_one(query, "capture_id") or "").strip()[:80]
        entry = _CAPTURE_STAGES.get(cid) if cid else None
        return 200, "application/json", _j(
            {"ok": True, "stage": entry[0] if entry else "unknown"})

    # ---- mobile: commit an approved (possibly edited) capture --------------
    def _commit(self, body):
        from app.vocx.core import pipeline as vocx_pipeline
        try:
            data = json.loads(body or b"{}")
        except json.JSONDecodeError:
            return 400, "application/json", _j({"ok": False, "error": "invalid JSON body"})
        ext = data.get("extraction")
        rm = data.get("rm")
        if not ext or not rm:
            return 400, "application/json", _j({"ok": False, "error": "extraction and rm required"})

        store = self._store_for(data)   # live register from ATLAS, or the server's
        vocx_gate.override_entity(ext, store, code=data.get("chosen_code"),
                                 new_lead=bool(data.get("new_lead")), company=data.get("company"))
        vocx_gate.apply_edits(ext, data.get("edits"))
        ext.setdefault("_meta", {})["rm"] = rm

        summary = data.get("summary") or vocx_pipeline._fallback_summary(ext)
        decision = vocx_gate.gate(ext, self.config)
        plan = vocx_gate.plan_writes(ext, store, self.config, summary=summary)

        capture_id = (data.get("capture_id")
                      or (ext.get("_meta") or {}).get("capture_id") or None)
        # Explicit "Log To": route the interaction at a chosen product line / subject.
        log_to = data.get("log_to")
        if log_to is not None:
            import uuid as _uuid
            ok_types = {"Lead", "Deal", "Entity", "Lending", "Syndication", "AssetMonetisation"}
            try:
                st, sid = log_to.get("subject_type"), str(_uuid.UUID(str(log_to.get("subject_id"))))
            except (ValueError, AttributeError, TypeError):
                st, sid = None, None
            if st not in ok_types or not sid:
                return 400, "application/json", _j(
                    {"ok": False, "error": "log_to needs subject_type in "
                     + "/".join(sorted(ok_types)) + " and a UUID subject_id"})
            log_to = {"subject_type": st, "subject_id": sid}
        writer = None
        writer_error = None
        if self.writer_factory:
            try:
                writer = self.writer_factory(rm, store, self.config, capture_id=capture_id)
            except Exception as e:  # noqa: BLE001 — no token, missing libs, refresh failure…
                writer_error = f"{type(e).__name__}: {e}"
                self.log.warning("writer_factory failed for %s: %s", rm, writer_error)
        writer = writer or vocx_gate.MockWriter()
        writes = writer.execute(plan, {"extraction": ext, "transcript": data.get("transcript", ""),
                                       "summary": summary, "log_to": log_to})
        if writes.get("ok") and self.report_store() is not None and capture_id:
            from app.vocx import reports as reports_mod
            if reports_mod.valid_id(capture_id):
                self.report_store().save(rm, capture_id, reports_mod.make_doc(
                    rm, capture_id, "committed",
                    {"extraction": ext, "summary": summary}, writes=writes))
        ops = {r.get("op"): r.get("status") for r in (writes.get("results") or [])}
        self.log.info("vocx commit capture=%s rm=%s committed=%s ops=%s writer_error=%s",
                      capture_id, rm, bool(writes.get("ok")), ops, writer_error)
        return 200, "application/json", _j({"ok": True, "committed": bool(writes.get("ok")),
                                            "decision": decision, "write_plan": plan, "writes": writes,
                                            "writer_error": writer_error})

    # ---- AI auto-fill for a template's extra fields ------------------------
    def _template_fill(self, body):
        """Given the transcript and a template's fields, ask Haiku to fill just
        those fields from what was said. Returns {values: {key: value}}."""
        try:
            data = json.loads(body or b"{}")
        except json.JSONDecodeError:
            return 400, "application/json", _j({"ok": False, "error": "invalid JSON"})
        transcript = (data.get("transcript") or "").strip()
        fields = [f for f in (data.get("fields") or []) if f.get("key")]
        if not transcript or not fields:
            return 200, "application/json", _j({"ok": True, "values": {}})
        key_env = self.config.get("anthropic_api_key_env", "ANTHROPIC_API_KEY")
        if not os.environ.get(key_env):
            return 200, "application/json", _j({"ok": False, "error": "no_api_key", "values": {}})
        try:
            import anthropic

            from app.vocx.core import extract as vocx_extract
            client = anthropic.Anthropic(api_key=os.environ[key_env])
            model = self.config.get("model", "claude-haiku-4-5-20251001")
            spec = "\n".join("- {} (json key: {})".format(f.get("label") or f["key"], f["key"]) for f in fields)
            sys_prompt = ("You extract specific fields from a meeting transcript for a lending/finance CRM. "
                          "Return ONE JSON object mapping each json key to a short string value, or null if the "
                          "field is not clearly stated. NEVER guess. No prose, no markdown fences — the first "
                          "character must be { and the last }.\n\nFields to fill:\n" + spec)
            resp = client.messages.create(
                model=model, max_tokens=900, system=sys_prompt,
                messages=[{"role": "user", "content": "Transcript:\n\"\"\"\n" + transcript + "\n\"\"\""}])
            text = "".join(getattr(b, "text", "") for b in resp.content).strip()
            parsed = vocx_extract._parse_json_lenient(text) or {}
            keys = {f["key"] for f in fields}
            values = {k: str(v).strip() for k, v in parsed.items() if k in keys and v not in (None, "", [])}
            return 200, "application/json", _j({"ok": True, "values": values})
        except Exception as e:  # noqa: BLE001
            return 200, "application/json", _j({"ok": False, "error": str(e), "values": {}})

    # ---- diagnostic: prove which calendar VOX actually writes to -----------
    def _calendar_test(self, query):
        """Create a real test event NOW and report which Google account it landed
        on — so 'I can't see my follow-up' is answered definitively (usually the
        event is on a different account than the one being viewed)."""
        import datetime as _dt
        rm = _one(query, "rm") or "RM"
        if not self.writer_factory:
            return 200, "application/json", _j({"ok": False,
                "error": "Google writes are OFF on the server (started with --no-google)."})
        try:
            writer = self.writer_factory(rm, self.store, self.config)
        except Exception as e:  # noqa: BLE001 — no token / no fallback
            return 200, "application/json", _j({"ok": False,
                "error": f"No Google token for {rm} (and demo fallback found none). Connect Google first. [{e}]"})
        try:
            cal = getattr(writer, "cal", None)
            if cal is None:
                return 200, "application/json", _j({"ok": False, "error": "writer has no calendar (register-only)."})
            email = None
            try:
                prim = cal.calendar.calendars().get(calendarId="primary").execute()
                email = prim.get("id")
            except Exception:  # noqa: BLE001
                pass
            d = (_dt.date.today() + _dt.timedelta(days=1)).isoformat()
            r = cal.create_event("VOX calendar test ✓", d, "16:00", "video",
                                 "If you can see this at 4pm tomorrow, VOX is writing to THIS calendar.")
            return 200, "application/json", _j({"ok": True, "link": r.get("link"),
                                                "calendar_email": email, "date": d, "rm": rm})
        except Exception as e:  # noqa: BLE001
            return 200, "application/json", _j({"ok": False, "error": f"Calendar write failed: {e}"})

    # ---- PKCE persistence (tokens volume; entries expire after 15 min) ------
    def _pkce_path(self) -> str:
        d = self.config.get("google", {}).get("tokens_dir", "vocx_tokens")
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, "vocx_pkce.json")

    # ---- one-time auth tickets --------------------------------------------
    # A "Connect Google" tab is a plain browser navigation: it cannot carry the
    # panel's bearer token, and the gateway (rightly) refuses anonymous
    # /auth/start so nobody can land a token in someone else's slot. The ticket
    # squares that circle: the AUTHENTICATED follow_up call mints a short-lived
    # single-use ticket bound to the verified caller, and /auth/start accepts
    # the ticket in place of the identity it cannot have.
    def _ticket_path(self) -> str:
        d = self.config.get("google", {}).get("tokens_dir", "vocx_tokens")
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, "vocx_auth_tickets.json")

    def _ticket_mint(self, rm: str) -> str:
        import secrets
        import time as _t
        path = self._ticket_path()
        data = {}
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, json.JSONDecodeError):
                data = {}
        now = _t.time()
        data = {k: v for k, v in data.items() if now - v.get("ts", 0) < 300}
        ticket = secrets.token_urlsafe(24)
        data[ticket] = {"rm": rm, "ts": now}
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return ticket

    def _ticket_pop(self, ticket: str) -> str | None:
        import time as _t
        path = self._ticket_path()
        if not os.path.exists(path):
            return None
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError):
            return None
        entry = data.pop(ticket, None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        if not entry or _t.time() - entry.get("ts", 0) > 300:
            return None
        return entry.get("rm") or None

    def _pkce_save(self, rm: str, verifier: str | None) -> None:
        import time as _t
        path = self._pkce_path()
        data = {}
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, json.JSONDecodeError):
                data = {}
        now = _t.time()
        data = {k: v for k, v in data.items() if now - v.get("ts", 0) < 900}
        data[rm] = {"verifier": verifier, "ts": now}
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def _pkce_pop(self, rm: str) -> str | None:
        path = self._pkce_path()
        if not os.path.exists(path):
            return None
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError):
            return None
        entry = data.pop(rm, None)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return entry.get("verifier") if entry else None

    # ---- mobile: per-user Google auth --------------------------------------
    def _token_store(self):
        from app.vocx.google.oauth import TokenStore
        return TokenStore(self.config.get("google", {}).get("tokens_dir", "vocx_tokens"))

    def _auth_status(self, query):
        rm = _one(query, "rm")
        if not rm:
            return 400, "application/json", _j({"ok": False, "error": "rm required"})
        return 200, "application/json", _j({"ok": True, "rm": rm, "connected": self._token_store().has(rm)})

    def _auth_start(self, query):
        ticket = _one(query, "ticket")
        if ticket:
            rm = self._ticket_pop(ticket)
            if not rm:
                return 401, "application/json", _j({"ok": False,
                    "error": "This connect link has expired — tap Add to Calendar again."})
        else:
            rm = _one(query, "rm")
        if not rm:
            return 400, "application/json", _j({"ok": False, "error": "rm required"})
        try:
            from app.vocx.google.oauth import authorization_url, build_flow
            flow = build_flow(self.config)
            url = authorization_url(flow, rm)
            # Remember the PKCE verifier this flow generated, so the callback can complete
            # the exchange — persisted on the tokens volume, not in process memory, so a
            # restart or a second replica between start and callback cannot lose it.
            self._pkce_save(rm, getattr(flow, "code_verifier", None))
            # ?go=1 -> redirect the browser straight to Google, so you can connect
            # a specific RM by visiting /v1/auth/start?rm=Shubh&go=1
            if _one(query, "go"):
                page = ("<meta name=viewport content='width=device-width,initial-scale=1'>"
                        f"<script>location.replace({json.dumps(url)})</script>"
                        "<p style='font:16px system-ui;padding:24px'>Redirecting to Google…</p>"
                        )
                return 200, "text/html; charset=utf-8", page.encode("utf-8")
            return 200, "application/json", _j({"ok": True, "url": url})
        except FileNotFoundError:
            return 503, "application/json", _j({"ok": False, "error": "google_not_configured",
                "hint": "Add client_secret.json and set google.redirect_uri in atlas_config.json."})
        except Exception as e:  # noqa: BLE001
            return 503, "application/json", _j({"ok": False, "error": str(e)})

    def _auth_callback(self, query):
        code = _one(query, "code")
        rm = _one(query, "state")
        if not code or not rm:
            return 400, "text/html", b"<h1>Missing code/state</h1>"
        try:
            from app.vocx.google.oauth import build_flow, exchange_code
            flow = build_flow(self.config)
            cv = self._pkce_pop(rm)                # restore the verifier from /auth/start
            if cv is not None:
                flow.code_verifier = cv
            creds = exchange_code(flow, code)
            self._token_store().save_credentials(rm, creds)
            return 200, "text/html; charset=utf-8", (
                "<meta name=viewport content='width=device-width,initial-scale=1'>"
                "<body style='font:16px system-ui;padding:40px;text-align:center'>"
                f"<h2>✓ {rm} connected</h2>"
                "<p>Google Calendar is linked. You can close this tab and return to VOM — "
                "it will notice automatically.</p>"
                "<script>try{window.close()}catch(e){}"
                "setTimeout(function(){document.body.insertAdjacentHTML('beforeend',"
                "'<p style=\"color:#888\">(If this tab didn\\'t close, just switch back to the VOM tab.)</p>')},800);"
                "</script></body>"
            ).encode()
        except Exception as e:  # noqa: BLE001
            return 500, "text/html", (f"<h1>Auth failed</h1><p>{e}</p>").encode()


# --- helpers ------------------------------------------------------------------
def _j(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


# In-flight capture stages, keyed by the client-generated capture_id. In-memory on
# purpose: the stage only matters while the /v1/capture_audio request is running in
# this same process, and a restart mid-capture loses the request anyway. Entries
# self-prune so an abandoned poll can never grow the map.
_CAPTURE_STAGES: dict[str, tuple[str, float]] = {}
_CAPTURE_STAGE_TTL_S = 900.0


def _set_capture_stage(capture_id: str, stage: str) -> None:
    if not capture_id:
        return
    import time as _time

    now = _time.time()
    for k in [k for k, (_, at) in _CAPTURE_STAGES.items()
              if now - at > _CAPTURE_STAGE_TTL_S]:
        _CAPTURE_STAGES.pop(k, None)
    _CAPTURE_STAGES[capture_id] = (stage, now)


def _one(query: dict[str, Any], key: str, default=None):
    v = query.get(key)
    if isinstance(v, list):
        return v[0] if v else default
    return v if v is not None else default


def _search_args(query: dict[str, Any]) -> dict[str, Any]:
    g = lambda k, d=None: _one(query, k, d)  # noqa: E731
    args = {
        "company": g("company"), "user": g("user"),
        "date_from": g("from") or g("date_from"), "date_to": g("to") or g("date_to"),
        "itype": g("type") or g("itype"), "ref_type": g("ref_type"),
        "q": g("q"), "sort": g("sort", "desc"),
    }
    limit = g("limit"); offset = g("offset")
    args["limit"] = int(limit) if (limit not in (None, "")) else 50
    args["offset"] = int(offset) if (offset not in (None, "")) else 0
    return {k: v for k, v in args.items() if v is not None}


def _panel_html() -> bytes:
    path = os.path.join(HERE, "vox_panel.html")
    if os.path.exists(path):
        with open(path, "rb") as fh:
            return fh.read()
    return b"<h1>VOX</h1><p>vox_panel.html not found.</p>"


def _asset(name: str, fallback: bytes = b"not found") -> bytes:
    path = os.path.join(HERE, "vox_mobile", name)
    if os.path.exists(path):
        with open(path, "rb") as fh:
            return fh.read()
    return fallback


# --- stdlib http.server adapter (standalone dev) ------------------------------
def serve(host: str = "127.0.0.1", port: int = 8765,
          store: AtlasStore | None = None, config: dict[str, Any] | None = None):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    app = VocxApp(store, config)

    class Handler(BaseHTTPRequestHandler):
        def _do(self, method):
            parsed = urlparse(self.path)
            query = {k: v for k, v in parse_qs(parsed.query).items()}
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = self.rfile.read(length) if length else b""
            status, ctype, payload = app.handle(method, parsed.path, query, body)
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            self._do("GET")

        def do_POST(self):
            self._do("POST")

        def log_message(self, *a):
            pass  # requests are logged by VoxApp

    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"VOX panel on http://{host}:{port}/  ({len(app.store.interactions)} interactions)")
    httpd.serve_forever()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="VOX web panel server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    serve(a.host, a.port)
