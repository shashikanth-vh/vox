"""Studio — an Admin's chat bench over Sarvam's APIs, with the tokens every call spends.

A ChatGPT-style screen (ATLAS → Studio) for trying what the desk's AI vendor can do
before it is built into a workflow: chat with Sarvam's models and GLM (streamed, with
the model's reasoning shown apart from its answer), files read into the chat, translation,
transliteration, language detection, text to speech and speech to text. Nothing here
touches company data — what an Admin uploads is read for that conversation only and
never stored; conversations live in the Admin's own browser.

Rules this module keeps:

* **Admin only, opt-in.** Every route needs the Admin role from the gateway's signed
  context (header trust only in dev) and ``WORKFLOWS_STUDIO_ENABLED``; a deployment
  that has not opted in answers 404, so the screen stays hidden there.
* **Sarvam's API only.** The models are a fixed catalogue (``MODELS``) — Sarvam's own,
  GLM, DeepSeek and Kimi, all served by Sarvam's API — and every call uses the
  deployment's ``SARVAM_API_KEY``. A model outside the catalogue is refused, not passed
  through. Sarvam enables its BETA models per key: which ones this key may call comes
  from Sarvam's own listing (``/v2/models``, ``whitelisted``), so a beta model shows as
  "needs access" until Sarvam turns it on, and then works with no change here.
* **Usage is what Sarvam reports.** Token counts come from the provider's ``usage``
  block, never an estimate; when a reply carries none the screen says "not reported".
  The language APIs bill by characters and speech by audio, so those are counted
  instead. The ledger is per person, in memory since the orchestrator started (a
  restart clears it, and the screen says so), and each call is logged with its numbers.
* **Never silent.** A file part that could not be read is named with its reason; a
  refusal from Sarvam reaches the screen in Sarvam's words.
* **Prompts are PRISM's own, read live.** The Prompts playground shows the prompts the
  CAM and IRG pipelines really send — the system prompt, each stage's instruction, and
  each section's instruction composed from the credit team's master prompt (read from
  the Register as the Admin) exactly as ``section_task`` builds it. Edits there are a
  playground: they change nothing the desk generates.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import datetime as _dt
import io
import re
import time as _time
import wave
from collections import deque
from collections.abc import AsyncIterator
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import httpx
import orjson
from fastapi import Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app import cam_pipeline as cp
from app.archive import MEMBER_CTYPE, is_zip, unpack_zip
from app.cam import _ASK_SYSTEM, _SYSTEM, extract_text, image_suffix, is_pdf, markdown_tables
from app.irg import IRG_TITLE, irg_prompt
from evam_backend_core.logging import get_logger

log = get_logger("studio")

# The chat models, as Sarvam's /v2/models lists them (Nov 2026; prices from Sarvam's
# model page, ₹ per million tokens in / out, reasoning billed as output).
# ``efforts``: the reasoning efforts that CHANGE the answer, as measured live on 23 Nov
# 2026 (two questions, two or three runs each, reasoning tokens counted):
#   GLM 5.3 / Flash take only low, high, max (Sarvam refuses others), and each step
#   really reasons more (median 190 → 324 → 1,587 tokens on GLM 5.3) — GLM always gets
#   one. DeepSeek V4.1 Flash: none turns thinking off, and low → max rises steadily
#   (568 → 804). Sarvam 105B accepts ANY word (even "xhigh") and low / medium / high made
#   no measurable difference, so only "none" (thinking off) is offered beside its default.
#   An effort that changes nothing is not offered: a setting must do what it says.
# ``images``: it reads pictures sent with a message;
# ``max_tokens``: the most one answer may spend, reasoning included; ``beta``: Sarvam
# enables it per key on request.
MODELS: dict[str, dict[str, Any]] = {
    "glm5.3": {"label": "GLM 5.3", "family": "GLM", "images": False,
               "efforts": ["low", "high", "max"], "default_effort": "low",
               "context": 1_048_576, "max_tokens": 32_000,
               "note": "GLM's strongest — long documents, careful reasoning"},
    "glm5.3-flash": {"label": "GLM 5.3 Flash", "family": "GLM", "images": True,
                     "efforts": ["low", "high", "max"], "default_effort": "low",
                     "context": 1_048_576, "max_tokens": 32_000,
                     "note": "Fast GLM that also reads images"},
    "sarvam-105b": {"label": "Sarvam 105B", "family": "Sarvam", "images": False,
                    "efforts": ["none"], "default_effort": "",
                    "context": 128_000, "max_tokens": 16_000,
                    "note": "Sarvam's reasoning model, strong in Indian languages"},
    "sarvam-105b-conversations": {"label": "Sarvam 105B Conversations", "family": "Sarvam",
                                  "images": False, "efforts": [], "default_effort": "",
                                  "context": 32_000, "max_tokens": 8_192,
                                  "note": "Sarvam's quick conversational model"},
    "deepseekv4.1-flash-1017": {"label": "DeepSeek V4.1 Flash", "family": "DeepSeek",
                                "images": True,
                                "efforts": ["none", "low", "medium", "high", "max"],
                                "default_effort": "", "context": 1_048_576,
                                "max_tokens": 32_000, "beta": False,
                                "note": "Fast DeepSeek that reads images · ₹25 / ₹105"},
    "deepseekv4-pro": {"label": "DeepSeek V4 Pro", "family": "DeepSeek", "images": False,
                       "efforts": ["none", "low", "high", "max"], "default_effort": "",
                       "context": 1_000_000, "max_tokens": 32_000, "beta": True,
                       "note": "DeepSeek's strongest, text only · ₹115 / ₹350"},
    "kimi-k3": {"label": "Kimi K3", "family": "Kimi", "images": True,
                "efforts": ["low", "high", "max"], "default_effort": "",
                "context": 1_048_576, "max_tokens": 32_000, "beta": True,
                "note": "Moonshot's Kimi, always thinks, reads images · ₹270 / ₹1,350"},
}
for _spec in MODELS.values():
    _spec.setdefault("beta", False)

LANGUAGES: dict[str, str] = {
    "en-IN": "English", "hi-IN": "Hindi", "bn-IN": "Bengali", "gu-IN": "Gujarati",
    "kn-IN": "Kannada", "ml-IN": "Malayalam", "mr-IN": "Marathi", "od-IN": "Odia",
    "pa-IN": "Punjabi", "ta-IN": "Tamil", "te-IN": "Telugu", "as-IN": "Assamese",
    "brx-IN": "Bodo", "doi-IN": "Dogri", "kok-IN": "Konkani", "ks-IN": "Kashmiri",
    "mai-IN": "Maithili", "mni-IN": "Manipuri", "ne-IN": "Nepali", "sa-IN": "Sanskrit",
    "sat-IN": "Santali", "sd-IN": "Sindhi", "ur-IN": "Urdu",
}
# Mayura reads the first eleven only (and can detect the source); sarvam-translate all.
MAYURA_LANGUAGES = set(list(LANGUAGES)[:11])
# What each of Sarvam's other APIs covers, as the desk's key found it (23 Nov 2026):
# transliteration and Saarika take the eleven only (Sarvam answers a bare 400 for the
# rest); Saaras v3 hears all 23. Bulbul speaks the eleven, and the other twelve are a
# Sarvam beta enabled per key — those are sent anyway, so they work the day Sarvam turns
# them on, and until then Sarvam's own "request beta access" reaches the screen.
TRANSLITERATE_LANGUAGES = MAYURA_LANGUAGES
TTS_LANGUAGES = MAYURA_LANGUAGES
STT_LANGUAGES = {"saarika:v2.5": MAYURA_LANGUAGES, "saaras:v3": set(LANGUAGES)}
TRANSLATE_MODELS = ["sarvam-translate:v1", "mayura:v1"]
TRANSLATE_MODES = ["formal", "modern-colloquial", "classic-colloquial", "code-mixed"]
TTS_MODEL = "bulbul:v3"
TTS_SPEAKERS = [
    "shubh", "aditya", "ritu", "ashutosh", "priya", "neha", "rahul", "pooja", "rohan",
    "simran", "kavya", "amit", "dev", "ishita", "shreya", "ratan", "varun", "manan",
    "sumit", "roopa", "kabir", "aayan", "advait", "anand", "tanya", "tarun", "sunny",
    "mani", "gokul", "vijay", "shruti", "suhani", "mohit", "kavitha", "rehan", "soham",
    "rupali"]
STT_MODELS = {"transcribe": ["saarika:v2.5", "saaras:v3"],
              "translate": ["saaras:v3", "saaras:v2.5"]}

# What one Sarvam language call takes; longer text is split at paragraph, then sentence
# boundaries and the pieces sent in order.
_CHUNK = {"mayura:v1": 900, "sarvam-translate:v1": 1800, "transliterate": 900,
          "tts": 1500}
# Zips inside a dropped zip are opened this deep (the archive's size budget spans them all).
STUDIO_ZIP_DEPTH = 5
_DOCRAG_SUFFIXES = {".pdf", ".xlsx", ".xls", ".png", ".jpg", ".jpeg", ".webp", ".tif",
                    ".tiff"}


# The pipeline's stage instructions, as the Prompts playground lists them: (id, title,
# what it does, the template). Placeholders in braces ({issues}, {draft} …) are what
# PRISM fills in at run time; the playground leaves them for the Admin to replace.
STAGES: list[tuple[str, str, str, str]] = [
    ("digest", "Fact sheet (per document)",
     "Reads one document (or one part of a long one) into a fact sheet. Your content = "
     "the document's text.", cp.DIGEST_TASK),
    ("dataset", "Financial dataset workpaper",
     "Builds the locked multi-year dataset from all fact sheets. Your content = fact "
     "sheets.", cp.DATASET_TASK),
    ("dataset-light", "Financial dataset (IRG, concise)",
     "The IRG's shorter dataset when no CAM dataset is cached.", cp.LIGHT_DATASET_TASK),
    ("checks", "Public information checks",
     "Lists the public checks the prompt requires and what PRISM's sources answer.",
     cp.CHECKS_TASK),
    ("title", "Title page", "The CAM's title block. Replace {today} with a date.",
     cp.TITLE_TASK),
    ("repair", "Repair a section",
     "Sent back to the writer with PRISM's findings. Replace {issues} and {draft}.",
     cp.REPAIR_TASK),
    ("dataset-fix", "Repair the dataset",
     "Sent when the dataset breaks balance-sheet checks. Replace {flags} and {workpaper}.",
     cp.DATASET_FIX_TASK),
    ("outline", "Plan a part (v2 harness)",
     "Plans a part into sub-sections. Replace {title}, {spec}, {owned}, {tokens}.",
     cp.OUTLINE_TASK),
    ("sub", "Write a sub-section (v2 harness)",
     "Writes one planned sub-section. Replace the braces.", cp.SUB_TASK),
    ("critic", "Committee reviewer (v2 harness)",
     "Reviews a part against the credit team's standards. Replace the braces.",
     cp.CRITIC_TASK.replace("{standards}", cp.REVIEW_STANDARDS)),
    ("repair-sub", "Repair a sub-section (v2 harness)",
     "Fixes the reviewer's points. Replace {issues} and {text}.", cp.REPAIR_SUB_TASK),
]


def rules_system(rules: str) -> str:
    """The system prompt every staged-draft call carries (``draft_staged``)."""
    return f"{_SYSTEM}\n\n===== THE CREDIT TEAM'S RULES (Block A) =====\n{rules}"


def prompt_view(mp: cp.MasterPrompt, title: str) -> dict[str, Any]:
    """A master prompt as the playground shows it: the system prompt the calls carry,
    and each section's instruction as the writer receives it on a file with computed
    ratios and a term sheet (the usual case)."""
    return {"title": title, "system": rules_system(mp.rules), "rules": mp.rules,
            "phases": mp.phases, "qa": mp.qa,
            "sections": [{"title": s.title, "heading": s.heading, "final": s.final,
                          "words": list(s.word_range) if s.word_range else None,
                          "spec": s.spec,
                          "instruction": cp.section_task(s, True, terms=True)}
                         for s in mp.sections]}


def chunks(text: str, limit: int) -> list[str]:
    """``text`` in pieces of at most ``limit`` characters, cut at a paragraph, else a
    sentence, else a space — so a translation is never asked to start mid-word."""
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    out: list[str] = []
    rest = text
    while len(rest) > limit:
        window = rest[:limit]
        cut = window.rfind("\n\n")
        if cut < limit // 3:
            ends = [m.end() for m in re.finditer(r"[.!?।॥]\s", window)]
            cut = ends[-1] if ends and ends[-1] >= limit // 3 else -1
        if cut < limit // 3:
            cut = window.rfind(" ")
        if cut <= 0:
            cut = limit
        out.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        out.append(rest)
    return [c for c in out if c]


def usage_fields(usage: dict[str, Any] | None) -> dict[str, int]:
    """Sarvam's OpenAI-style ``usage`` block as flat counts (absent = 0)."""
    u = usage or {}
    done = u.get("completion_tokens_details") or {}
    sent = u.get("prompt_tokens_details") or {}
    prompt = int(u.get("prompt_tokens") or 0)
    completion = int(u.get("completion_tokens") or 0)
    return {"prompt_tokens": prompt, "completion_tokens": completion,
            "reasoning_tokens": int(done.get("reasoning_tokens") or 0),
            "cached_tokens": int(sent.get("cached_tokens") or 0),
            "total_tokens": int(u.get("total_tokens") or prompt + completion)}


