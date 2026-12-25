"""The pipeline runner — one conversation, driven from wherever it stands to
``ready``, with failure as a state and every step resumable.

The runner holds NO state of its own: the register row is the truth. Each run
reads the row, decides which stages still need doing (a stored transcript is
never re-transcribed), executes them under per-stage timeouts, and writes
progress back through the register's guarded pipeline endpoint. A crash between
stages costs nothing but the crashed stage.

Failure policy (Build Specification 8.2): any stage failure sets
``processing_failed`` with the stage named in the error; ``MAX_RETRIES``
attempts are allowed before ``failed_permanently`` plus an admin alert. The
retry reuses the uploaded audio and whatever stages already succeeded.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from .structure import StructuringError, structure_transcript
from .suspect import mark_suspect_segments, transcript_for_structuring

log = logging.getLogger("vox.pipeline")

MAX_RETRIES = 5

# Per-stage wall-clock budgets (seconds). Generous — a 90-minute meeting takes
# real time to transcribe — but finite: nothing in this pipeline may hang a row
# in `processing` forever.
STAGE_TIMEOUTS = {"transcribe": 1800, "structure": 300}


class StageTimeout(RuntimeError):  # noqa: N818 - public name imported by other modules and tests
    def __init__(self, stage: str, seconds: float):
        self.stage = stage
        super().__init__(f"{stage} exceeded its {seconds:.0f}s budget")


class RegisterGone(RuntimeError):  # noqa: N818 - public name imported by other modules and tests
    """The register refused or vanished mid-run. The row keeps its last honest
    state; the next run resumes."""


def _run_with_timeout(fn: Callable[[], Any], stage: str, seconds: float) -> Any:
    """Run ``fn`` under a wall-clock budget. Thread-based so it works for the
    CPU/IO-mixed stages (ASR, HTTP) without cooperation from the callee; the
    stage result or its exception crosses back, a timeout raises StageTimeout.
    The abandoned worker cannot corrupt anything — every stage writes only
    through the guarded register endpoint, and only on success."""
    box: dict[str, Any] = {}

    def _target() -> None:
        try:
            box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 — crosses the thread boundary
            box["error"] = exc

    t = threading.Thread(target=_target, daemon=True, name=f"vox-{stage}")
    t.start()
    t.join(seconds)
    if t.is_alive():
        raise StageTimeout(stage, seconds)
    if "error" in box:
        raise box["error"]
    return box.get("result")


class PipelineRunner:
    """Drives one conversation through the pipeline against an injected register
    client and injected heavy dependencies — fully testable, fully swappable.

    register: an object with
        get(conversation_id) -> row dict
        patch(conversation_id, **fields) -> row dict     (the guarded endpoint)
    transcribe(audio_ref) -> {"text", "segments": [...], "language"}
    ask_model(model, system, user) -> str
    alert(message) -> None                                (admin alert sink)
    """

    def __init__(self, register, transcribe: Callable[[str], dict],
                 ask_model: Callable[[str, str, str], str],
                 alert: Callable[[str], None] | None = None,
                 timeouts: dict[str, float] | None = None,
                 known_names: Callable[[], str | None] | None = None,
                 dual_engines: bool = False):
        self.register = register
        self.transcribe = transcribe
        self.ask_model = ask_model
        self.alert = alert or (lambda msg: log.error("ADMIN ALERT: %s", msg))
        self.timeouts = {**STAGE_TIMEOUTS, **(timeouts or {})}
        # Provider of the KNOWN NAMES glossary block (lenders + the tenant's own
        # company names) handed to structuring. A provider failure must never
        # fail the pipeline — the glossary improves extraction, it doesn't gate it.
        self.known_names = known_names
        # Both engines read every take (the box serves both): the reviewer swipes
        # between the two readings and approves one. The second reading is a
        # bonus, never a gate — if it fails, the take still reaches ready with
        # the primary reading and a note saying why there is only one.
        self.dual_engines = dual_engines

    # -------------------------------------------------------------- the one entry

    def process(self, conversation_id: str, *, reopen: bool = False) -> dict:
        """Advance the conversation as far as it can go this run. Returns the
        final row. Safe to call repeatedly — a ready/submitted row is untouched,
        a failed row consumes one retry, a half-done row resumes.

        ``reopen`` is the human decision on a PERMANENTLY failed row: a person
        tapping Retry gives it a fresh five strikes and runs it again. Without
        it the parked row stays parked (no zombie retries)."""
        row = self.register.get(conversation_id)
        status = row.get("status")

        if status in ("ready", "submitted"):
            return row                                   # nothing to do — idempotent
        if status == "failed_permanently":
            if not reopen:
                return row                               # a human decision reopens it
            # Seen in production on 1 Oct 2026: a note that spent its five on the
            # broken STT decoder could not be retried after the fix — the Queue's
            # Retry returned the row untouched and the card did nothing.
            row = self.register.patch(conversation_id, status="processing",
                                      retry_reset=True)
        elif status == "processing_failed":
            if (row.get("retry_count") or 0) >= MAX_RETRIES:
                row = self.register.patch(conversation_id, status="failed_permanently")
                self.alert(f"VOX conversation {conversation_id} failed permanently "
                           f"after {MAX_RETRIES} retries: {row.get('processing_error')}")
                return row
            row = self.register.patch(conversation_id, status="processing",
                                      retry_increment=True)
        elif status in ("queued", "uploading"):
            row = self.register.patch(conversation_id, status="processing")
        # status == "processing": a previous runner died mid-flight — resume.

        try:
            row = self._transcribe_if_needed(conversation_id, row)
            row = self._structure_if_needed(conversation_id, row)
            row = self.register.patch(conversation_id, status="ready",
                                      processing_stage="ready")
        except Exception as exc:  # noqa: BLE001 — failure is a state, not a crash
            detail = f"{type(exc).__name__}: {exc}"
            log.warning("conversation %s failed: %s", conversation_id, detail)
            row = self.register.patch(conversation_id, status="processing_failed",
                                      processing_error=detail[:2000])
            if (row.get("retry_count") or 0) >= MAX_RETRIES:
                row = self.register.patch(conversation_id, status="failed_permanently")
                self.alert(f"VOX conversation {conversation_id} failed permanently "
                           f"after {MAX_RETRIES} retries: {detail}")
        return row

    # ------------------------------------------------------------------- stages

    def _transcribe_if_needed(self, cid: str, row: dict) -> dict:
        if row.get("raw_transcript"):
            return row                                   # resume: never re-transcribe
        audio_ref = row.get("audio_ref")
        if not audio_ref:
            raise RuntimeError("transcribe: no audio_ref on the conversation")
        t0 = time.monotonic()
        # The budget scales with the take: CPU transcription runs near realtime,
        # so a 90-minute live meeting honestly needs more than a 3-minute note's
        # allowance — twice the audio duration plus spin-up, never below the
        # configured floor. Without this, every long take died at the fixed cap.
        budget = self.timeouts["transcribe"]
        dur = int(row.get("duration_seconds") or 0)
        if dur:
            budget = max(budget, dur * 2 + 300)
        result = _run_with_timeout(lambda: self.transcribe(audio_ref),
                                   "transcribe", budget)
        segments = mark_suspect_segments(list(result.get("segments") or []))
        suspects = sum(1 for s in segments if s.get("suspect"))
        log.info("conversation %s transcribed in %.1fs (%d segments, %d suspect)",
                 cid, time.monotonic() - t0, len(segments), suspects)
        return self.register.patch(
            cid,
            raw_transcript=result.get("text") or transcript_for_structuring(segments),
            transcript_segments=segments,
            language_detected=result.get("language"),
            processing_stage="transcribed",
        )

    def _structure_if_needed(self, cid: str, row: dict) -> dict:
        if row.get("structured_report"):
            return row                                   # resume: keep the valid report
        # The reviewer's corrected copy outranks the raw speech-to-text: a
        # regeneration exists precisely to structure the FIXED text. The verbatim
        # transcript itself is evidence and is never touched.
        corrected = (row.get("corrected_transcript") or "").strip()
        if corrected:
            transcript = corrected
        else:
            segments = row.get("transcript_segments") or []
            transcript = (transcript_for_structuring(segments) if segments
                          else (row.get("raw_transcript") or ""))
        if not transcript.strip():
            # Transcription DID complete — it heard no words. Say that, with the
            # length of the take, instead of "writing the report failed": the
            # remedy is a microphone check and a fresh take, not a retry.
            dur = int(row.get("duration_seconds") or 0)
            raise StructuringError(
                f"transcribe: nothing was heard in this {dur} second recording — "
                f"the speech-to-text returned no words. Play the audio back; if it is "
                f"silent, check the microphone (and which input the browser uses) and "
                f"record again.")
        glossary = None
        lender_names: list[str] | None = None
        if self.known_names is not None:
            try:
                got = self.known_names()
                # The provider hands back the rendered block, or a dict with the
                # block AND the structured lender list the name resolver needs.
                if isinstance(got, dict):
                    glossary = got.get("block")
                    lender_names = list(got.get("lenders") or []) or None
                else:
                    glossary = got
            except Exception as exc:  # noqa: BLE001 — context, not a gate
                log.warning("known-names provider failed (continuing without): %s", exc)
        t0 = time.monotonic()

        def run(engine: str | None) -> dict:
            return structure_transcript(
                transcript,
                mode=row.get("recording_mode") or "post_meeting",
                ask_model=self.ask_model,
                capture_ts=row.get("created_at"),
                known_names=glossary,
                recorder=row.get("recorder_name") or None,
                engine=engine,
                lender_names=lender_names,
            )

        primary = (row.get("engine") or "default").strip().lower()
        other = "regional" if primary == "default" else "default"
        alt_box: dict[str, Any] = {}
        alt_thread: threading.Thread | None = None
        if self.dual_engines:
            # The second reading runs BESIDE the first, not after it: the review
            # screen waits for the slower engine, never for the sum of both.
            def _alt() -> None:
                try:
                    alt_box["out"] = run(other)
                except BaseException as exc:  # noqa: BLE001 — a note, not a failure
                    alt_box["error"] = exc
            alt_thread = threading.Thread(target=_alt, daemon=True, name="vox-structure-alt")
            alt_thread.start()

        out = _run_with_timeout(lambda: run(primary if row.get("engine") else None),
                                "structure", self.timeouts["structure"])
        log.info("conversation %s structured by %s in %.1fs",
                 cid, out["model"], time.monotonic() - t0)
        report = out["report"]
        fields: dict[str, Any] = {
            "structured_report": report,
            "entity_candidates": report.get("entity_candidates") or [],
            "prompt_version": out["prompt_version"],
            "registry_version": out["registry_version"],
            "processing_stage": "structured",
        }
        if alt_thread is not None:
            # Whatever budget the primary left is the second reading's; a
            # straggler is abandoned (daemon thread) and noted, never waited on.
            alt_thread.join(max(5.0, self.timeouts["structure"] - (time.monotonic() - t0)))
            if "out" in alt_box:
                alt_report = alt_box["out"]["report"]
                # A fact the two readings disagree on cannot be high confidence:
                # cap it at medium on both and flag it, so it reaches the
                # reviewer's "needs you" strip (pipeline.reconcile).
                try:
                    from .reconcile import reconcile_readings
                    pretty = {"default": "Default", "regional": "Regional"}
                    disagreements = reconcile_readings(
                        report, alt_report, names=(pretty.get(primary, primary),
                                                   pretty.get(other, other)))
                    if disagreements:
                        log.info("conversation %s: the two readings disagree on %d field(s)",
                                 cid, len(disagreements))
                except Exception as exc:  # noqa: BLE001 — a comparison never fails the take
                    log.warning("reading reconciliation skipped: %s", exc)
                fields["structured_report"] = report
                fields["structured_report_alt"] = alt_report
                fields["engine_alt"] = other
                log.info("conversation %s also read by %s (%s) in %.1fs",
                         cid, other, alt_box["out"]["model"], time.monotonic() - t0)
            else:
                alt_exc = alt_box.get("error")
                detail = (f"{type(alt_exc).__name__}: {alt_exc}" if alt_exc is not None
                          else f"{other} reading exceeded the structuring budget")
                log.warning("conversation %s: second reading (%s) failed: %s", cid, other, detail)
                fields["engine_alt"] = other
                fields["alt_error"] = detail[:2000]
        return self.register.patch(cid, **fields)
