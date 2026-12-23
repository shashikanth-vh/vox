"""Studio → CAM: one zip of a borrower's papers in, a CAM written by the credit team's rules out.

An Admin drops a zip (zips inside it are opened too, several levels down) or a few files;
every document is read the way the CAM workbench reads a deal's files (DocRAG: structure,
tables, Sarvam OCR for scans), and the CAM's own staged pipeline (``draft_staged``) writes
the memo from them with a master prompt from the Register — fact sheets per document, a
locked financial dataset, then section by section, checked and repaired. The engine is the
deployment's CAM engine (``WORKFLOWS_CAM_ENGINE``), so a Studio CAM is what the workbench
would write from the same papers.

Rules this module keeps (Studio's):

* **Admin only, opt-in** — every route goes through Studio's own gate.
* **Nothing is filed.** The dropped files and the text read from them live in this
  process's memory only, per Admin, for a few hours. A written CAM is kept for its Admin
  on the server with VERSIONS (Studio's data folder, as chats are) — every accepted
  section rewrite is a version — together with what it was written from, so it can be
  reopened and reworked after a restart. Nothing goes to the Data Register; the Admin
  downloads the draft as Word. The fact-sheet cache is in memory, never on disk.
* **Every section can be reworked, by any Studio model.** The Admin writes what to
  change; one model, or several side by side, rewrite that one part with the credit
  team's rules, the section's own instruction, the locked dataset, the reviewed
  documents and the rest of the CAM in front of them. The Admin picks the version to
  keep; what was there before stays in the CAM's history.
* **Never silent.** Every file is listed as read or not read, with the reason: a
  password-protected member, a zip nested past the depth, a scan with no text, a file
  that is the same bytes as another (read once).
* **The Admin sees and decides what the CAM is written from.** Before generating, every
  document's text can be read (as Markdown, page by page), edited, or left out; the draft
  uses exactly that — the edited text, and only the documents left in. What was read is
  kept beside an edit, so "reset" brings it back.
* **The prompt is the credit team's.** Only a sectioned master prompt is taken (the
  pipeline needs its SECTION / ANNEXURE headings); the deal facts the workbench reads from
  the Register are absent here, and the pipeline is told so rather than left to guess.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import datetime as _dt
import hashlib
import re
import time as _time
import uuid
from pathlib import PurePosixPath
from types import SimpleNamespace
from typing import Any

from fastapi import Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.archive import MEMBER_CTYPE, is_zip, unpack_zip
from app.cam import _SYSTEM, build_critic, build_engine
from app.cam_pipeline import (
    DigestCache,
    SourceDoc,
    draft_staged,
    failure_text,
    parse_master_prompt,
    section_task,
)
from app.cam_telemetry import UsageMeter, current_stage, metered, stage
from app.docx_out import markdown_to_docx
from evam_backend_core.logging import get_logger

log = get_logger("studio.cam")


def orjson_dumps(value: Any) -> bytes:
    """Stable bytes for a call's inputs (the key that shares one groundwork call)."""
    import json
    return json.dumps(value, sort_keys=True, default=str, ensure_ascii=False).encode()


def _dt_now() -> str:
    return _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds")

# How deep zips inside zips are opened. The archive's file-count and size budget spans
# every level, so depth buys no more than those bounds.
ZIP_DEPTH = 5
# Packs and drafts are kept this long, and this many per Admin (oldest dropped first).
KEEP_S = 6 * 3600
PACKS_PER_ADMIN = 4
JOBS_PER_ADMIN = 10
# One document's text: past this it is cut, and the screen says so.
DOC_CHARS = 1_500_000

NO_DEAL = ("No deal record: this CAM is drafted in PRISM Studio from the uploaded "
           "documents only. The Data Register's deal facts (facility, terms, pipeline "
           "stage) are not available — take them from the documents, and where they are "
           "not there, say so rather than assume them.")
NO_PUBLIC = ("PRISM's public-source checks were not run for this Studio draft — say in "
             "the relevant sections that public checks are pending.")


class PackFileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=300)
    content_type: str = Field(default="", max_length=200)
    data_b64: str = Field(default="", max_length=64_000_000)


class CamDraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # The credit team's master prompt: a cam_prompt template on the Register (read as the
    # Admin), or its text as pasted or uploaded.
    prompt_doc_id: str | None = Field(default=None, max_length=64)
    prompt_text: str | None = Field(default=None, max_length=400_000)
    instruction: str = Field(default="", max_length=20_000)
    # "v1" | "v2"; empty = the deployment's WORKFLOWS_CAM_HARNESS.
    harness: str | None = Field(default=None, pattern=r"^v[12]$")
    title: str = Field(default="", max_length=200)
    # Which Studio models write the CAM: empty = the deployment's CAM engine; one = that
    # model; several = each writes its own full CAM, to compare side by side.
    models: list[str] = Field(default_factory=list, max_length=7)
    # One effort for all; each model uses it where it offers it, else its own default.
    reasoning_effort: str = Field(default="", max_length=10)
    # With models picked: the groundwork (a fact sheet per document, the locked dataset,
    # public checks) is done ONCE by the deployment's CAM engine and every model writes
    # from the same facts — cheaper, and a fair comparison. False = each model does it all.
    shared_groundwork: bool = True


class DocEditIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # The document's text as the Admin wants the CAM to read it (Markdown, with its
    # "[page N]" markers); None = unchanged.
    text: str | None = Field(default=None, max_length=DOC_CHARS)
    # Leave the document out of the CAM (True) or put it back (False); None = unchanged.
    excluded: bool | None = None
    # Back to the text as it was read.
    reset: bool = False


class RewriteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=80)
    reasoning_effort: str = Field(default="", max_length=10)
    # What the Admin wants changed in this part ("cite the sanction letter", "shorter").
    suggestion: str = Field(default="", max_length=20_000)
    max_tokens: int | None = Field(default=None, ge=256, le=64_000)


class SectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # The part's new text (it keeps its heading), and how it came about — for the history.
    text: str = Field(min_length=1, max_length=400_000)
    model: str = Field(default="", max_length=80)
    suggestion: str = Field(default="", max_length=20_000)


class RestoreIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)


class DocxIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    markdown: str = Field(min_length=1, max_length=4_000_000)
    title: str = Field(default="", max_length=200)


_PART = re.compile(r"^## (?!#)", re.M)
# The pipeline's groundwork steps (cam_telemetry stage labels): what the CAM is written
# FROM. Everything else — planning, sections, review, repair, the title — is the writing.
GROUNDWORK = frozenset({"digest", "dataset", "dataset_fix", "public_checks"})
# A full CAM's calls carry up to the pipeline's call budget (360k characters by default);
# a model with less context than this cannot write one, and is not offered for it.
MIN_CAM_CONTEXT = 100_000


def cam_budgets(settings: Any, context_tokens: int, out_tokens: int) -> dict[str, int]:
    """The pipeline's per-call character budgets, cut to what ``context_tokens`` holds
    (at ~3 characters a token, leaving room for the answer and the prompt's own text)."""
    room = max(30_000, (context_tokens - out_tokens - 8_000) * 3)
    call = min(int(getattr(settings, "cam_call_budget_chars", 360_000)), room)
    return {"call_budget": call,
            "digest_part_chars": min(int(getattr(settings, "cam_digest_part_chars", 90_000)),
                                     call // 2),
            "sub_sheet_chars": min(int(getattr(settings, "cam_sub_sheet_chars", 60_000)),
                                   call // 3)}


def split_parts(md: str) -> list[dict[str, str]]:
    """A CAM as its parts: what comes before the first '## ' heading (the title), then
    one part per '## ' heading — the unit a section is written, and rewritten, in."""
    marks = [m.start() for m in _PART.finditer(md)]
    if not marks:
        return [{"heading": "", "text": md.strip()}] if md.strip() else []
    out = [{"heading": "", "text": md[:marks[0]].strip()}] if md[:marks[0]].strip() else []
    for i, at in enumerate(marks):
        block = md[at:marks[i + 1] if i + 1 < len(marks) else len(md)].strip()
        out.append({"heading": block.splitlines()[0][3:].strip(), "text": block})
    return out


def join_parts(parts: list[dict[str, str]]) -> str:
    return "\n\n".join(p["text"].strip() for p in parts if p["text"].strip()) + "\n"


def fit_part(text: str, heading: str) -> str:
    """A rewritten part made to sit where the old one was: it opens with the part's own
    heading, and any further '## ' heading the model wrote becomes '###' — so the CAM keeps
    the same parts, in the same order, whatever a model returns."""
    body = text.strip()
    # Drop a code fence a model may wrap its answer in.
    fence = re.match(r"^```[a-zA-Z]*\n(.*)\n```$", body, re.S)
    if fence:
        body = fence.group(1).strip()
    lines = body.splitlines()
    if heading and (not lines or not lines[0].startswith("## ")):
        lines = [f"## {heading}", "", *lines]
    elif heading:
        lines[0] = f"## {heading}"
    return "\n".join(lines[:1] + [("#" + ln) if ln.startswith("## ") else ln
                                    for ln in lines[1:]]).strip()


def mount_studio_cam(app: Any, settings: Any, *, admin: Any, read_one: Any, ledger: Any,
                     problem: Any, prompt_text: Any, model_check: Any = None,
                     answer: Any = None, need_key: Any = None) -> dict[str, Any]:
    """Register the Studio CAM routes. ``admin`` is Studio's gate, ``read_one`` its
    document reader, ``prompt_text`` reads a master prompt on the Register as the Admin;
    ``model_check`` / ``answer`` are Studio's model gate and streamed answer, used to
    rewrite one part. Returns the in-memory state so tests can look at it."""
    from app.studio import MODELS, rules_system
    from app.studio_store import ChatStore

    max_bytes = int(getattr(settings, "studio_cam_max_file_mb", 45)) * 1024 * 1024
    digests = DigestCache()          # memory only: Studio keeps nothing on disk
    packs: dict[str, dict[str, Any]] = {}
    jobs: dict[str, dict[str, Any]] = {}
    # The CAM's own engines, read through ``state`` so a test can put its own in.
    data_dir = (getattr(settings, "studio_data_dir", "") or "").strip()
    # Written CAMs and their versions, beside the chats (None: memory only, as before).
    saved: ChatStore | None = (
        ChatStore(f"{data_dir}/cam", keep=int(getattr(settings, "studio_chat_versions", 50)))
        if data_dir else None)
    def engine_for(model: str, effort: str) -> Any:
        """The CAM engine on one Studio model (Sarvam's API, the deployment's key)."""
        spec = MODELS[model]
        engine = build_engine(settings.model_copy(update={
            "cam_engine": f"sarvam:{model}", "sarvam_reasoning_effort": effort,
            "sarvam_max_tokens": min(int(getattr(settings, "sarvam_max_tokens", 8192)),
                                     int(spec["max_tokens"]))}))
        # An answer that is all reasoning is asked again at "low" — also when the model
        # runs at its own default, if it takes "low".
        if "low" in spec["efforts"] and hasattr(engine, "fallback_effort"):
            engine.fallback_effort = "low"
        return engine

    state: dict[str, Any] = {"packs": packs, "jobs": jobs, "engine": build_engine(settings),
                             "critic": build_critic(settings), "saved": saved,
                             "engine_for": engine_for}
    tasks: set[asyncio.Task[Any]] = set()

    def _sweep(table: dict[str, dict[str, Any]], who: str, keep: int) -> None:
        now = _time.time()
        for k in [k for k, v in table.items() if now - v["created"] > KEEP_S]:
            table.pop(k, None)
        mine = sorted((v for v in table.values() if v["_who"] == who),
                      key=lambda v: v["created"])
        for old in mine[:-keep] if len(mine) >= keep else []:
            table.pop(old["id"], None)

    def _spawn(coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return task

    def _pack_view(p: dict[str, Any]) -> dict[str, Any]:
        return {"id": p["id"], "status": p["status"], "stage": p["stage"],
                "done": p["done"], "total": p["total"], "files": p["files"],
                "created": p["created"], "error": p.get("error", ""),
                "documents": [{**{k: v for k, v in d.items()
                                  if k not in ("text", "hash", "_original")},
                               "edited": "_original" in d,
                               "excluded": bool(d.get("excluded"))} for d in p["docs"]],
                "skipped": p["skipped"],
                "included": sum(1 for d in p["docs"] if not d.get("excluded")),
                "edited": sum(1 for d in p["docs"] if "_original" in d),
                "chars": sum(len(d["text"]) for d in p["docs"] if not d.get("excluded")),
                "pages": sum(int(d.get("pages") or 0) for d in p["docs"]
                             if not d.get("excluded"))}

    def _job_view(j: dict[str, Any]) -> dict[str, Any]:
        view = {k: v for k, v in j.items() if not k.startswith("_")}
        meter = j.get("_meter")
        if meter is not None and j.get("status") == "running":
            view["usage"] = meter.summary()
            view["now"] = _time.time()
        if j.get("_ground"):
            view["groundwork"] = {"engine": j["_ground"]["engine"].name,
                                  "usage": j["_ground"]["meter"].summary()["llm"]}
        return view

    def _decode(payload: PackFileIn) -> tuple[bytes | None, Any]:
        try:
            blob = base64.b64decode(payload.data_b64, validate=True)
        except (binascii.Error, ValueError):
            return None, problem(422, "Not base64", "data_b64 must be the file's bytes, base64.")
        if not blob:
            return None, problem(422, "Empty file", f"{payload.name} is empty (0 bytes).")
        if len(blob) > max_bytes:
            return None, problem(413, "File too large",
                                 f"{payload.name} is {len(blob) // (1024 * 1024)} MB; one upload "
                                 f"takes up to {max_bytes // (1024 * 1024)} MB — split the folder "
                                 "into several zips and add them to the same pack.")
        return blob, None

    async def _read_into(pack: dict[str, Any], ctx: Any, name: str, ctype: str,
                         blob: bytes) -> None:
        """Unpack one upload (deeply) and read every file in it into the pack."""
        started = _time.monotonic()
        ctype = ctype or MEMBER_CTYPE.get(PurePosixPath(name.lower()).suffix, "")
        if is_zip(name, ctype, blob):
            members, skips = unpack_zip(blob, name, max_depth=ZIP_DEPTH)
            parts = [(f"{name} / {m.name}", m.ctype, m.data) for m in members]
            pack["skipped"] += [{"file": s["file"], "reason": s["reason"]} for s in skips]
            if not members and not skips:
                pack["skipped"].append({"file": name, "reason": "the zip holds no files"})
        else:
            parts = [(name, ctype, blob)]
        # A file that is the same bytes as one already in the pack is read once.
        seen = {d["hash"]: d["name"] for d in pack["docs"]}
        fresh: list[tuple[str, str, bytes, str]] = []
        for label, ct, data in parts:
            h = hashlib.sha256(data).hexdigest()
            if h in seen:
                pack["skipped"].append({"file": label,
                                        "reason": f"the same file as {seen[h]} — read once"})
                continue
            seen[h] = label
            fresh.append((label, ct, data, h))
        pack["total"] += len(fresh)
        gate = asyncio.Semaphore(4)

        async def one(label: str, ct: str, data: bytes, h: str) -> None:
            async with gate:
                text, reason, info = await read_one(ctx, label, ct, data)
            pack["done"] += 1
            if reason is not None or not text.strip():
                pack["skipped"].append({"file": label, "reason": reason or "no text"})
                return
            warnings = [str(w) for w in info.get("warnings") or []]
            if len(text) > DOC_CHARS:
                warnings.append(f"only the first {DOC_CHARS:,} characters were used")
                text = text[:DOC_CHARS]
            pack["docs"].append({"key": f"d{len(pack['docs']) + 1}", "name": label,
                                 "text": text, "hash": h, "chars": len(text),
                                 "pages": info.get("pages"), "via": info.get("via", "basic"),
                                 "doc_type": info.get("doc_type") or "",
                                 "warnings": warnings})

        await asyncio.gather(*(one(*f) for f in fresh))
        # Listed in the zip's own order, not the order the reads finished in.
        order = {label: n for n, (label, *_r) in enumerate(fresh)}
        pack["docs"].sort(key=lambda d: (order.get(d["name"], len(order)), d["name"]))
        chars = sum(len(d["text"]) for d in pack["docs"])
        ledger.record(pack["_who"], "document", "cam pack", ok=bool(pack["docs"]),
                      seconds=_time.monotonic() - started, characters=chars,
                      pages=sum(int(d.get("pages") or 0) for d in pack["docs"]),
                      error="" if pack["docs"] else "no document could be read")

    async def _read_task(pack: dict[str, Any], ctx: Any, name: str, ctype: str,
                         blob: bytes) -> None:
        pack["readers"] += 1
        pack.update(status="reading", stage=f"Reading {name}")
        try:
            await _read_into(pack, ctx, name, ctype, blob)
        except Exception as exc:  # noqa: BLE001 — the pack reports it
            log.warning("studio_cam_read_failed", extra={"pack": pack["id"], "error": str(exc)})
            pack["skipped"].append({"file": name, "reason": f"could not be read ({exc})"})
        finally:
            pack["readers"] -= 1
            if not pack["readers"]:
                pack.update(status="ready" if pack["docs"] else "failed",
                            stage="Ready" if pack["docs"] else "Nothing could be read",
                            error="" if pack["docs"] else
                            "None of the files could be read — see the reasons listed.")

    def _ctx(request: Request) -> Any:
        # The reads outlive the request: carry what they need, not the request itself.
        return SimpleNamespace(headers=dict(request.headers), app=request.app)

    def _mine(table: dict[str, dict[str, Any]], key: str, who: str) -> dict[str, Any] | None:
        row = table.get(key)
        return row if row is not None and row["_who"] == who else None

    @app.post("/v1/studio/cam/packs", status_code=201, tags=["Studio"],
              summary="Start a pack: one zip (opened deeply) or file, read for a Studio CAM")
    async def pack_new(payload: PackFileIn, request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        blob, bad = _decode(payload)
        if bad is not None or blob is None:
            return bad
        _sweep(packs, who, PACKS_PER_ADMIN)
        pid = uuid.uuid4().hex[:16]
        pack = {"id": pid, "_who": who, "created": _time.time(), "status": "reading",
                "stage": "Starting", "done": 0, "total": 0, "readers": 0,
                "files": [payload.name], "docs": [], "skipped": []}
        packs[pid] = pack
        _spawn(_read_task(pack, _ctx(request), payload.name, payload.content_type, blob))
        return _pack_view(pack)

    @app.post("/v1/studio/cam/packs/{pack_id}/files", tags=["Studio"],
              summary="Add another zip or file to a pack")
    async def pack_add(pack_id: str, payload: PackFileIn, request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        pack = _mine(packs, pack_id, who)
        if pack is None:
            return problem(404, "No such pack", "It may have expired or the server restarted "
                           "— drop the files again.")
        blob, bad = _decode(payload)
        if bad is not None or blob is None:
            return bad
        pack["files"].append(payload.name)
        pack["status"] = "reading"
        _spawn(_read_task(pack, _ctx(request), payload.name, payload.content_type, blob))
        return _pack_view(pack)

    @app.get("/v1/studio/cam/packs/{pack_id}", tags=["Studio"],
             summary="A pack's documents: read, not read (with why), and progress")
    async def pack_get(pack_id: str, request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        pack = _mine(packs, pack_id, who)
        if pack is None:
            return problem(404, "No such pack", "It may have expired or the server restarted "
                           "— drop the files again.")
        return _pack_view(pack)

    @app.delete("/v1/studio/cam/packs/{pack_id}", tags=["Studio"],
                summary="Forget a pack and the text read from it")
    async def pack_drop(pack_id: str, request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        gone = _mine(packs, pack_id, who) is not None
        if gone:
            packs.pop(pack_id, None)
        return {"deleted": gone}

    async def _draft_task(job: dict[str, Any], pack: dict[str, Any], master: Any) -> None:
        # The model the Admin picked for this CAM, else the deployment's CAM engine.
        engine, critic = job.get("_engine") or state["engine"], state["critic"]
        ground: dict[str, Any] | None = job.get("_ground")
        # The engine whose work the cache and the effort rules are keyed on: the shared
        # groundwork's, when there is one.
        base = ground["engine"] if ground else engine

        async def generate(sys: str, turns: Any, **kw: Any) -> str:
            name = current_stage()
            if ground is None or name not in GROUNDWORK:
                return await engine.generate(app.state.http, sys, turns, **kw)
            # Groundwork: one call however many models ask for it at once, counted on
            # the comparison's own meter (not on whichever model asked first).
            key = hashlib.sha256(orjson_dumps([name, sys, turns, kw])).hexdigest()
            fut = ground["calls"].get(key)
            if fut is None or (fut.done() and (fut.cancelled() or fut.exception())):
                async def run() -> str:
                    with metered(ground["meter"]), stage(name):
                        return str(await ground["engine"].generate(app.state.http, sys, turns,
                                                                   **kw))
                fut = asyncio.ensure_future(run())
                ground["calls"][key] = fut
            return str(await asyncio.shield(fut))

        budgets = job.get("_budgets") or {
            "call_budget": int(getattr(settings, "cam_call_budget_chars", 360_000)),
            "sub_sheet_chars": int(getattr(settings, "cam_sub_sheet_chars", 60_000)),
            "digest_part_chars": int(getattr(settings, "cam_digest_part_chars", 90_000))}
        meter = UsageMeter()
        started = _time.monotonic()

        def progress(stage_: str, done: int, total: int) -> None:
            job.update(stage=stage_, done=done, total=total, usage=meter.summary(),
                       stage_at=_time.time())

        # Read live by the job view: a step can take many minutes of model calls (a long
        # dataset continued past the output cap), and the screen must show them.
        job["_meter"] = meter

        # Exactly what the Admin reviewed: the documents left in, with their edits.
        docs = [SourceDoc(d["key"], d["name"], d["text"], d.get("doc_type") or "",
                          d.get("pages")) for d in pack["docs"] if not d.get("excluded")]
        reasoning = "reasoning_effort" in (getattr(base, "extra_body", None) or {})
        try:
            with metered(meter):
                result = await draft_staged(
                    generate=generate,
                    system=_SYSTEM, prompt=master, docs=docs,
                    analyst_notes=(f"Analyst's instruction for this draft: {job['_instruction']}"
                                   if job["_instruction"] else ""),
                    cache=digests, model_id=base.name, progress=progress,
                    concurrency=int(getattr(settings, "cam_pipeline_concurrency", 4)),
                    call_budget=budgets["call_budget"],
                    sub_sheet_chars=budgets["sub_sheet_chars"],
                    digest_part_chars=budgets["digest_part_chars"],
                    deal_context=NO_DEAL, public_context=NO_PUBLIC, retry_delay_s=10.0,
                    harness=job["harness"],
                    critic=((lambda sys, t, **kw: critic.generate(app.state.http, sys, t, **kw))
                            if critic is not None else None),
                    rubric_path=getattr(settings, "cam_rubric_path", ""),
                    whole_review=bool(getattr(settings, "cam_whole_review", False)),
                    digest_effort=((getattr(settings, "cam_digest_reasoning_effort", "") or None)
                                   if reasoning else None),
                    repair_effort=((getattr(settings, "cam_repair_reasoning_effort", "") or None)
                                   if reasoning else None))
            job.update(stage="Saving", draft_md=result.draft_md,
                       workpaper_md=result.workpaper_md, calls=result.calls, qa=result.qa,
                       notes=result.notes, findings=result.findings, reviews=result.reviews,
                       changes=[],
                       # What a section rewrite needs: the rules, and what it was written from.
                       _master_text=job["_master_text"],
                       _docs=[{"name": d.name, "text": d.text} for d in docs])
            await _keep(job, f"written by {engine.name} from {len(docs)} documents",
                        sources=True)
            # Done only once it is saved: the screen then always has its version.
            job.update(status="done", stage="Done")
        except asyncio.CancelledError:
            # Stop pressed: every call in flight is cancelled with it. The pipeline returns
            # the CAM only at its end, so nothing partial is kept — and the screen says so.
            log.info("studio_cam_draft_stopped", extra={"job": job["id"],
                                                        "stage": job.get("stage")})
            job.update(status="stopped", error=(
                f"Stopped by you at \"{job.get('stage') or 'the start'}\" — nothing was "
                "kept; the tokens already spent are counted below."))
        except Exception as exc:  # noqa: BLE001 — the job reports it, in its own words
            log.exception("studio_cam_draft_failed", extra={
                "job": job["id"], "stage": job.get("stage"), "error": repr(exc)})
            job.update(status="failed", error=failure_text(exc, str(job.get("stage") or "")))
        finally:
            u = meter.summary()
            job.update(usage=u, finished=_time.time())
            llm = u["llm"]
            tin, tout = int(llm.get("input_tokens") or 0), int(llm.get("output_tokens") or 0)
            if ground is not None and not ground["recorded"] and not any(
                    jobs.get(i, {}).get("status") == "running" for i in ground["jobs"]):
                ground["recorded"] = True
                g = ground["meter"].summary()["llm"]
                gin, gout = int(g.get("input_tokens") or 0), int(g.get("output_tokens") or 0)
                ledger.record(job["_who"], "cam groundwork", ground["engine"].name,
                              ok=True, seconds=float(g.get("seconds") or 0),
                              usage={"prompt_tokens": gin, "completion_tokens": gout,
                                     "total_tokens": gin + gout})
            ledger.record(job["_who"], "cam", engine.name, ok=job["status"] == "done",
                          seconds=_time.monotonic() - started,
                          usage={"prompt_tokens": tin, "completion_tokens": tout,
                                 "total_tokens": tin + tout},
                          characters=sum(len(d.text) for d in docs),
                          error=job.get("error", ""))

    async def _keep(job: dict[str, Any], reason: str, *, sources: bool = False) -> None:
        """Save the CAM as a new version (and, the first time, what it was written from).
        A failure to save is said on the CAM, never swallowed."""
        if saved is None:
            return
        snap = {"id": job["id"], "title": job.get("title") or "CAM",
                "updated": _dt_now(), "turns": [], "draft_md": job.get("draft_md", ""),
                "workpaper_md": job.get("workpaper_md", ""), "changes": job.get("changes", []),
                "engine": job.get("engine", ""), "harness": job.get("harness", ""),
                "model_label": job.get("model_label", ""), "group": job.get("group", ""),
                "documents": job.get("documents", 0), "left_out": job.get("left_out", 0),
                "edited": job.get("edited", 0), "notes": job.get("notes", []),
                "usage": job.get("usage", {})}
        try:
            if sources:
                await saved.put_extra(job["_who"], job["id"], "sources", {
                    "master_text": job.get("_master_text", ""), "docs": job.get("_docs", [])})
            r = await saved.save(job["_who"], job["id"], snap, reason)
            job.update(version=r["version"], versions=r["versions"], save_error="")
        except OSError as exc:
            log.warning("studio_cam_save_failed", extra={"job": job["id"], "error": str(exc)})
            job["save_error"] = f"This CAM could not be saved on the server ({exc})."

    async def _job(who: str, jid: str) -> dict[str, Any] | None:
        """The CAM by id: in memory, or reopened from the server after a restart."""
        job = _mine(jobs, jid, who)
        if job is not None or saved is None or not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", jid):
            return job
        row = await saved.get(who, jid)
        if row is None:
            return None
        snap = row["conversation"]
        src = await saved.get_extra(who, jid, "sources") or {}
        job = {**{k: v for k, v in snap.items() if k not in ("turns", "updated")},
               "_who": who, "created": _time.time(), "status": "done", "stage": "Done",
               "done": 0, "total": 0, "version": row["version"],
               "_master_text": src.get("master_text", ""), "_docs": src.get("docs", []),
               "_instruction": ""}
        jobs[jid] = job
        return job

    def _doc_view(d: dict[str, Any]) -> dict[str, Any]:
        return {**{k: v for k, v in d.items() if k not in ("hash", "_original")},
                "edited": "_original" in d, "excluded": bool(d.get("excluded"))}

    @app.get("/v1/studio/cam/packs/{pack_id}/documents/{key}", tags=["Studio"],
             summary="One document's text, as the CAM will read it")
    async def doc_get(pack_id: str, key: str, request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        pack = _mine(packs, pack_id, who)
        doc = next((d for d in pack["docs"] if d["key"] == key), None) if pack else None
        if doc is None:
            return problem(404, "No such document", "It may have expired or the server "
                           "restarted — drop the files again.")
        return _doc_view(doc)

    @app.put("/v1/studio/cam/packs/{pack_id}/documents/{key}", tags=["Studio"],
             summary="Edit a document's text, leave it out, put it back, or reset it")
    async def doc_edit(pack_id: str, key: str, payload: DocEditIn, request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        pack = _mine(packs, pack_id, who)
        doc = next((d for d in pack["docs"] if d["key"] == key), None) if pack else None
        if doc is None:
            return problem(404, "No such document", "It may have expired or the server "
                           "restarted — drop the files again.")
        if payload.reset and "_original" in doc:
            doc["text"] = doc.pop("_original")
        if payload.text is not None:
            if not payload.text.strip():
                return problem(422, "Nothing left of the document",
                               "To drop the whole document, leave it out instead.")
            if payload.text != doc["text"]:
                doc.setdefault("_original", doc["text"])
                doc["text"] = payload.text
            if doc.get("_original") == doc["text"]:
                doc.pop("_original")        # edited back to what was read
        if payload.excluded is not None:
            doc["excluded"] = payload.excluded
        doc["chars"] = len(doc["text"])
        log.info("studio_cam_doc_edit", extra={"pack": pack_id, "doc": key,
                 "edited": "_original" in doc, "excluded": bool(doc.get("excluded")),
                 "chars": doc["chars"]})
        return _doc_view(doc)

    @app.post("/v1/studio/cam/packs/{pack_id}/draft", status_code=202, tags=["Studio"],
              summary="Write a CAM from a pack with the credit team's master prompt (a job)")
    async def pack_draft(pack_id: str, payload: CamDraftIn, request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        pack = _mine(packs, pack_id, who)
        if pack is None:
            return problem(404, "No such pack", "It may have expired or the server restarted "
                           "— drop the files again.")
        if pack["status"] == "reading":
            return problem(409, "Still reading", "Wait until every file has been read.")
        if not pack["docs"]:
            return problem(422, "Nothing to draft from",
                           "None of the files in this pack could be read.")
        if all(d.get("excluded") for d in pack["docs"]):
            return problem(422, "Every document is left out",
                           "Put at least one document back in before writing the CAM.")
        text = payload.prompt_text or ""
        if payload.prompt_doc_id:
            text, bad = await prompt_text(request, who, payload.prompt_doc_id)
            if bad is not None:
                return bad
        if not text.strip():
            return problem(422, "No master prompt",
                           "Choose the credit team's master prompt, or upload one.")
        master = parse_master_prompt(text)
        if master is None:
            return problem(422, "Not a sectioned master prompt",
                           "The CAM is written section by section from a master prompt with "
                           "three or more 'SECTION 1:' / 'ANNEXURE I:' headings; this one "
                           "has fewer.")
        # Who writes it: the deployment's CAM engine, or the Studio model(s) picked.
        picks: list[tuple[str, Any, dict[str, int] | None]] = []   # (label, engine, budgets)
        for m in dict.fromkeys(payload.models):
            if model_check is None:
                return problem(404, "Not available", "Choosing a model is not wired here.")
            spec = MODELS.get(m)
            if spec is not None and int(spec["context"]) < MIN_CAM_CONTEXT:
                return problem(422, "Too small for a full CAM",
                               f"{spec['label']} holds {int(spec['context']):,} tokens; a CAM's "
                               f"calls need {MIN_CAM_CONTEXT:,}. Use it to rewrite a part.")
            effort_in = payload.reasoning_effort if (
                spec and payload.reasoning_effort in spec["efforts"]) else ""
            spec, effort, bad = await model_check(request, m, effort_in, False)
            if bad is not None or spec is None:
                return bad
            out = min(int(getattr(settings, "sarvam_max_tokens", 8192)), int(spec["max_tokens"]))
            picks.append((spec["label"], state["engine_for"](m, effort),
                          cam_budgets(settings, int(spec["context"]), out)))
        if not picks:
            if str(state["engine"].name).startswith("stub"):
                return problem(409, "No CAM engine", "This deployment has no CAM engine "
                               "configured (WORKFLOWS_CAM_ENGINE).")
            picks = [("", state["engine"], None)]
        _sweep(jobs, who, max(JOBS_PER_ADMIN, len(picks) + 1))
        harness = payload.harness or (getattr(settings, "cam_harness", "") or "v1")
        group = uuid.uuid4().hex[:12] if len(picks) > 1 else ""
        # The groundwork, shared by every model picked (unless the Admin turned it off).
        ground: dict[str, Any] | None = None
        if payload.models and payload.shared_groundwork:
            if str(state["engine"].name).startswith("stub"):
                return problem(409, "No CAM engine for the groundwork",
                               "This deployment has no CAM engine (WORKFLOWS_CAM_ENGINE) to "
                               "read the documents once — untick shared groundwork.")
            ground = {"engine": state["engine"], "meter": UsageMeter(), "calls": {},
                      "jobs": [], "recorded": False}
        made = []
        for label, engine, budgets in picks:
            jid = uuid.uuid4().hex[:16]
            title = payload.title or "CAM"
            job = {"id": jid, "_who": who, "created": _time.time(), "pack_id": pack_id,
                   "status": "running", "stage": "Starting", "done": 0, "total": 0,
                   "engine": engine.name, "model_label": label or engine.name,
                   "harness": harness, "sections": len(master.sections), "group": group,
                   "documents": sum(1 for d in pack["docs"] if not d.get("excluded")),
                   "left_out": sum(1 for d in pack["docs"] if d.get("excluded")),
                   "edited": sum(1 for d in pack["docs"]
                                 if "_original" in d and not d.get("excluded")),
                   "title": f"{title} — {label}" if group else title,
                   "_instruction": payload.instruction.strip(), "_master_text": text,
                   "_engine": engine, "_budgets": budgets, "_ground": ground,
                   "groundwork_by": ground["engine"].name if ground else ""}
            if ground is not None:
                ground["jobs"].append(jid)
            jobs[jid] = job
            job["_task"] = _spawn(_draft_task(job, pack, master))
            made.append(job)
        if group:
            # Several models, one CAM each — written side by side.
            return {"group": group, "jobs": [_job_view(j) for j in made]}
        return _job_view(made[0])

    @app.post("/v1/studio/cam/jobs/{job_id}/stop", tags=["Studio"],
              summary="Stop a CAM that is being written (the calls in flight are cancelled)")
    async def job_stop(job_id: str, request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        job = _mine(jobs, job_id, who)
        if job is None:
            return problem(404, "No such draft", "It may have expired — nothing to stop.")
        task = job.get("_task")
        if job.get("status") != "running" or task is None or task.done():
            return problem(409, "Not running", f"This CAM is {job.get('status')}.")
        task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=10)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass
        ground = job.get("_ground")
        if ground is not None and not any(
                jobs.get(i, {}).get("status") == "running" for i in ground["jobs"]):
            # Nobody is left waiting on the shared groundwork: stop it too.
            for fut in ground["calls"].values():
                fut.cancel()
        return _job_view(job)

    @app.get("/v1/studio/cam/jobs/{job_id}", tags=["Studio"],
             summary="Progress of a Studio CAM, and the draft when it is done")
    async def job_get(job_id: str, request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        job = await _job(who, job_id)
        if job is None:
            return problem(404, "No such draft", "It may have expired or the server "
                           "restarted — generate again.")
        return _job_view(job)

    def _part(job: dict[str, Any], index: int) -> tuple[list[dict[str, str]], Any]:
        if job.get("status") != "done":
            return [], problem(409, "Not written yet", "Wait for the CAM to finish.")
        parts = split_parts(job.get("draft_md") or "")
        if not 0 <= index < len(parts):
            return [], problem(404, "No such part", f"The CAM has {len(parts)} parts.")
        return parts, None

    @app.get("/v1/studio/cam/jobs/{job_id}/sections", tags=["Studio"],
             summary="The CAM's parts, as they can be rewritten one by one")
    async def sections(job_id: str, request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        job = await _job(who, job_id)
        if job is None:
            return problem(404, "No such draft", "It may have expired — generate again.")
        changed: dict[str, int] = {}
        for c in job.get("changes") or []:
            changed[c["heading"]] = changed.get(c["heading"], 0) + 1
        return {"sections": [{"index": i, "heading": p["heading"], "chars": len(p["text"]),
                              "changes": changed.get(p["heading"], 0)}
                             for i, p in enumerate(split_parts(job.get("draft_md") or ""))],
                "rewritable": bool(job.get("_master_text"))}

    def _rewrite_prompt(job: dict[str, Any], parts: list[dict[str, str]], index: int,
                        suggestion: str, context_tokens: int,
                        out_tokens: int) -> tuple[str, str, str]:
        """(system, user, notice) to rewrite one part: the credit team's rules and the
        part's own instruction, with the locked dataset, the reviewed documents and the
        rest of the CAM — cut to fit the model, and the notice says what was cut."""
        master = parse_master_prompt(job.get("_master_text") or "")
        part = parts[index]
        spec = next((x for x in (master.sections if master else [])
                     if part["heading"].upper().startswith(x.heading.upper())), None)
        system = rules_system(master.rules) if master else _SYSTEM
        task = (section_task(spec, True, terms=True) if spec else
                f"Rewrite ONLY this part of the CAM: {part['heading'] or 'the title page'}. "
                "Quote figures from the LOCKED financial dataset exactly. Where the documents "
                "are silent, say 'not on record'.")
        ask = (f"===== THIS PART AS IT STANDS =====\n{part['text']}\n\n"
               "===== WHAT THE CREDIT TEAM WANTS CHANGED IN THIS PART =====\n"
               + (suggestion.strip() or "(nothing specific — write it afresh, better)")
               + f"\n\n===== THE PART'S INSTRUCTION =====\n{task}\n\n"
               "Rewrite this one part applying the credit team's suggestions above; keep what "
               "they did not ask to change unless it is wrong against the sources. "
               + (f"Return only the part, starting with '## {part['heading']}'."
                  if part["heading"] else "Return only the title page."))
        # Characters this model can take, at ~3 characters a token, leaving room to answer.
        room = max(20_000, (context_tokens - out_tokens - 4_000) * 3)
        room -= len(system) + len(ask)
        locked = job.get("workpaper_md") or ""
        rest = join_parts([p for i, p in enumerate(parts) if i != index])
        cut: list[str] = []
        blocks: list[str] = []
        if locked:
            take = locked[:max(0, room)]
            if len(take) < len(locked):
                cut.append("the locked dataset")
            blocks.append(f"===== LOCKED FINANCIAL DATASET (quote exactly) =====\n{take}")
            room -= len(take)
        rest_take = rest[:max(0, min(room // 3, len(rest)))]
        if len(rest_take) < len(rest):
            cut.append("the rest of the CAM")
        room -= len(rest_take)
        docs = job.get("_docs") or []
        total = sum(len(d["text"]) for d in docs)
        share = 1.0 if total <= max(room, 0) else max(room, 0) / total if total else 1.0
        if share < 1.0:
            cut.append(f"the documents (about {int(share * 100)}% of their text fits)")
        doc_blocks = [f"===== DOCUMENT: {d['name']} =====\n{d['text'][:int(len(d['text']) * share)]}"
                      for d in docs if int(len(d["text"]) * share) > 0]
        user = "\n\n".join([
            "===== THE DOCUMENTS THE CAM IS WRITTEN FROM (as the credit team reviewed them) ====="
            if doc_blocks else "", *doc_blocks, *blocks,
            f"===== THE REST OF THE CAM (for consistency — do not rewrite it) =====\n{rest_take}"
            if rest_take else "", NO_DEAL, ask])
        notice = ("To fit this model, PRISM cut " + ", ".join(cut) + ". A model with a larger "
                  "context (GLM 5.3, DeepSeek V4.1 Flash) reads all of it.") if cut else ""
        return system, user, notice

    @app.post("/v1/studio/cam/jobs/{job_id}/sections/{index}/rewrite", tags=["Studio"],
              summary="Rewrite one part of the CAM with a Studio model — streamed")
    async def rewrite(job_id: str, index: int, payload: RewriteIn, request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        if model_check is None or answer is None:
            return problem(404, "Not available", "Section rewriting is not wired here.")
        if need_key is not None and (missing := need_key()) is not None:
            return missing
        job = await _job(who, job_id)
        if job is None:
            return problem(404, "No such draft", "It may have expired — generate again.")
        if not job.get("_master_text"):
            return problem(409, "Cannot rewrite this CAM",
                           "What it was written from is no longer held — generate it again.")
        parts, bad = _part(job, index)
        if bad is not None:
            return bad
        spec, effort, bad = await model_check(request, payload.model, payload.reasoning_effort,
                                              False)
        if bad is not None or spec is None:
            return bad
        budget = min(payload.max_tokens or spec["max_tokens"], spec["max_tokens"])
        system, user, notice = _rewrite_prompt(job, parts, index, payload.suggestion,
                                               int(spec["context"]), budget)
        return answer(request, who, purpose="cam-section", model=payload.model, effort=effort,
                      budget=budget, notice=notice,
                      messages=[{"role": "system", "content": system},
                                {"role": "user", "content": user}])

    @app.put("/v1/studio/cam/jobs/{job_id}/sections/{index}", tags=["Studio"],
             summary="Keep a rewritten part — the CAM's next version")
    async def keep_part(job_id: str, index: int, payload: SectionIn, request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        job = await _job(who, job_id)
        if job is None:
            return problem(404, "No such draft", "It may have expired — generate again.")
        parts, bad = _part(job, index)
        if bad is not None:
            return bad
        heading = parts[index]["heading"]
        parts[index] = {"heading": heading, "text": fit_part(payload.text, heading)}
        job["draft_md"] = join_parts(parts)
        label = MODELS.get(payload.model, {}).get("label", payload.model) or "the Admin"
        job.setdefault("changes", []).append({
            "at": _dt_now(), "heading": heading or "Title", "by": label,
            "suggestion": payload.suggestion[:2000]})
        await _keep(job, f"{heading or 'Title'} rewritten by {label}"
                    + (f": {payload.suggestion[:80]}" if payload.suggestion else ""))
        return _job_view(job)

    @app.get("/v1/studio/cam/saved", tags=["Studio"],
             summary="Your written CAMs kept on the server, newest first")
    async def saved_list(request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        if saved is None:
            return {"cams": [], "on_server": False}
        return {"cams": await saved.chats(who), "on_server": True}

    @app.get("/v1/studio/cam/jobs/{job_id}/versions", tags=["Studio"],
             summary="Every kept version of a CAM, newest first")
    async def cam_versions(job_id: str, request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        if saved is None or await _job(who, job_id) is None:
            return problem(404, "No versions", "This CAM is not kept on the server.")
        return {"versions": await saved.versions(who, job_id)}

    @app.post("/v1/studio/cam/jobs/{job_id}/restore", tags=["Studio"],
              summary="Bring back an earlier version (it becomes the newest)")
    async def cam_restore(job_id: str, payload: RestoreIn, request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        job = await _job(who, job_id)
        row = await saved.get(who, job_id, payload.version) if saved and job else None
        if job is None or row is None:
            return problem(404, "No such version", "Not on the server (the newest are kept).")
        snap = row["conversation"]
        job.update(draft_md=snap.get("draft_md", ""), changes=snap.get("changes", []))
        await _keep(job, f"restored v{payload.version}")
        return _job_view(job)

    @app.delete("/v1/studio/cam/saved/{job_id}", tags=["Studio"],
                summary="Delete a kept CAM (moved aside on the server, not destroyed)")
    async def saved_drop(job_id: str, request: Request) -> Any:
        who, refused = await admin(request)
        if refused is not None:
            return refused
        if _mine(jobs, job_id, who) is not None:
            jobs.pop(job_id, None)
        gone = await saved.delete(who, job_id) if saved is not None else False
        return {"deleted": gone}

    @app.post("/v1/studio/cam/docx", tags=["Studio"],
              summary="A Studio CAM draft as a Word file (rendered here, not filed)")
    async def cam_docx(payload: DocxIn, request: Request) -> Any:
        _who, refused = await admin(request)
        if refused is not None:
            return refused
        blob = markdown_to_docx(payload.markdown, payload.title or None, cam=True)
        safe = re.sub(r"[^A-Za-z0-9._ -]+", "_", payload.title or "CAM").strip() or "CAM"
        return Response(content=blob, media_type=(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            headers={"Content-Disposition": f'attachment; filename="{safe} - draft.docx"'})

    return state