def wav_seconds(blob: bytes) -> float | None:
    """The length of a WAV clip, or None for any other container."""
    if not blob.startswith(b"RIFF"):
        return None
    try:
        with wave.open(io.BytesIO(blob)) as w:
            rate = w.getframerate()
            return round(w.getnframes() / rate, 2) if rate else None
    except (wave.Error, EOFError):
        return None


def _blank() -> dict[str, Any]:
    return {"calls": 0, "failed": 0, "prompt_tokens": 0, "completion_tokens": 0,
            "reasoning_tokens": 0, "total_tokens": 0, "characters": 0,
            "audio_seconds": 0.0, "pages": 0, "seconds": 0.0, "by_model": {}}


def _add(bucket: dict[str, Any], row: dict[str, Any]) -> None:
    """Fold one call (or one person's totals) into a bucket of totals."""
    bucket["calls"] += row.get("calls", 1)
    bucket["failed"] += row["failed"] if "failed" in row else (0 if row["ok"] else 1)
    for k in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "total_tokens",
              "characters", "pages"):
        bucket[k] += row[k]
    for k in ("audio_seconds", "seconds"):
        bucket[k] = round(bucket[k] + row[k], 2)


class UsageLedger:
    """Every Studio call: totals per person (and per model within them) plus the most
    recent calls. With a ``folder`` (Studio's data folder) each call is also appended to a
    month's file there and the totals are rebuilt from those files at start — so a restart
    or a deploy no longer sets the counts back to zero. Without one, memory only."""

    def __init__(self, keep: int = 300, folder: str = "") -> None:
        self.started = _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds")
        self.recent: deque[dict[str, Any]] = deque(maxlen=keep)
        self.people: dict[str, dict[str, Any]] = {}
        self.folder = Path(folder) if folder else None
        self.kept = False
        self.write_error = ""
        if self.folder is not None:
            self._replay()

    def _replay(self) -> None:
        """Rebuild the totals from the month files, oldest first."""
        assert self.folder is not None
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            files = sorted(self.folder.glob("usage-*.jsonl"))
        except OSError as exc:
            self.write_error = f"usage folder unreadable ({exc})"
            return
        first = ""
        for f in files:
            try:
                lines = f.read_text("utf-8").splitlines()
            except OSError:
                continue
            for line in lines:
                try:
                    row = orjson.loads(line)
                except orjson.JSONDecodeError:
                    continue      # a line cut short by a crash: the rest still count
                first = first or str(row.get("at") or "")
                self._fold(row)
        self.kept = True
        if first:
            self.started = first

    def _fold(self, row: dict[str, Any]) -> None:
        self.recent.appendleft(row)
        person = self.people.setdefault(row["who"], _blank())
        if row["model"] not in person["by_model"]:
            person["by_model"][row["model"]] = {
                k: v for k, v in _blank().items() if k != "by_model"}
        for b in (person, person["by_model"][row["model"]]):
            _add(b, row)

    def record(self, who: str, api: str, model: str, *, ok: bool, seconds: float,
               usage: dict[str, int] | None = None, characters: int = 0,
               audio_seconds: float = 0.0, pages: int = 0, error: str = "") -> dict[str, Any]:
        u = usage or {}
        at = _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds")
        row: dict[str, Any] = {"at": at, "who": who,
               "api": api, "model": model, "ok": ok, "seconds": round(seconds, 2),
               "prompt_tokens": u.get("prompt_tokens", 0),
               "completion_tokens": u.get("completion_tokens", 0),
               "reasoning_tokens": u.get("reasoning_tokens", 0),
               "total_tokens": u.get("total_tokens", 0),
               "characters": characters, "audio_seconds": round(audio_seconds, 2),
               "pages": pages, "error": error[:300]}
        self._fold(row)
        if self.folder is not None:
            # One short line appended per call (the month's file); a failure is reported
            # on the Usage screen, never raised into the call that was counted.
            try:
                with open(self.folder / f"usage-{at[:7]}.jsonl", "ab") as f:
                    f.write(orjson.dumps(row) + b"\n")
                self.write_error = ""
            except OSError as exc:
                self.write_error = f"could not keep the usage on disk ({exc})"
        log.info("studio_call", extra={k: v for k, v in row.items() if k != "at"})
        return row

    def snapshot(self, who: str) -> dict[str, Any]:
        everyone = {k: v for k, v in _blank().items() if k != "by_model"}
        for person in self.people.values():
            _add(everyone, person)
        return {"since": self.started, "kept": self.kept, "write_error": self.write_error,
                "you": self.people.get(who) or _blank(),
                "everyone": everyone,
                "people": [{"who": k, **{x: v[x] for x in ("calls", "total_tokens",
                                                            "characters", "audio_seconds")}}
                           for k, v in sorted(self.people.items())],
                "recent": list(self.recent)[:100]}


# --------------------------------------------------------------------------- #
# Request bodies
# --------------------------------------------------------------------------- #
class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4_000_000)
    # Pictures sent with this message, as data: URLs (only for a model that reads them).
    images: list[str] = Field(default_factory=list, max_length=8)


class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # What the call is for, as the usage ledger counts it: the chat, or a prompt tried
    # in the Prompts playground.
    purpose: Literal["chat", "prompt"] = "chat"
    model: str = Field(min_length=1, max_length=80)
    messages: list[ChatMessage] = Field(min_length=1, max_length=400)
    system: str = Field(default="", max_length=50_000)
    reasoning_effort: str = Field(default="", max_length=10)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=16, le=64_000)


class FileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=300)
    content_type: str = Field(default="", max_length=200)
    # Empty is let through to be refused by name ("x.txt is empty"), not as a bare
    # "one or more fields are invalid".
    data_b64: str = Field(default="", max_length=48_000_000)


class TranslateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: str = Field(min_length=1, max_length=30_000)
    source_language_code: str = Field(default="auto", max_length=10)
    target_language_code: str = Field(min_length=2, max_length=10)
    model: str = Field(default="sarvam-translate:v1", max_length=40)
    mode: str = Field(default="", max_length=30)


class TransliterateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: str = Field(min_length=1, max_length=10_000)
    source_language_code: str = Field(default="auto", max_length=10)
    target_language_code: str = Field(min_length=2, max_length=10)


class DetectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: str = Field(min_length=1, max_length=10_000)


class SpeakIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=15_000)
    target_language_code: str = Field(default="en-IN", max_length=10)
    speaker: str = Field(default="", max_length=30)
    pace: float = Field(default=1.0, ge=0.5, le=2.0)


class MasterPromptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # A master prompt on the Register (a cam_prompt template, read as the Admin), or its
    # text as pasted or uploaded.
    doc_id: str | None = Field(default=None, max_length=64)
    text: str | None = Field(default=None, max_length=400_000)
    title: str = Field(default="", max_length=300)


class TranscribeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # The browser cuts a long recording into clips Sarvam's REST API takes (≤ 30 s
    # each) and sends them in order; one clip is fine for a short one.
    clips_b64: list[str] = Field(min_length=1, max_length=120)
    mode: Literal["transcribe", "translate"] = "transcribe"
    model: str = Field(default="", max_length=40)
    language_code: str = Field(default="unknown", max_length=10)


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
def mount_studio(app: Any, settings: Any, *, denied: Any, verified_email: Any,
                 caller_context: Any, problem: Any, reg_headers: Any = None) -> UsageLedger:
    """Register the Studio routes (closure-mounted like the CAM workbench). Returns the
    ledger so tests can read what was counted."""

    data_dir = (getattr(settings, "studio_data_dir", "") or "").strip()
    ledger = UsageLedger(folder=f"{data_dir}/usage" if data_dir else "")
    root = (getattr(settings, "studio_sarvam_base_url", "") or "https://api.sarvam.ai").rstrip("/")
    timeout = float(getattr(settings, "studio_timeout_s", 300.0))
    max_bytes = int(getattr(settings, "studio_max_file_mb", 25)) * 1024 * 1024
    max_chars = int(getattr(settings, "studio_max_file_chars", 400_000))
    docrag_url = (getattr(settings, "docrag_url", "") or "").rstrip("/")

    def _key() -> str:
        return (getattr(settings, "sarvam_api_key", "") or "").strip()

    # Sarvam's own word on which models this key may call, kept 10 minutes.
    listing: dict[str, Any] = {"at": 0.0, "ids": None}

    async def _access(request: Request) -> dict[str, bool] | None:
        """model id → whether this key may call it, from Sarvam's /v2/models; None when
        the listing cannot be read (every model is then offered, and a refusal comes
        back in Sarvam's words)."""
        if listing["ids"] is not None and _time.monotonic() - listing["at"] < 600:
            return listing["ids"]
        try:
            r = await request.app.state.http.get(f"{root}/v2/models", headers=_auth(),
                                                 timeout=httpx.Timeout(15.0))
            rows = (r.json() or {}).get("data") if r.status_code < 300 else None
        except (httpx.HTTPError, ValueError):
            rows = None
        if not isinstance(rows, list):
            return None
        ids = {str(m.get("id")): bool(m.get("whitelisted", True))
               for m in rows if isinstance(m, dict) and m.get("id")}
        listing.update(at=_time.monotonic(), ids=ids)
        return ids

    def _offer(access: dict[str, bool] | None) -> list[dict[str, Any]]:
        out = []
        for k, v in MODELS.items():
            ok = None if access is None else access.get(k, False)
            note = ("" if ok is not False else
                    "Sarvam beta — this key has no access yet (Sarvam enables it on request)"
                    if v["beta"] else "Not offered to this key by Sarvam")
            out.append({"id": k, **v, "available": ok, "access_note": note})
        return out

    base = (getattr(settings, "register_base_url", "") or "").rstrip("/")

    async def _admin(request: Request) -> tuple[str, Any]:
        """(who, refusal). Front-door key, a verified identity, the Admin role, then the
        deployment's opt-in — in that order, so a non-Admin never learns whether a
        deployment runs Studio."""
        if (resp := denied(request.headers.get("X-API-Key"))) is not None:
            return "", resp
        who, err = await verified_email(request, request.headers.get("X-User-Email", ""))
        if err is not None:
            return "", err
        caller, verified = caller_context(request, who)
        if settings.internal_signing_secret:
            # Production: only the gateway's signed, route-bound context carries roles.
            roles = set(caller.roles) if verified else set()
        else:
            roles = {r.strip() for r in request.headers.get("X-User-Roles", "").split(",")}
        if "Admin" not in roles:
            return "", problem(403, "Admin only", "Studio is open to the Admin role only.")
        if not getattr(settings, "studio_enabled", False):
            return "", problem(404, "Studio is not enabled",
                               "This deployment has not turned Studio on "
                               "(WORKFLOWS_STUDIO_ENABLED).")
        return caller.email or who or "admin", None

    def _need_key() -> Any:
        if _key():
            return None
        return problem(409, "Sarvam is not configured",
                       "Set SARVAM_API_KEY (WORKFLOWS_SARVAM_API_KEY) for the orchestrator.")

    def _auth() -> dict[str, str]:
        key = _key()
        return {"Authorization": f"Bearer {key}", "api-subscription-key": key}

    def _refusal(status: int, raw: bytes) -> str:
        detail = ""
        try:
            err = (orjson.loads(raw) or {}).get("error")
            detail = str(err.get("message") or "") if isinstance(err, dict) else str(err or "")
        except (orjson.JSONDecodeError, AttributeError):
            detail = raw.decode("utf-8", "ignore")[:300]
        return f"Sarvam refused (HTTP {status})" + (f": {detail}" if detail else ".")

    async def _sarvam(request: Request, path: str, *, json: dict[str, Any] | None = None,
                      files: Any = None, data: Any = None) -> tuple[dict[str, Any], str]:
        """One language/speech call: (body, error). Errors are Sarvam's own words."""
        try:
            r = await request.app.state.http.post(
                f"{root}{path}", headers=_auth(), json=json, files=files, data=data,
                timeout=httpx.Timeout(timeout, connect=15.0))
        except httpx.HTTPError as exc:
            return {}, f"Sarvam unreachable ({type(exc).__name__})"
        if r.status_code >= 300:
            return {}, _refusal(r.status_code, r.content)
        try:
            return r.json() or {}, ""
        except ValueError:
            return {}, "Sarvam answered with something that is not JSON"

    @app.get("/v1/studio/config", tags=["Studio"],
             summary="What Studio offers on this deployment, and your usage so far")
    async def studio_config(request: Request) -> Any:
        who, refused = await _admin(request)
        if refused is not None:
            return refused
        return {"enabled": True, "sarvam_configured": bool(_key()),
                # Chats kept on the server with versions, or in this browser only.
                "chats_on_server": bool((getattr(settings, "studio_data_dir", "") or "").strip()),
                "documents": "docrag" if docrag_url else "basic",
                "models": _offer(await _access(request) if _key() else None),
                "languages": [{"code": k, "name": v} for k, v in LANGUAGES.items()],
                "mayura_languages": sorted(MAYURA_LANGUAGES),
                "transliterate_languages": sorted(TRANSLITERATE_LANGUAGES),
                "tts_languages": sorted(TTS_LANGUAGES),
                "stt_languages": {k: sorted(v) for k, v in STT_LANGUAGES.items()},
                "translate_models": TRANSLATE_MODELS, "translate_modes": TRANSLATE_MODES,
                "tts_model": TTS_MODEL, "tts_speakers": TTS_SPEAKERS,
                "stt_models": STT_MODELS,
                "limits": {"file_mb": max_bytes // (1024 * 1024), "file_chars": max_chars,
                           "cam_file_mb": int(getattr(settings, "studio_cam_max_file_mb", 45)),
                           "clip_seconds": 30},
                "usage": ledger.snapshot(who)}

    @app.get("/v1/studio/usage", tags=["Studio"],
             summary="Tokens, characters and audio Studio has spent since the last restart")
    async def studio_usage(request: Request) -> Any:
        who, refused = await _admin(request)
        if refused is not None:
            return refused
        return ledger.snapshot(who)

    async def _model_check(request: Request, model: str, effort_in: str,
                           images: bool) -> tuple[dict[str, Any] | None, str, Any]:
        """(spec, effort, refusal) for a call to ``model`` — the catalogue, Sarvam's word on
        this key's access, the efforts the model really takes, and pictures. Shared by the
        chat and by a CAM section rewritten in Studio."""
        spec = MODELS.get(model)
        if spec is None:
            return None, "", problem(422, "Unknown model",
                                     f"Studio offers {', '.join(MODELS)} — not '{model}'.")
        access = await _access(request)
        if access is not None and not access.get(model, False):
            return None, "", problem(
                409, "No access to this model yet", f"{spec['label']} is "
                + ("a Sarvam beta model, and Sarvam has not enabled it for this "
                   "API key yet — ask Sarvam support to turn it on."
                   if spec["beta"] else "not offered to this API key by Sarvam."))
        effort = effort_in.strip().lower() or spec["default_effort"]
        if effort and effort not in spec["efforts"]:
            return None, "", problem(422, "Unsupported reasoning effort",
                                     f"{spec['label']} takes "
                                     + (", ".join(spec["efforts"]) if spec["efforts"] else "none")
                                     + f" — not '{effort}'.")
        if images and not spec["images"]:
            # Only models this key can call: naming a beta model would send them nowhere.
            readers = ", ".join(v["label"] for k, v in MODELS.items() if v["images"]
                                and (access is None or access.get(k, False)))
            return None, "", problem(422, "This model does not read images",
                                     f"{spec['label']} reads text only; send pictures to "
                                     f"{readers}.")
        return spec, effort, None

    def _answer(request: Request, who: str, *, purpose: str, model: str, effort: str,
                budget: int, messages: list[dict[str, Any]],
                temperature: float | None = None, notice: str = "") -> StreamingResponse:
        """One model's answer, streamed to the screen as JSON lines (start · reasoning ·
        text · usage · notice · error · done) and counted in the ledger under ``purpose``."""
        body: dict[str, Any] = {"model": model, "messages": messages,
                                "max_tokens": budget, "stream": True,
                                "stream_options": {"include_usage": True}}
        if effort:
            body["reasoning_effort"] = effort
        if temperature is not None:
            body["temperature"] = temperature
        http = request.app.state.http

        def line(event: dict[str, Any]) -> bytes:
            return orjson.dumps(event) + b"\n"

        async def stream() -> AsyncIterator[bytes]:
            started = _time.monotonic()
            usage: dict[str, Any] | None = None
            finish = ""
            answered = False
            recorded = False
            ended = False

            def count(ok: bool, error: str = "") -> None:
                nonlocal recorded
                ledger.record(who, purpose, model, ok=ok,
                              seconds=_time.monotonic() - started,
                              usage=usage_fields(usage) if usage else None, error=error)
                recorded = True

            yield line({"type": "start", "model": model, "effort": effort,
                        "max_tokens": budget})
            if notice:
                # Said before the answer, e.g. what had to be cut to fit the model.
                yield line({"type": "notice", "message": notice})
            try:
                async with http.stream(
                        "POST", f"{root}/v2/chat/completions", headers=_auth(), json=body,
                        timeout=httpx.Timeout(timeout, connect=15.0)) as r:
                    if r.status_code >= 300:
                        msg = _refusal(r.status_code, await r.aread())
                        count(False, msg)
                        yield line({"type": "error", "message": msg})
                        return
                    if "text/event-stream" not in (r.headers.get("content-type") or ""):
                        data = orjson.loads(await r.aread() or b"{}")
                        choice = (data.get("choices") or [{}])[0]
                        reply = choice.get("message") or {}
                        if reply.get("reasoning_content"):
                            yield line({"type": "reasoning", "text": reply["reasoning_content"]})
                        if reply.get("content"):
                            answered = True
                            yield line({"type": "text", "text": reply["content"]})
                        finish = choice.get("finish_reason") or ""
                        usage = data.get("usage") or None
                    else:
                        async for raw in r.aiter_lines():
                            if not raw.startswith("data:"):
                                continue
                            chunk = raw[5:].strip()
                            if chunk == "[DONE]":
                                break
                            try:
                                event = orjson.loads(chunk)
                            except orjson.JSONDecodeError:
                                continue
                            if event.get("error"):
                                raise RuntimeError(f"Sarvam failed mid-answer: {event['error']}")
                            if event.get("usage"):
                                usage = event["usage"]
                            for choice in event.get("choices") or []:
                                delta = choice.get("delta") or {}
                                if delta.get("reasoning_content"):
                                    yield line({"type": "reasoning",
                                                "text": delta["reasoning_content"]})
                                if delta.get("content"):
                                    answered = True
                                    yield line({"type": "text", "text": delta["content"]})
                                if choice.get("finish_reason"):
                                    finish = choice["finish_reason"]
                ended = True
            except (httpx.HTTPError, RuntimeError) as exc:
                msg = (str(exc) if isinstance(exc, RuntimeError)
                       else f"Sarvam unreachable ({type(exc).__name__})")
                count(False, msg)
                yield line({"type": "error", "message": msg})
                return
            finally:
                # Stop pressed in the browser cancels the stream mid-answer: the call is
                # still counted, as stopped, so the ledger never hides a request Sarvam
                # may have billed.
                if not recorded and not ended:
                    count(False, "stopped before the answer finished")
            count(True)
            counts = usage_fields(usage) if usage else None
            yield line({"type": "usage", "reported": counts is not None, **(counts or {}),
                        "seconds": round(_time.monotonic() - started, 2), "finish": finish})
            if finish == "length" and not answered:
                yield line({"type": "error", "message": (
                    f"The model spent its whole budget ({budget} tokens) reasoning and gave "
                    "no answer — raise Max tokens or lower the reasoning effort.")})
            elif finish == "length":
                yield line({"type": "notice", "message": (
                    f"The answer stopped at the {budget}-token limit — ask it to continue, "
                    "or raise Max tokens.")})
            yield line({"type": "done", "finish": finish})

        return StreamingResponse(stream(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-cache",
                                          "X-Accel-Buffering": "no"})

    @app.post("/v1/studio/chat", tags=["Studio"],
              summary="Chat with a model on Sarvam's API — streamed as JSON lines")
    async def studio_chat(payload: ChatIn, request: Request) -> Any:
        who, refused = await _admin(request)
        if refused is not None:
            return refused
        if (missing := _need_key()) is not None:
            return missing
        spec, effort, bad = await _model_check(request, payload.model, payload.reasoning_effort,
                                               any(m.images for m in payload.messages))
        if bad is not None or spec is None:
            return bad
        if any(not u.startswith("data:image/") for m in payload.messages for u in m.images):
            return problem(422, "Images must be data URLs", "Send each image as data:image/…")
        budget = min(payload.max_tokens or spec["max_tokens"], spec["max_tokens"])
        messages: list[dict[str, Any]] = []
        if payload.system.strip():
            messages.append({"role": "system", "content": payload.system})
        for m in payload.messages:
            if m.images:
                messages.append({"role": m.role, "content": [
                    {"type": "text", "text": m.content},
                    *({"type": "image_url", "image_url": {"url": u}} for u in m.images)]})
            else:
                messages.append({"role": m.role, "content": m.content})
        return _answer(request, who, purpose=payload.purpose, model=payload.model, effort=effort,
                       budget=budget, messages=messages, temperature=payload.temperature)

    @app.get("/v1/studio/prompts", tags=["Studio"],
             summary="The prompts PRISM's CAM and IRG pipelines send, for the playground")
    async def studio_prompts(request: Request) -> Any:
        who, refused = await _admin(request)
        if refused is not None:
            return refused
        return {"cam_system": _SYSTEM, "ask_system": _ASK_SYSTEM,
                "stages": [{"id": i, "title": t, "what": w, "template": tpl}
                           for i, t, w, tpl in STAGES],
                "irg": prompt_view(irg_prompt(None), IRG_TITLE)}

    async def _prompt_text(request: Request, who: str, doc_id: str) -> tuple[str, Any]:
        """(text, refusal) of a master prompt on the Register, read AS the Admin."""
        caller, _ = caller_context(request, who)
        path = f"/v1/documents/{doc_id}/content"
        headers = (reg_headers(request, caller, who, "GET", path) if reg_headers
                   else {"X-API-Key": settings.register_api_key})
        try:
            r = await request.app.state.http.get(f"{base}{path}", headers=headers,
                                                 follow_redirects=True, timeout=60.0)
        except httpx.HTTPError as exc:
            return "", problem(502, "Register unreachable", f"Could not read the prompt: {exc}")
        if r.status_code >= 300:
            return "", problem(502 if r.status_code >= 500 else r.status_code,
                               "Register refused the prompt",
                               f"HTTP {r.status_code} reading document {doc_id}.")
        text, reason = extract_text(r.headers.get("content-type") or "", r.content)
        if reason:
            return "", problem(422, "The prompt could not be read", reason)
        return text, None

    @app.post("/v1/studio/prompts/master", tags=["Studio"],
              summary="Split a CAM master prompt into its sections, as the pipeline does")
    async def studio_master(payload: MasterPromptIn, request: Request) -> Any:
        who, refused = await _admin(request)
        if refused is not None:
            return refused
        text, title = payload.text or "", payload.title
        if payload.doc_id:
            text, bad = await _prompt_text(request, who, payload.doc_id)
            if bad is not None:
                return bad
        if not text.strip():
            return problem(422, "No prompt", "Give doc_id or the prompt's text.")
        mp = cp.parse_master_prompt(text)
        if mp is None:
            # The parser needs three or more headings; "none" would mislead an Admin
            # whose prompt has one or two, or spells an annexure "ANNEXURE A:".
            return problem(422, "No sections found",
                           "The CAM pipeline splits a master prompt at three or more "
                           "headings written 'SECTION 1:', 'ANNEXURE I:' (Roman numerals), "
                           "'APPENDIX:' or 'PROPOSAL SUMMARY', each at the start of a line. "
                           "This prompt has fewer, so the pipeline would run it as one "
                           "call, not section by section.")
        return prompt_view(mp, title or "CAM master prompt")

    async def _read_one(request: Request, name: str, ctype: str,
                        blob: bytes) -> tuple[str, str | None, dict[str, Any]]:
        """(text, unreadable-reason, info) for one file: DocRAG for PDFs, workbooks and
        images (structure, tables, Sarvam OCR for scans); the in-process reader for the
        rest, and for everything when DocRAG is down — which ``info`` then says."""
        suffix = PurePosixPath(name.lower()).suffix
        if suffix not in _DOCRAG_SUFFIXES:
            suffix = (".pdf" if is_pdf(ctype, blob) else image_suffix(ctype, blob) or suffix)
        if docrag_url and suffix in _DOCRAG_SUFFIXES:
            http = getattr(request.app.state, "docrag_http", None) or request.app.state.http
            try:
                r = await http.post(
                    f"{docrag_url}/v1/extract", files={"file": (f"studio{suffix}", blob)},
                    headers={"X-API-Key": settings.docrag_api_key,
                             "X-Tenant": request.headers.get("X-Tenant",
                                                             settings.register_tenant)},
                    timeout=float(getattr(settings, "docrag_timeout_s", 600.0)))
                failure = None if r.status_code < 300 else f"HTTP {r.status_code}"
            except httpx.HTTPError as exc:
                r, failure = None, type(exc).__name__
            if r is not None and failure is None:
                body = r.json() or {}
                text = markdown_tables(body.get("markdown") or "")
                warnings = [str(w) for w in body.get("warnings") or []]
                info: dict[str, Any] = {"via": "docrag", "pages": body.get("page_count"),
                        "doc_type": body.get("doc_type") or "",
                        "engines": body.get("extraction_engines") or [],
                        "warnings": warnings,
                        "telemetry": body.get("telemetry") or {}}
                if text.strip():
                    return text, None, info
                warn = "; ".join(warnings)
                return "", "no text could be read" + (f" ({warn})" if warn else ""), info
            text, reason = extract_text(ctype, blob)
            return text, reason, {"via": "basic",
                                  "warnings": [f"DocRAG unavailable ({failure}); "
                                               "basic reading used"]}
        text, reason = extract_text(ctype, blob)
        return text, reason, {"via": "basic", "warnings": []}

    @app.post("/v1/studio/files", tags=["Studio"],
              summary="Read an uploaded file into text for the chat (not stored)")
    async def studio_file(payload: FileIn, request: Request) -> Any:
        who, refused = await _admin(request)
        if refused is not None:
            return refused
        try:
            blob = base64.b64decode(payload.data_b64, validate=True)
        except (binascii.Error, ValueError):
            return problem(422, "Not base64", "data_b64 must be the file's bytes, base64.")
        if not blob:
            return problem(422, "Empty file", f"{payload.name} is empty (0 bytes) — nothing to read.")
        if len(blob) > max_bytes:
            return problem(413, "File too large",
                           f"{payload.name} is {len(blob) // (1024 * 1024)} MB; "
                           f"Studio reads up to {max_bytes // (1024 * 1024)} MB.")
        started = _time.monotonic()
        ctype = payload.content_type or MEMBER_CTYPE.get(
            PurePosixPath(payload.name.lower()).suffix, "")
        parts: list[tuple[str, str, bytes]] = []
        skipped: list[dict[str, str]] = []
        if is_zip(payload.name, ctype, blob):
            members, skips = unpack_zip(blob, payload.name, max_depth=STUDIO_ZIP_DEPTH)
            skipped += [{"file": s["file"], "reason": s["reason"]} for s in skips]
            parts = [(f"{payload.name} / {m.name}", m.ctype, m.data) for m in members]
        else:
            parts = [(payload.name, ctype, blob)]
        gate = asyncio.Semaphore(4)

        async def read(part: tuple[str, str, bytes]) -> tuple[str, str, str | None, dict]:
            async with gate:
                text, reason, info = await _read_one(request, part[0], part[1], part[2])
            return part[0], text, reason, info

        results = await asyncio.gather(*(read(p) for p in parts))
        texts: list[str] = []
        pages = 0
        warnings: list[str] = []
        vias: set[str] = set()
        for label, text, reason, info in results:
            vias.add(info.get("via", "basic"))
            pages += int(info.get("pages") or 0)
            warnings += [f"{label}: {w}" if len(results) > 1 else w
                         for w in info.get("warnings") or []]
            if reason is not None or not text.strip():
                skipped.append({"file": label, "reason": reason or "no text"})
                continue
            texts.append(f"## {label}\n\n{text.strip()}" if len(results) > 1 else text.strip())
        full = "\n\n".join(texts)
        truncated = len(full) > max_chars
        ledger.record(who, "document", "+".join(sorted(vias)) or "basic", ok=bool(full),
                      seconds=_time.monotonic() - started, characters=len(full), pages=pages,
                      error="" if full else "; ".join(s["reason"] for s in skipped))
        return {"name": payload.name, "bytes": len(blob), "chars": len(full),
                "text": full[:max_chars], "truncated": truncated,
                "via": sorted(vias), "pages": pages or None, "warnings": warnings,
                "skipped": skipped,
                "is_image": bool(image_suffix(ctype, blob)) and not parts[1:]}

    def _lang(code: str, *, auto: bool = False) -> str | None:
        """A refusal message for an unknown language code, else None."""
        if code in LANGUAGES or (auto and code == "auto"):
            return None
        return f"'{code}' is not one of Sarvam's languages ({', '.join(LANGUAGES)})."

    @app.post("/v1/studio/translate", tags=["Studio"], summary="Translate text (Sarvam)")
    async def studio_translate(payload: TranslateIn, request: Request) -> Any:
        who, refused = await _admin(request)
        if refused is not None:
            return refused
        if (missing := _need_key()) is not None:
            return missing
        if payload.model not in TRANSLATE_MODELS:
            return problem(422, "Unknown translation model",
                           f"Use one of {', '.join(TRANSLATE_MODELS)}.")
        mayura = payload.model == "mayura:v1"
        for bad in (_lang(payload.source_language_code, auto=mayura),
                    _lang(payload.target_language_code)):
            if bad:
                return problem(422, "Unknown language", bad)
        if mayura and not ({payload.source_language_code, payload.target_language_code}
                           - {"auto"} <= MAYURA_LANGUAGES):
            return problem(422, "Mayura does not cover this language",
                           "Mayura reads the eleven major languages; use sarvam-translate:v1.")
        started = _time.monotonic()
        out: list[str] = []
        source = payload.source_language_code
        for piece in chunks(payload.input, _CHUNK[payload.model]):
            body: dict[str, Any] = {"input": piece, "source_language_code": source,
                                    "target_language_code": payload.target_language_code,
                                    "model": payload.model}
            if mayura and payload.mode:
                body["mode"] = payload.mode
            data, err = await _sarvam(request, "/translate", json=body)
            if err:
                ledger.record(who, "translate", payload.model, ok=False,
                              seconds=_time.monotonic() - started,
                              characters=len(payload.input), error=err)
                return problem(502, "Translation failed", err)
            out.append(data.get("translated_text") or "")
            if source == "auto":
                source = data.get("source_language_code") or source
        ledger.record(who, "translate", payload.model, ok=True,
                      seconds=_time.monotonic() - started, characters=len(payload.input))
        return {"translated_text": "\n\n".join(out), "source_language_code": source,
                "pieces": len(out), "characters": len(payload.input)}

    @app.post("/v1/studio/transliterate", tags=["Studio"],
              summary="Write text in another script (Sarvam)")
    async def studio_transliterate(payload: TransliterateIn, request: Request) -> Any:
        who, refused = await _admin(request)
        if refused is not None:
            return refused
        if (missing := _need_key()) is not None:
            return missing
        for bad in (_lang(payload.source_language_code, auto=True),
                    _lang(payload.target_language_code)):
            if bad:
                return problem(422, "Unknown language", bad)
        if not ({payload.source_language_code, payload.target_language_code} - {"auto"}
                <= TRANSLITERATE_LANGUAGES):
            return problem(422, "Sarvam does not transliterate this language",
                           "Transliteration covers "
                           + ", ".join(LANGUAGES[c] for c in LANGUAGES
                                       if c in TRANSLITERATE_LANGUAGES) + " only.")
        started = _time.monotonic()
        out: list[str] = []
        for piece in chunks(payload.input, _CHUNK["transliterate"]):
            data, err = await _sarvam(request, "/transliterate", json={
                "input": piece, "source_language_code": payload.source_language_code,
                "target_language_code": payload.target_language_code})
            if err:
                ledger.record(who, "transliterate", "transliterate", ok=False,
                              seconds=_time.monotonic() - started,
                              characters=len(payload.input), error=err)
                return problem(502, "Transliteration failed", err)
            out.append(data.get("transliterated_text") or "")
        ledger.record(who, "transliterate", "transliterate", ok=True,
                      seconds=_time.monotonic() - started, characters=len(payload.input))
        return {"transliterated_text": "\n\n".join(out), "characters": len(payload.input)}

    @app.post("/v1/studio/detect-language", tags=["Studio"],
              summary="Which language and script a text is in (Sarvam)")
    async def studio_detect(payload: DetectIn, request: Request) -> Any:
        who, refused = await _admin(request)
        if refused is not None:
            return refused
        if (missing := _need_key()) is not None:
            return missing
        sample = payload.input[:1000]
        started = _time.monotonic()
        data, err = await _sarvam(request, "/text-lid", json={"input": sample})
        ledger.record(who, "detect-language", "text-lid", ok=not err,
                      seconds=_time.monotonic() - started, characters=len(sample), error=err)
        if err:
            return problem(502, "Language detection failed", err)
        code = data.get("language_code") or ""
        return {"language_code": code, "language": LANGUAGES.get(code, code),
                "script_code": data.get("script_code") or "",
                "read_characters": len(sample),
                "note": ("only the first 1,000 characters were read"
                         if len(payload.input) > 1000 else "")}

    @app.post("/v1/studio/speak", tags=["Studio"], summary="Text to speech (Sarvam Bulbul)")
    async def studio_speak(payload: SpeakIn, request: Request) -> Any:
        who, refused = await _admin(request)
        if refused is not None:
            return refused
        if (missing := _need_key()) is not None:
            return missing
        if (bad := _lang(payload.target_language_code)):
            return problem(422, "Unknown language", bad)
        if payload.speaker and payload.speaker not in TTS_SPEAKERS:
            return problem(422, "Unknown voice", f"Choose one of {', '.join(TTS_SPEAKERS)}.")
        started = _time.monotonic()
        audios: list[str] = []
        for piece in chunks(payload.text, _CHUNK["tts"]):
            body: dict[str, Any] = {"text": piece, "model": TTS_MODEL, "pace": payload.pace,
                                    "target_language_code": payload.target_language_code}
            if payload.speaker:
                body["speaker"] = payload.speaker
            data, err = await _sarvam(request, "/text-to-speech", json=body)
            if err:
                ledger.record(who, "speak", TTS_MODEL, ok=False,
                              seconds=_time.monotonic() - started,
                              characters=len(payload.text), error=err)
                return problem(502, "Speech failed", err)
            audios += list(data.get("audios") or [])
        seconds_out = sum((wav_seconds(base64.b64decode(a)) or 0.0) for a in audios)
        ledger.record(who, "speak", TTS_MODEL, ok=True, seconds=_time.monotonic() - started,
                      characters=len(payload.text), audio_seconds=seconds_out)
        return {"audios": audios, "format": "wav", "characters": len(payload.text),
                "audio_seconds": round(seconds_out, 2), "model": TTS_MODEL,
                "speaker": payload.speaker or "default"}

    @app.post("/v1/studio/transcribe", tags=["Studio"],
              summary="Speech to text, or speech to English (Sarvam Saarika / Saaras)")
    async def studio_transcribe(payload: TranscribeIn, request: Request) -> Any:
        who, refused = await _admin(request)
        if refused is not None:
            return refused
        if (missing := _need_key()) is not None:
            return missing
        model = payload.model or STT_MODELS[payload.mode][0]
        if model not in STT_MODELS[payload.mode]:
            return problem(422, "Unknown speech model",
                           f"For {payload.mode} use one of {', '.join(STT_MODELS[payload.mode])}.")
        if payload.language_code != "unknown" and (bad := _lang(payload.language_code)):
            return problem(422, "Unknown language", bad)
        hears = STT_LANGUAGES.get(model)
        if (payload.mode == "transcribe" and payload.language_code != "unknown"
                and hears is not None and payload.language_code not in hears):
            wider = [m for m, langs in STT_LANGUAGES.items() if payload.language_code in langs]
            return problem(422, "This speech model does not hear that language",
                           f"{model} does not take {LANGUAGES[payload.language_code]}"
                           + (f" — use {', '.join(wider)}." if wider else "."))
        path = "/speech-to-text" if payload.mode == "transcribe" else "/speech-to-text-translate"
        started = _time.monotonic()
        texts: list[str] = []
        heard = ""
        audio = 0.0
        for n, clip in enumerate(payload.clips_b64, start=1):
            try:
                blob = base64.b64decode(clip, validate=True)
            except (binascii.Error, ValueError):
                return problem(422, "Not base64", f"Clip {n} is not base64 audio.")
            audio += wav_seconds(blob) or 0.0
            form = {"model": model}
            if payload.mode == "transcribe":
                form["language_code"] = payload.language_code
            data, err = await _sarvam(request, path, files={
                "file": (f"clip{n}.wav", blob, "audio/wav")}, data=form)
            if err:
                ledger.record(who, payload.mode, model, ok=False,
                              seconds=_time.monotonic() - started, audio_seconds=audio,
                              error=f"clip {n}: {err}")
                return problem(502, "Speech recognition failed",
                               f"Clip {n} of {len(payload.clips_b64)}: {err}")
            texts.append((data.get("transcript") or "").strip())
            heard = heard or data.get("language_code") or ""
        ledger.record(who, payload.mode, model, ok=True, seconds=_time.monotonic() - started,
                      audio_seconds=audio)
        return {"transcript": " ".join(t for t in texts if t), "language_code": heard,
                "language": LANGUAGES.get(heard, heard), "clips": len(texts),
                "audio_seconds": round(audio, 2), "model": model}

    from app.studio_store import mount_studio_store
    app.state.studio_store = mount_studio_store(app, settings, admin=_admin, problem=problem)

    from app.studio_cam import mount_studio_cam
    app.state.studio_cam = mount_studio_cam(
        app, settings, admin=_admin, read_one=_read_one, ledger=ledger, problem=problem,
        prompt_text=_prompt_text, model_check=_model_check, answer=_answer,
        need_key=_need_key)
    return ledger
