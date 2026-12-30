"""The CAM workbench — where a credit analyst drafts a CAM with an LLM and reworks it.

The workbench holds NO credit judgement of its own. The analyst selects the source
documents and a PROMPT DOC (both Data Register documents — the prompts are data the
credit team owns, not code), the engine drafts, the analyst refines turn by turn, and a
human finalises the result into the Data Register. Persistence is the register's
``cam_reports``/``cam_turns`` (maker-checker lifecycle, committee decision) — this
module is stateless between calls.

**Provider seam.** The workbench never talks to a vendor directly: ``build_engine``
resolves ``WORKFLOWS_CAM_ENGINE`` ("anthropic:<model>") to an implementation, and every
CAM version records which engine drafted it. Today: Anthropic (Haiku by default), plus a
deterministic stub when no key is configured — dev and CI run the whole lifecycle
without a vendor account. Adding a provider is one class + a config value.

**Documents.** Text-like documents (markdown, txt, csv, json) are read whole; HTML
is reduced to its text (a bureau report is mostly styles and inline images); DOCX
is unzipped and stripped of markup (stdlib); PDF goes through pypdf. A .zip on the
Register is opened while the CAM is drafted and each file in it read as a document
of its own (``app.archive``). All per-doc bounded. A format that still cannot be read — or a scan with no text layer — is
SKIPPED AND SAID SO: the response names what went in and what did not, because a CAM
that silently omits a document it claims to cover is worse than one that refuses.
Extraction lives in ``extract_text``; adding a format is one branch there.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import re
import time as _time
from typing import Any

from fastapi import Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.archive import is_zip, unpack_zip
from app.cam_pipeline import (
    DigestCache,
    SourceDoc,
    draft_staged,
    failure_text,
    parse_master_prompt,
)
from app.cam_run import OutOfCredit, RunStopped, RunStore, refusal
from app.cam_telemetry import (
    UsageMeter,
    metered,
    record_document,
    record_fields,
    record_llm_call,
    stage,
)
from app.cam_telemetry import log as _tlog
from app.docx_out import markdown_into_template, markdown_to_docx

_TEXT_TYPES = ("text/", "application/json", "application/xml", "application/csv")
_DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def extract_text(ctype: str, blob: bytes) -> tuple[str, str | None]:
    """(text, unreadable-reason). Text types decode; DOCX is unzipped and stripped of
    markup (stdlib only — a .docx is a zip holding word/document.xml); PDF goes through
    pypdf. Anything else — or an extraction that yields nothing — returns the REASON,
    because a CAM that silently omits a document it claims to cover is worse than one
    that refuses."""
    ctype = (ctype or "").lower()
    # HTML before the generic text branch: a bureau report (CIBIL's CIR) is ~800 KB of
    # styles and base64 images around ~20 KB of text — read raw, the per-document cap
    # cut it off before the score. Sniffed too, since uploads often arrive unlabelled.
    if is_html(ctype, blob):
        text = html_text(blob)
        if text.strip():
            return text, None
        return "", "the HTML page contains no text"
    if any(ctype.startswith(t) for t in _TEXT_TYPES):
        return blob.decode("utf-8", "ignore"), None
    if ctype.startswith(_DOCX_TYPE) or (blob[:2] == b"PK" and b"word/" in blob[:4096]):
        import html
        import io
        import re
        import zipfile
        try:
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                xml = z.read("word/document.xml").decode("utf-8", "ignore")
        except (zipfile.BadZipFile, KeyError, OSError) as exc:
            return "", f"could not read the .docx ({exc})"
        xml = xml.replace("<w:tab/>", "\t").replace("<w:br/>", "\n")
        text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"</w:p>", "\n", xml)))
        if text.strip():
            return text, None
        return "", "the .docx contains no extractable text"
    if ctype.startswith("application/pdf") or blob[:5] == b"%PDF-":
        import io
        try:
            from pypdf import PdfReader
        except ImportError:
            return "", "PDF extraction needs pypdf, which is not installed in this image"
        try:
            text = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(blob)).pages)
        except Exception as exc:  # noqa: BLE001 — malformed PDFs raise all sorts
            return "", f"could not read the PDF ({exc})"
        if text.strip():
            return text, None
        return "", _SCANNED_PDF
    if image_suffix(ctype, blob):
        return "", ("an image — reading it needs OCR: configure DocRAG with Sarvam "
                    "(WORKFLOWS_DOCRAG_URL + SARVAM_API_KEY)")
    if is_word97(blob):
        text = word97_text(blob)
        if text.strip():
            return text, None
        return "", "the Word 97–2003 .doc holds no recoverable text"
    return "", f"binary content ({ctype or 'unknown type'}) — no extractor for this format"


_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# "WordDocument", the stream every Word 97–2003 file carries, as its OLE directory spells it.
_WORD_STREAM = "WordDocument".encode("utf-16-le")
# Word's own furniture, found in every .doc's style and font tables — not the document.
_WORD_NOISE = re.compile(
    r"^(?:Normal|Default Paragraph Font|Table Normal|No List|Heading \d|Title|Header|Footer|"
    r"Times New Roman|Arial|Calibri|Cambria|Symbol|Wingdings|Courier New|Microsoft Word.*|"
    r"Root Entry|WordDocument|SummaryInformation|DocumentSummaryInformation|CompObj|"
    r"[01]Table|Data|Page Number|Balloon Text|Hyperlink|List Paragraph|Body Text.*)$")


def is_word97(blob: bytes) -> bool:
    return blob.startswith(_OLE2_MAGIC) and _WORD_STREAM in blob[:1 << 20]


def word97_text(blob: bytes) -> str:
    """The text of a Word 97–2003 .doc, recovered without a Word parser: Word stores a
    document's characters either as 8-bit text or as UTF-16, so both kinds of printable
    run are read and the richer one kept, less Word's style and font names. Layout and
    tables are lost — the CAM said "Word" files could not be read at all (net-worth
    statements are routinely sent as .doc), which is worse than reading their words."""
    utf16 = [m.group(0).decode("utf-16-le", "ignore")
             for m in re.finditer(rb"(?:[\x20-\x7e\r\t]\x00){4,}", blob)]
    ascii_ = [m.group(0).decode("latin-1")
              for m in re.finditer(rb"[\x20-\x7e\r\t]{6,}", blob)]

    def keep(runs: list[str]) -> list[str]:
        out = []
        for r in runs:
            r = re.sub(r"[\r\t]+", "\n", r).strip()
            if r and not _WORD_NOISE.match(r) and re.search(r"[A-Za-z0-9]{2}", r):
                out.append(r)
        return out

    a, b = keep(utf16), keep(ascii_)
    best = a if sum(map(len, a)) >= sum(map(len, b)) else b
    if not best:
        return ""
    return ("[Word 97–2003 .doc — text recovered without its layout]\n"
            + "\n".join(dict.fromkeys(best)))


# Images DocRAG reads by OCR, by content type and by their leading bytes.
_IMAGE_KINDS = ((("image/jpeg", "image/jpg", "image/pjpeg"), (b"\xff\xd8\xff",), ".jpg"),
                (("image/png",), (b"\x89PNG",), ".png"),
                (("image/tiff",), (b"II*\x00", b"MM\x00*"), ".tif"),
                (("image/bmp", "image/x-ms-bmp"), (b"BM",), ".bmp"))


def image_suffix(ctype: str, blob: bytes) -> str | None:
    ctype = (ctype or "").lower()
    if any(ctype.startswith(t) for t in _TEXT_TYPES):
        return None
    for mimes, magics, suffix in _IMAGE_KINDS:
        if ctype.startswith(mimes) or any(blob.startswith(m) for m in magics):
            return suffix
    return None


def doc_format(ctype: str, blob: bytes) -> str:
    """A short, stable label for telemetry: pdf, xlsx, docx, text, jpg, png, ..."""
    ctype = (ctype or "").lower()
    if is_pdf(ctype, blob):
        return "pdf"
    if "spreadsheetml" in ctype or (blob[:2] == b"PK" and b"xl/" in blob[:4096]):
        return "xlsx"
    if ctype.startswith(_DOCX_TYPE) or (blob[:2] == b"PK" and b"word/" in blob[:4096]):
        return "docx"
    if (suffix := image_suffix(ctype, blob)) is not None:
        return suffix.lstrip(".")
    if is_html(ctype, blob):
        return "html"
    if any(ctype.startswith(t) for t in _TEXT_TYPES):
        return "text"
    return ctype.split(";")[0] or "unknown"


# The marker reason for a PDF with no text layer — a SCAN. Not a dead end: an engine
# that reads documents visually (Anthropic's PDF support) is handed the file itself.
# What the CAM writers are given of the Register's records (see _deal_context).
_LENDING_FIELDS = ("tracker_no", "amount_cr", "proposed_disbursement_amount",
                   "proposed_disbursement_date", "stage", "rm", "analyst", "sanction_date",
                   "remarks")
_ENTITY_FIELDS = ("legal_name", "display_name", "entity_type", "cin", "pan", "gstin",
                  "sector", "sub_sector", "state", "location", "promoter_group_code", "about")
_DEAL_FIELDS = ("deal_no", "product_type", "lens", "stage", "rm", "analyst", "source",
                "date_received", "remarks")

_SCANNED_PDF = "the PDF has no text layer (a scan)"
_SCANNED_IMAGE = "the image produced no text"

# An identity document, judged by what it says (the CAM reads files by id, and a scan has
# no telling name) or by its name inside a zip.
_KYC_TEXT = re.compile(r"Permanent\s+Account\s+Number|INCOME\s+TAX\s+DEPARTMENT|\bAadhaa?r\b|"
                       r"Unique\s+Identification|Republic\s+of\s+India.{0,80}Passport|"
                       r"\bPASSPORT\b|Election\s+Commission|Driving\s+Licen[cs]e|"
                       r"Certificate\s+of\s+(?:Registration|Incorporation)|\bGSTIN\b.{0,200}"
                       r"Registration\s+Certificate", re.I | re.S)
_KYC_NAME = re.compile(r"\bpan\b|aadhaa?r|passport|voter|driving|\bkyc\b|\bgst\s*cert|"
                       r"incorporation|\bcoi\b", re.I)
_KYC_LABELS = {"document_type": "Document", "name": "Name", "father_name": "Father's name",
               "date_of_birth": "Date of birth / incorporation", "pan": "PAN",
               "gstin": "GSTIN", "cin": "CIN", "aadhaar_last4": "Aadhaar (last four digits)"}
_PDF_ATTACH_MAX_BYTES = 10 * 1024 * 1024   # Anthropic's request cap is 32MB total
_PDF_ATTACH_MAX_DOCS = 4                   # …and ~100 pages across attached PDFs


def is_pdf(ctype: str, blob: bytes) -> bool:
    return (ctype or "").lower().startswith("application/pdf") or blob[:5] == b"%PDF-"


_HTML_TYPES = ("text/html", "application/xhtml")
_HTML_DROP = re.compile(r"(?is)<(script|style|noscript|svg|template)\b[^>]*>.*?</\1\s*>"
                        r"|<!--.*?-->")
_HTML_BREAK = re.compile(r"(?i)<(?:br|/?(?:p|div|tr|li|ul|ol|table|thead|tbody|section|"
                         r"article|header|footer|h[1-6]|title))\b[^>]*>")
_HTML_CELL = re.compile(r"(?i)</t[dh]\s*>")


def _html_decode(blob: bytes) -> str:
    if blob[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return blob.decode("utf-16", "ignore")
    return blob.decode("utf-8-sig", "ignore")


def is_html(ctype: str, blob: bytes) -> bool:
    """HTML by label, or by its opening bytes when the label is generic (a CIR saved
    from the bureau portal opens with an XML declaration, then <html>)."""
    ctype = (ctype or "").lower()
    if ctype.startswith(_HTML_TYPES):
        return True
    if ctype and not ctype.startswith(("application/octet-stream", "text/plain",
                                       "application/xml", "text/xml")):
        return False
    head = _html_decode(blob[:2048]).lstrip().lower()
    return head.startswith(("<!doctype html", "<html")) or (
        head.startswith("<?xml") and "<html" in head)


_HTML_TABLE = re.compile(r"(?i)<table\b[^>]*>|</table\s*>")
# A cell with no table inside it: its <div>/<p>/<br> are layout, not new lines.
_HTML_SIMPLE_CELL = re.compile(r"(?is)(<t[dh]\b[^>]*>)((?:(?!</?t[dh]\b|<table\b).)*)")


def _inline_layout_tables(page: str) -> str:
    """Fold every ONE-ROW table into a single line of cells. Bureau reports wrap a
    label and its attribute code in a one-row table nested inside the data row; left
    alone, its row break splits the label from the value it labels."""
    stack: list[list[str]] = [[]]
    pos = 0
    for m in _HTML_TABLE.finditer(page):
        stack[-1].append(page[pos:m.start()])
        pos = m.end()
        if not m.group().startswith("</"):
            stack.append([m.group()])
            continue
        if len(stack) == 1:                      # stray </table>: keep it, move on
            stack[-1].append(m.group())
            continue
        seg = "".join(stack.pop()) + m.group()
        if seg.lower().count("<tr") <= 1:
            flat = re.sub(r"<[^>]+>", " ", _HTML_CELL.sub(" | ", seg))
            seg = " " + re.sub(r"[\s|]+$", "", flat) + " "   # its last cell's separator
        stack[-1].append(seg)
    stack[-1].append(page[pos:])
    while len(stack) > 1:                        # unclosed tables: keep what is there
        tail = "".join(stack.pop())
        stack[-1].append(tail)
    return "".join(stack[0])


_HTML_ROW = re.compile(r"(?is)<tr\b[^>]*>(.*?)(?:</tr\s*>|(?=<tr\b)|$)")
_HTML_TD = re.compile(r"(?is)<t[dh]\b[^>]*>(.*?)(?:</t[dh]\s*>|(?=<t[dh]\b)|$)")
# The innermost table: one with no table inside it (a nested table is converted first).
_HTML_WHOLE_TABLE = re.compile(r"(?is)<table\b[^>]*>(?:(?!<table\b).)*?</table\s*>")


def markdown_tables(text: str) -> str:
    """Every HTML table embedded in extracted text, as a Markdown table.

    DocRAG passes Sarvam OCR pages through as they come, and those carry their tables as
    raw ``<table><tr><td>`` markup. The CAM's readers (statement arithmetic, net-worth
    forms, bank limits) read cells split by ``|``; on raw markup they took ``<td>`` for a
    group's label, called a tied balance sheet unrebuildable and missed every
    guarantor's declared assets (Oct 2026, cipher-test). The rest of the text is left
    exactly as it was."""
    import html

    if not re.search(r"(?i)<t[dr]\b", text or ""):
        return text

    def one(m: re.Match[str]) -> str:
        rows = []
        for tr in _HTML_ROW.findall(m.group(0)):
            # A nested table, already converted, sits in its cell as one line of values.
            cells = [re.sub(r"[\s|]+", " ", re.sub(r"\|(?:\s*-{3}\s*\|)+", "",
                                                   html.unescape(re.sub(r"<[^>]+>", " ", c))))
                     .strip() for c in _HTML_TD.findall(tr)]
            if any(cells):
                rows.append("| " + " | ".join(cells) + " |")
        if not rows:
            return html.unescape(re.sub(r"<[^>]+>", " ", m.group(0)))
        width = max(r.count(" | ") + 1 for r in rows)
        return "\n" + "\n".join([rows[0], "|" + " --- |" * width] + rows[1:]) + "\n"

    while True:
        text, n = _HTML_WHOLE_TABLE.subn(one, text)
        if not n:
            return text


def html_text(blob: bytes) -> str:
    """The readable text of an HTML page: scripts, styles and inline images dropped,
    block elements as line breaks and table cells separated, so a report's
    label–value rows stay on one line."""
    import html

    page = _inline_layout_tables(_HTML_DROP.sub(" ", _html_decode(blob)))
    page = _HTML_SIMPLE_CELL.sub(lambda m: m.group(1) + _HTML_BREAK.sub(" ", m.group(2)), page)
    page = _HTML_CELL.sub(" | ", _HTML_BREAK.sub("\n", page))
    page = html.unescape(re.sub(r"<[^>]+>", " ", page))
    lines = (re.sub(r"[ \t\r\f\v\xa0]+", " ", ln).strip(" |") for ln in page.split("\n"))
    return "\n".join(ln for ln in lines if ln)
# The credit team's master prompt was written for an agent WITH tools (it asks for
# workpapers on disk, public web checks, a generated .docx and a programmatic QA pass).
# The workbench runs it as ONE text response, so this note tells the engine how to honour
# each instruction here — without editing the credit team's prompt, and without ever
# letting a check that did not happen read as done.
_ENVIRONMENT = (
    "OPERATING ENVIRONMENT: you are answering as a single text response inside PRISM's "
    "CAM workbench. You have NO file system, NO web or public-registry access and NO code "
    "execution. Where the prompt document asks for any of these: (1) do the extraction, "
    "ratio, triangulation and stress-test work yourself and show the results where the "
    "CAM needs them, with formulas and [source: document, page] tags — do not output "
    "separate workpaper files; (2) NEVER state or imply that a public check, registry "
    "search or web lookup was performed — list each required check in a table marked "
    "'NOT PERFORMED — to be completed by the analyst'; (3) ignore .docx generation, "
    "formatting (fonts, colours, page setup) and machine-QA instructions — PRISM renders "
    "your Markdown into the EVAM CAM template with that styling; (4) output ONLY the CAM "
    "itself in Markdown: '#' for the title, '##' for each Section and Annexure, '###' for "
    "sub-sections, and Markdown tables with a header row."
)

_SYSTEM = (
    "You are drafting a Credit Assessment Memo (CAM) for a climate-finance lender. "
    "Work ONLY from the supplied documents and the analyst's prompt document; where a "
    "figure is not in the documents, say 'not on record' rather than inventing one. "
    "Answer in clean Markdown.\n\n" + _ENVIRONMENT
)

# The ASK lane is the analyst's open conversation — questions, pasted text, requests of
# any shape while they fill the CAM in Word. It must answer like a capable assistant,
# not refuse everything outside the strict drafting frame; only the no-invented-figures
# rule carries over.
_ASK_SYSTEM = (
    "You are the credit desk's assistant at a climate-finance lender, working alongside "
    "an analyst who is preparing a Credit Assessment Memo. Answer whatever they ask, "
    "directly and helpfully — questions, summaries, rewrites, calculations, pasted "
    "text. Use any supplied documents as the factual record: never invent figures "
    "about the borrower; where a borrower figure is not in the documents, say 'not on "
    "record'. If a supplied document is itself a prompt or instruction sheet (the "
    "credit team's CAM prompt, a drafting guide), FOLLOW it as instructions for this "
    "answer rather than treating it as facts. General knowledge questions are fine to "
    "answer from your own knowledge. You have no file system, web or code access: never "
    "claim to have run a public check or written a file. Answer in clean Markdown."
)


_SIGNAL_VERDICT = {"RED": "UGLY", "AMBER": "BAD", "GREEN": "GOOD", "BLUE": "POLICY"}


def monitor_lines(rows: list[dict[str, Any]], since: str) -> list[tuple[str, str]]:
    """(lowercased title, one line) for each finding the PULSE monitor filed — News and
    Regulatory, not dismissed, dated on or after ``since`` — newest first. Each line says
    who the story is about, which name it was found under, the verdict and the
    monitor's evidence reading, so a writer can weigh it rather than guess at it."""
    out: list[tuple[str, str, str]] = []
    for row in rows:
        p = row.get("payload") or {}
        if row.get("is_dismissed") or row.get("intel_type") not in ("News", "Regulatory"):
            continue
        when = str(p.get("when") or row.get("observed_at") or row.get("pulled_at") or "")
        day = (f"{when[:4]}-{when[4:6]}-{when[6:8]}"
               if len(when) >= 8 and when[:8].isdigit() else when[:10])
        if day and day < since:
            continue
        title = str(row.get("title") or "").strip()
        if not title:
            continue
        sev = str(p.get("severity") or _SIGNAL_VERDICT.get(str(row.get("signal") or ""), ""))
        parts = [f"{day or '?'} · {title} — "
                 f"{p.get('publisher') or str(row.get('source') or '').replace('PULSE:', '') or '?'}",
                 f"PULSE verdict {sev or 'untagged'} ({row.get('signal') or '—'})"]
        if row.get("intel_type") == "Regulatory":
            parts.append("official record")
        if p.get("about"):
            parts.append(f"about {p['about']}")
        if p.get("matched"):
            parts.append(f"found under '{p['matched']}'")
        if p.get("reason"):
            parts.append(f"why: {str(p['reason'])[:160]}")
        ev = p.get("evidence")
        if isinstance(ev, dict):
            # PULSE's evidence reading: an allegation, an action or an outcome, and how
            # far along — the difference between "accused" and "convicted".
            bits = [str(ev.get(k)) for k in ("nature", "stage") if ev.get(k) not in (None, "unknown")]
            bits += [f"forum {', '.join(map(str, ev['forums']))}"] if ev.get("forums") else []
            bits += [f"Rs {ev['amount_cr']} cr"] if ev.get("amount_cr") else []
            ev = ", ".join(bits)
        if ev:
            parts.append(f"evidence: {str(ev)[:160]}")
        out.append((day, title.lower(), " · ".join(parts)))
    out.sort(key=lambda x: x[0], reverse=True)
    return [(t, line) for _d, t, line in out]


# --------------------------------------------------------------------------- #
# The engine seam
# --------------------------------------------------------------------------- #
class CamEngine:
    """One drafting engine. ``generate`` gets the full conversation each call —
    engines are stateless; the register's cam_turns is the memory.

    ``supports_documents``: whether a turn's content may be a BLOCK LIST carrying
    base64 PDF documents (how scanned files reach an engine that reads them
    visually). Engines that cannot get plain strings only.
    """

    name = "stub:none"
    supports_documents = False

    async def generate(self, http: Any, system: str, turns: list[dict[str, Any]],
                       effort: str | None = None) -> str:  # pragma: no cover - interface
        """``effort``: a reasoning effort for THIS call, where the engine has one (the
        staged drafter reads documents at "low"); other engines ignore it."""
        raise NotImplementedError


class StubEngine(CamEngine):
    """No key configured: a deterministic draft so the LIFECYCLE works everywhere.
    The text says loudly that no model was involved."""

    name = "stub:offline"

    async def generate(self, http: Any, system: str, turns: list[dict[str, str]],
                       effort: str | None = None) -> str:
        record_llm_call(engine=self.name, ok=True, started=_time.monotonic(),
                        usage={"input_tokens": 0, "output_tokens": 0}, finish="stub")
        asked = sum(1 for t in turns if t["role"] == "user")
        return ("# CAM (offline stub)\n\n"
                "No LLM engine is configured (set WORKFLOWS_CAM_LLM_API_KEY for "
                "bedrock:<model>, WORKFLOWS_SARVAM_API_KEY for sarvam:<model>, or "
                "WORKFLOWS_ANTHROPIC_API_KEY). This "
                f"placeholder proves the workbench lifecycle only. Turns so far: {asked}.")


class AnthropicEngine(CamEngine):
    supports_documents = True   # the Messages API reads PDFs, scanned pages included

    def __init__(self, model: str, api_key: str) -> None:
        self.model = model
        self.api_key = api_key
        self.name = f"anthropic:{model}"

    async def generate(self, http: Any, system: str, turns: list[dict[str, Any]],
                       effort: str | None = None) -> str:
        # STREAMED: an "update this CAM" answer can be the whole memo — tens of
        # thousands of tokens. Non-streaming requests that long hit idle-connection
        # timeouts; with SSE the read timeout is per-chunk, and 64000 is the model
        # family's output ceiling, so a full CAM never truncates mid-sentence.
        started = _time.monotonic()
        usage: dict[str, Any] = {}
        try:
            text = await self._request(http, system, turns, usage)
        except Exception as exc:
            record_llm_call(engine=self.name, ok=False, started=started, usage=usage,
                            error=str(exc))
            raise
        record_llm_call(engine=self.name, ok=True, started=started, usage=usage,
                        finish=usage.pop("_stop", ""))
        return text

    async def _request(self, http: Any, system: str, turns: list[dict[str, Any]],
                       usage: dict[str, Any]) -> str:
        import json as _json

        import httpx
        text_parts: list[str] = []
        async with http.stream(
            "POST", "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
            json={"model": self.model, "max_tokens": 64000, "system": system,
                  "messages": turns, "stream": True},
            timeout=httpx.Timeout(240.0, connect=15.0),
        ) as r:
            if r.status_code >= 300:
                body = (await r.aread()).decode("utf-8", "ignore")
                detail = ""
                try:
                    detail = ((_json.loads(body) or {}).get("error") or {}).get("message") or ""
                except ValueError:
                    pass
                raise refusal(r.status_code, detail)
            async for line in r.aiter_lines():
                if not line.startswith("data: "):
                    continue
                try:
                    event = _json.loads(line[6:])
                except ValueError:
                    continue
                if event.get("type") == "content_block_delta":
                    delta = event.get("delta") or {}
                    if delta.get("type") == "text_delta":
                        text_parts.append(delta.get("text", ""))
                elif event.get("type") == "message_start":
                    # Input tokens arrive up front; output tokens with message_delta.
                    usage.update(((event.get("message") or {}).get("usage")) or {})
                elif event.get("type") == "message_delta":
                    usage.update(event.get("usage") or {})
                    usage["_stop"] = (event.get("delta") or {}).get("stop_reason") or ""
                elif event.get("type") == "error":
                    msg = (event.get("error") or {}).get("message") or "stream error"
                    raise RuntimeError(f"The drafting engine failed mid-answer: {msg}")
        text = "".join(text_parts)
        if not text.strip():
            raise RuntimeError("The drafting engine returned no text.")
        return text


class OpenAICompatEngine(CamEngine):
    """Any OpenAI-compatible chat endpoint — AWS Bedrock's by default (the GLM models
    Chitti also uses). Text only: scans reach it as OCR text from DocRAG, never as
    images. Requests a stream (a full CAM can take minutes, and SSE keeps the
    connection alive chunk by chunk) but also accepts a plain JSON reply. A reasoning
    model's separate ``reasoning_content`` is ignored — only the answer is kept."""

    supports_documents = False

    def __init__(self, model: str, base_url: str, api_key: str, *,
                 max_tokens: int = 32768, timeout_s: float = 540.0,
                 provider: str = "bedrock", token_param: str = "max_completion_tokens",
                 streaming: bool = True, extra_headers: dict[str, str] | None = None,
                 extra_body: dict[str, Any] | None = None) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.max_tokens = max_tokens
        self.timeout_s = timeout_s
        self.name = f"{provider}:{model}"
        # Dialect knobs: OpenAI's newer ``max_completion_tokens`` vs the classic
        # ``max_tokens`` (Sarvam), whether to ask for SSE at all, and any second
        # auth header a provider wants beside the bearer token.
        self.token_param = token_param
        self.streaming = streaming
        self.extra_headers = dict(extra_headers or {})
        # Request fields a model needs beyond the standard ones — Sarvam's glm5.3 must be
        # sent ``reasoning_effort`` or it reasons until the budget runs out.
        self.extra_body = dict(extra_body or {})

    # A full CAM can run past one response's output limit. When the engine stops for
    # length, it is asked to continue from where it stopped (bounded), and the pieces
    # are joined — a CAM missing its last sections is worse than one that took longer.
    max_continuations = 3
    # The effort to ask again at when an answer is all reasoning and no text, for a model
    # sent NO effort (its own default). "" = only an explicit effort above "low" falls
    # back. Studio sets it for a model that takes "low" (23 Nov: DeepSeek V4.1 Flash at
    # its default spent 32k tokens thinking, three times, on the dataset correction).
    fallback_effort = ""
    _CONTINUE = ("Continue exactly where you stopped, mid-sentence if needed. Do not repeat "
                 "anything already written and do not add a preamble.")

    async def generate(self, http: Any, system: str, turns: list[dict[str, Any]],
                       effort: str | None = None) -> str:
        messages = [{"role": "system", "content": system},
                    *({"role": t["role"], "content": _as_text(t["content"])} for t in turns)]
        pieces: list[str] = []
        # A per-call effort applies only to an engine that sends one at all.
        own = {"reasoning_effort": effort} if effort and "reasoning_effort" in self.extra_body \
            else None
        current = (own or self.extra_body).get("reasoning_effort")
        for _ in range(self.max_continuations + 1):
            piece, finish = await self._complete(http, messages, own)
            if finish == "length" and not piece.strip() and (
                    current not in (None, "low")
                    or (current is None and self.fallback_effort)):
                # A reasoning model that spent the whole budget thinking (Pulze: one
                # 95-page bank statement at "high"): asked again at "low", which answers
                # instead of deliberating. Only that request — the next keeps "high".
                piece, finish = await self._complete(
                    http, messages,
                    extra={"reasoning_effort": self.fallback_effort or "low"})
            if finish == "length" and not piece.strip():
                # Still nothing: there is no answer to continue from, and asking again
                # spends the same budget.
                raise RuntimeError(
                    f"The drafting engine used its whole output budget ({self.max_tokens} "
                    "tokens) on reasoning and returned no answer — raise the token budget "
                    "or lower the reasoning effort.")
            pieces.append(piece)
            if finish != "length":
                break
            messages = [*messages, {"role": "assistant", "content": piece},
                        {"role": "user", "content": self._CONTINUE}]
        text = "".join(pieces)
        if not text.strip():
            raise RuntimeError("The drafting engine returned no text.")
        return text

    async def _complete(self, http: Any, messages: list[dict[str, Any]],
                        extra: dict[str, Any] | None = None) -> tuple[str, str]:
        """One request: (text, finish_reason). Every request is recorded with the token
        usage the provider reports — failures too, since they cost time if not tokens."""
        import httpx

        started = _time.monotonic()
        usage: dict[str, Any] | None = None
        finish = ""
        try:
            text, finish, usage = await self._request(http, messages, extra)
        except Exception as exc:
            record_llm_call(engine=self.name, ok=False, started=started, usage=usage,
                            error=str(exc) or type(exc).__name__)
            # A timeout, a dropped connection or a 200 that is not JSON is a provider blip
            # like a 5xx: raised as one, the caller's retry meets it. Raised as itself it
            # failed the whole job on one call ("stopped at 'Starting' on an internal error
            # (ReadTimeout)"). A refusal (OutOfCredit included) is already a RuntimeError.
            if isinstance(exc, httpx.HTTPError):
                raise RuntimeError(f"The drafting engine could not be reached "
                                   f"({type(exc).__name__}: {str(exc)[:200]})") from exc
            if isinstance(exc, ValueError):
                raise RuntimeError(f"The drafting engine's answer was not readable "
                                   f"({str(exc)[:200]})") from exc
            raise
        record_llm_call(engine=self.name, ok=True, started=started, usage=usage,
                        finish=finish)
        return text, finish

    async def _request(self, http: Any, messages: list[dict[str, Any]],
                       extra: dict[str, Any] | None = None,
                       ) -> tuple[str, str, dict[str, Any] | None]:
        import json as _json

        import httpx
        text_parts: list[str] = []
        finish = ""
        usage: dict[str, Any] | None = None
        body_json: dict[str, Any] = {"model": self.model, "messages": messages,
                                     self.token_param: self.max_tokens, **self.extra_body,
                                     **(extra or {})}
        if self.streaming:
            # The final stream event then carries the token counts.
            body_json["stream"] = True
            body_json["stream_options"] = {"include_usage": True}
        async with http.stream(
            "POST", f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}", **self.extra_headers},
            json=body_json,
            timeout=httpx.Timeout(self.timeout_s, connect=15.0),
        ) as r:
            if r.status_code >= 300:
                body = (await r.aread()).decode("utf-8", "ignore")
                detail = ""
                try:
                    err = (_json.loads(body) or {}).get("error") or {}
                    detail = str(err.get("message") or "") if isinstance(err, dict) else str(err)
                except ValueError:
                    detail = body[:300]
                raise refusal(r.status_code, detail)
            if "text/event-stream" not in (r.headers.get("content-type") or ""):
                data = _json.loads((await r.aread()).decode("utf-8", "ignore") or "{}")
                if not isinstance(data, dict):
                    raise ValueError(f"a JSON {type(data).__name__}, not an answer")
                choice = (data.get("choices") or [{}])[0]
                text_parts.append(((choice.get("message") or {}).get("content")) or "")
                finish = choice.get("finish_reason") or ""
                usage = data.get("usage") or None
            else:
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        event = _json.loads(payload)
                    except ValueError:
                        continue
                    if event.get("error"):
                        raise RuntimeError("The drafting engine failed mid-answer: "
                                           f"{event['error']}")
                    if event.get("usage"):
                        usage = event["usage"]
                    for choice in event.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            text_parts.append(delta["content"])
                        if choice.get("finish_reason"):
                            finish = choice["finish_reason"]
        return "".join(text_parts), finish, usage


def _as_text(content: Any) -> str:
    """A turn's content as plain text (block lists only arise for Anthropic scans)."""
    if isinstance(content, str):
        return content
    return "\n\n".join(b.get("text", "") for b in content
                         if isinstance(b, dict) and b.get("type") == "text")


def build_critic(settings: Any) -> CamEngine | None:
    """v2's reviewer engine, when the deployment names one (cam_critic_engine)."""
    spec = (getattr(settings, "cam_critic_engine", "") or "").strip()
    if not spec:
        return None
    return build_engine(settings.model_copy(update={"cam_engine": spec}))


def build_engine(settings: Any) -> CamEngine:
    spec = (getattr(settings, "cam_engine", "") or "anthropic:claude-haiku-4-5").strip()
    provider, _, model = spec.partition(":")
    anthropic_key = (getattr(settings, "anthropic_api_key", "") or "").strip()
    if provider == "sarvam":
        # The desk's "everything on Sarvam" posture: the key VOCX and DocRAG already
        # hold serves the drafting engine too. Plain JSON (no SSE), ``max_tokens``,
        # bearer plus Sarvam's own subscription header, and the completion budget
        # capped where their models stop (sarvam_max_tokens).
        key = ((getattr(settings, "sarvam_api_key", "") or "").strip()
               or (getattr(settings, "cam_llm_api_key", "") or "").strip())
        if key:
            budget = min(int(getattr(settings, "cam_max_completion_tokens", 32768)),
                         int(getattr(settings, "sarvam_max_tokens", 8192)))
            effort = (getattr(settings, "sarvam_reasoning_effort", "") or "").strip().lower()
            return OpenAICompatEngine(
                model or "sarvam-105b-conversations",
                getattr(settings, "sarvam_base_url", "") or "https://api.sarvam.ai/v1", key,
                max_tokens=budget,
                timeout_s=float(getattr(settings, "cam_llm_timeout_s", 540.0)),
                provider="sarvam", token_param="max_tokens", streaming=False,
                extra_headers={"api-subscription-key": key},
                extra_body={"reasoning_effort": effort} if effort else None)
        return StubEngine()
    if provider in ("bedrock", "openai"):
        key = (getattr(settings, "cam_llm_api_key", "") or "").strip()
        if key and model:
            return OpenAICompatEngine(
                model, settings.cam_llm_base_url, key,
                max_tokens=int(getattr(settings, "cam_max_completion_tokens", 32768)),
                timeout_s=float(getattr(settings, "cam_llm_timeout_s", 540.0)),
                provider=provider)
        # A deployment configured before GLM (only the Anthropic key set) keeps a real
        # engine instead of silently dropping to the stub when the default changed.
        if anthropic_key:
            return AnthropicEngine("claude-haiku-4-5", anthropic_key)
        return StubEngine()
    key = anthropic_key
    if provider == "anthropic" and key:
        return AnthropicEngine(model or "claude-haiku-4-5", key)
    return StubEngine()


# --------------------------------------------------------------------------- #
# Workbench routes
# --------------------------------------------------------------------------- #
class GenerateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_doc_ids: list[str] = Field(min_length=1, max_length=25)
    # The drafting brief: EITHER a Data Register document (the credit team's master
    # prompt, or a case-specific upload) OR text typed in the workbench. One required.
    prompt_doc_id: str | None = Field(default=None, max_length=64)
    prompt_text: str | None = Field(default=None, max_length=100_000)
    deal_id: str | None = Field(default=None, max_length=64)


class RefineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instruction: str = Field(min_length=1, max_length=100_000)
    # True (default): the engine's reply REPLACES the working draft — a rework.
    # False: an ASK — the reply comes back (and joins the transcript) but the analyst's
    # working draft stays untouched; they copy what is useful into it themselves.
    update_draft: bool = True
    # Documents to SEND WITH this turn — the conversation is not frozen at generate
    # time; a summary of two fresh files mid-drafting is an ordinary move.
    source_doc_ids: list[str] = Field(default_factory=list, max_length=25)


class ExtractTermsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doc_id: str = Field(min_length=1, max_length=64)
    # The committee's credit note — extra context so the numeric terms (amount, rate,
    # tenor, EMI, …) come out of what was actually approved, not only the letter.
    credit_note: str | None = Field(default=None, max_length=20_000)


class ExportDocxIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # The box content — the engine's answer (Markdown) after the analyst's edits.
    markdown: str = Field(min_length=1, max_length=400_000)
    title: str | None = Field(default=None, max_length=200)
    # The CAM template (a Data Register .docx). When given, the draft is rendered INSIDE
    # that package — the credit team's styles, fonts, letterhead and page setup.
    template_doc_id: str | None = Field(default=None, max_length=64)


class DraftLetterIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # The letterhead template whose STRUCTURE the draft must follow.
    template_doc_id: str = Field(min_length=1, max_length=64)
    # The completed CAM the figures come from (optional — a letter can draft from the
    # credit note and typed terms alone, with placeholders for the rest).
    cam_doc_id: str | None = Field(default=None, max_length=64)
    credit_note: str | None = Field(default=None, max_length=20_000)
    # Whatever the analyst has ALREADY typed into the terms form — these override the
    # documents (the human's figures win).
    terms: dict[str, Any] | None = None


class StagedDraftIn(BaseModel):
    """Generate CAM, staged: the analyst's documents + the master prompt → a full CAM."""
    model_config = ConfigDict(extra="forbid")
    # Documents ticked for this generation. Documents sent earlier in the conversation
    # are included automatically (the transcript records them).
    # A real credit file runs past 60 (Pulze: 67 on the Register, 73 as submitted) and a
    # document left off is a section written without it.
    source_doc_ids: list[str] = Field(default_factory=list, max_length=150)
    prompt_doc_id: str | None = Field(default=None, max_length=64)
    prompt_text: str | None = Field(default=None, max_length=200_000)
    # The CAM template (rendering only) — never sent to the engine as a source.
    template_doc_id: str | None = Field(default=None, max_length=64)
    # Anything typed but not yet sent — rides as an extra instruction.
    instruction: str | None = Field(default=None, max_length=20_000)
    # Human names for the documents (the UI has them): used in the manifest and in
    # [source: …] tags instead of raw ids.
    doc_titles: dict[str, str] = Field(default_factory=dict, max_length=200)
    # The CAM harness for this draft ("v1" | "v2"); empty = the deployment's
    # WORKFLOWS_CAM_HARNESS. Lets one desk compare the two on the same file.
    harness: str | None = Field(default=None, pattern=r"^v[12]$")
    # v2: signals the analyst sets for this draft, by finding id, each with a reason —
    # {"leverage": {"signal": "AMBER", "note": "includes a promoter loan being converted"}}.
    signal_overrides: dict[str, dict[str, str]] = Field(default_factory=dict, max_length=40)


class FinaliseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=200)
    # The analyst may finish the CAM OUTSIDE the workbench (download the Word template,
    # fill it, upload it to the line). Passing that document's id submits IT to the
    # committee — the in-app draft, if any, is superseded as the committee copy.
    document_id: str | None = Field(default=None, max_length=64)


def mount_cam(app: Any, settings: Any, *, denied: Any, verified_email: Any,
              caller_context: Any, problem: Any) -> None:
    """Register the workbench routes on the orchestrator app (closure style, like the
    rest of the API — the helpers come from create_app)."""

    engine = build_engine(settings)
    critic_engine = build_critic(settings)

    def _critic(http: Any) -> Any:
        """v2's reviewer as a staged-drafter engine, or None (the writer reviews)."""
        if critic_engine is None:
            return None
        return lambda sys, t, **kw: critic_engine.generate(http, sys, t, **kw)

    base = settings.register_base_url.rstrip("/")
    max_doc_chars = int(getattr(settings, "cam_max_doc_chars", 60_000))
    total_budget = int(getattr(settings, "cam_max_total_doc_chars", 450_000))
    docrag_url = (getattr(settings, "docrag_url", "") or "").rstrip("/")

    def _reg_headers(request: Request, caller: Any, who: str,
                     method: str, path: str) -> dict[str, str]:
        headers = {"X-Tenant": request.headers.get("X-Tenant", settings.register_tenant),
                   "X-API-Key": settings.register_api_key}
        if settings.internal_signing_secret and caller is not None and caller.email:
            from evam_backend_core.internal_token import mint_internal_context

            headers["X-Internal-Context"] = mint_internal_context(
                signing_key=settings.internal_signing_secret,
                algorithm=settings.internal_signing_algorithm,
                ttl_seconds=settings.internal_token_ttl_seconds,
                tenant=headers["X-Tenant"], email=caller.email,
                user_id=caller.user_id or caller.email, roles=list(caller.roles),
                report_ids=list(caller.report_ids),
                report_emails=list(caller.report_emails),
                effective_views=caller.effective_views,
                effective_operations=caller.effective_operations,
                decision=caller.decision or "FULL",
                method=method, path=path.split("?", 1)[0])
        else:
            headers["X-User-Email"] = who
            if caller is not None and caller.roles:
                headers["X-User-Roles"] = ",".join(caller.roles)
        return headers

    async def _doc_fetch(request: Request, caller: Any, who: str,
                         doc_id: str) -> tuple[bytes | None, str, str | None]:
        """(blob, content_type, fetch_error) — one read, shared by text extraction
        and the scanned-PDF attachment path."""
        path = f"/v1/documents/{doc_id}/content"
        r = await request.app.state.http.get(
            f"{base}{path}",
            headers=_reg_headers(request, caller, who, "GET", path),
            follow_redirects=True)
        if r.status_code == 404:
            return None, "", "not found on the register"
        if r.status_code >= 300:
            return None, "", f"register refused the read (HTTP {r.status_code})"
        return r.content, r.headers.get("content-type") or "", None

    def _docrag_suffix(ctype: str, blob: bytes) -> str | None:
        """The DocRAG-readable kind of this file, or None (read locally)."""
        if not docrag_url:
            return None
        if is_pdf(ctype, blob):
            return ".pdf"
        if "spreadsheetml" in (ctype or "") or (blob[:2] == b"PK" and b"xl/" in blob[:4096]):
            return ".xlsx"
        # Legacy Excel 97–2003 (CMA workbooks) — only a real OLE2 file; a CSV sent as
        # "application/vnd.ms-excel" is text and stays with the basic reader.
        if blob.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1") and "ms-excel" in (ctype or "").lower():
            return ".xls"
        return image_suffix(ctype, blob)

    async def _extract(request: Request, doc_id: str, blob: bytes,
                       ctype: str) -> tuple[str, str | None, dict[str, Any]]:
        """(text, skip_reason, info). PDFs and spreadsheets go to DocRAG when it is
        configured — OpenDataLoader structure, tables as Markdown, Sarvam OCR for
        scanned pages — everything else (and everything, when DocRAG is down) takes
        the basic in-process pass. ``info`` says which ran and carries DocRAG's
        warnings, so the analyst sees e.g. that a scan had no OCR."""
        suffix = _docrag_suffix(ctype, blob)
        if suffix is None:
            text, reason = extract_text(ctype, blob)
            return text, reason, {"via": "basic"}
        import httpx
        http = getattr(request.app.state, "docrag_http", None) or request.app.state.http
        try:
            r = await http.post(
                f"{docrag_url}/v1/extract",
                files={"file": (f"{doc_id}{suffix}", blob)},
                headers={"X-API-Key": settings.docrag_api_key,
                         "X-Tenant": request.headers.get("X-Tenant", settings.register_tenant)},
                timeout=float(getattr(settings, "docrag_timeout_s", 600.0)))
            failure = None if r.status_code < 300 else f"HTTP {r.status_code}"
        except httpx.HTTPError as exc:
            r, failure = None, type(exc).__name__
        if r is not None and failure is None:
            body = r.json() or {}
            md = markdown_tables(body.get("markdown") or "")
            info = {"via": "docrag", "engines": body.get("extraction_engines") or [],
                    "warnings": body.get("warnings") or [],
                    "doc_type": body.get("doc_type") or "", "pages": body.get("page_count"),
                    "telemetry": body.get("telemetry") or {"cached": body.get("cached")}}
            if md.strip():
                return md, None, info
            if suffix == ".pdf":
                return "", _SCANNED_PDF, info
            if suffix not in (".xlsx",):
                return "", _SCANNED_IMAGE, info
            return "", "no text extracted", info
        text, reason = extract_text(ctype, blob)
        return text, reason, {"via": "basic",
                              "note": f"DocRAG unavailable ({failure}); basic extraction used"}

    async def _kyc_fields(request: Request, doc_id: str, member: str | None, blob: bytes,
                          ctype: str, text: str, info: dict[str, Any]) -> str:
        """For an identity document, Sarvam Extract's read of its fields, each with
        Sarvam's confidence, as a block to add to the document's text — or "".

        OCR text carries no confidence, and one PAN card's text layer read KWOPS2099A for
        KWDPS2099A. The card's own Extract read (0.977) gives the writer, and the
        cross-document PAN check, a second, scored reading. A failed read is noted on the
        document, never silent."""
        if not docrag_url or not getattr(settings, "cam_kyc_fields", True):
            return ""
        suffix = _docrag_suffix(ctype, blob)
        if suffix not in (".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp"):
            return ""
        if int(info.get("pages") or 1) > 2 or not (
                _KYC_TEXT.search(text[:4000]) or _KYC_NAME.search(member or "")):
            return ""
        import httpx
        http = getattr(request.app.state, "docrag_http", None) or request.app.state.http
        try:
            r = await http.post(
                f"{docrag_url}/v1/fields", files={"file": (f"{doc_id}{suffix}", blob)},
                data={"kind": "kyc"},
                headers={"X-API-Key": settings.docrag_api_key,
                         "X-Tenant": request.headers.get("X-Tenant", settings.register_tenant)},
                timeout=float(getattr(settings, "docrag_timeout_s", 600.0)))
            failure = None if r.status_code < 300 else f"HTTP {r.status_code}"
        except httpx.HTTPError as exc:
            r, failure = None, type(exc).__name__
        if r is None or failure is not None:
            info.setdefault("warnings", []).append(
                f"identity fields not read by Sarvam Extract ({failure})")
            return ""
        body = r.json() or {}
        record_fields(doc_id=doc_id, telemetry=body.get("telemetry"))
        notes = body.get("annotations") or {}
        lines = [f"- {_KYC_LABELS.get(k, k)}: {v} (confidence {float((notes.get(k) or {}).get('confidence') or 0):.2f})"
                 for k, v in (body.get("fields") or {}).items()
                 if v not in (None, "") and k in _KYC_LABELS]
        if not lines:
            return ""
        info["kyc_fields"] = {k: v for k, v in (body.get("fields") or {}).items() if v}
        return ("\n\n[Identity fields as read by Sarvam Extract from this document, with "
                "Sarvam's confidence (0 to 1)]\n" + "\n".join(lines))

    async def _read_docs(request: Request, caller: Any, who: str,
                         doc_ids: list[str]) -> list[dict[str, Any]]:
        """Fetch + extract several documents CONCURRENTLY (bounded), in input order.
        Each row: doc_id, key, member, blob, ctype, text, reason (skip reason or None),
        info. A zip on the Register is opened here and each file in it becomes a row of
        its own — ``member`` is its path inside, ``key`` ("<doc_id>#n") tells the rows
        of one archive apart — so the borrower's folders are read, not refused. A file
        in a zip that is byte-identical to one already read is read once."""
        import asyncio as _asyncio
        import hashlib as _hashlib

        gate = _asyncio.Semaphore(4)

        async def read(doc_id: str, key: str, member: str | None, blob: bytes,
                       ctype: str) -> dict[str, Any]:
            async with gate:
                text, reason, info = await _extract(request, doc_id, blob, ctype)
                if text.strip():
                    text += await _kyc_fields(request, doc_id, member, blob, ctype, text, info)
            info["figures"] = record_document(
                doc_id=key, fmt=doc_format(ctype, blob), via=info.get("via", "basic"),
                ok=bool(text.strip()), telemetry=info.get("telemetry"), reason=reason or "")
            return {"doc_id": doc_id, "key": key, "member": member, "blob": blob,
                    "ctype": ctype, "text": text, "reason": reason, "info": info}

        async def one(doc_id: str) -> list[dict[str, Any]]:
            async with gate:
                blob, ctype, err = await _doc_fetch(request, caller, who, doc_id)
            if err is not None or blob is None:
                return [{"doc_id": doc_id, "key": doc_id, "member": None, "blob": None,
                         "ctype": "", "text": "", "reason": err or "empty", "info": {}}]
            if not is_zip("", ctype, blob):
                return [await read(doc_id, doc_id, None, blob, ctype)]
            members, skips = unpack_zip(blob, doc_id)
            rows: list[dict[str, Any]] = [
                {"doc_id": doc_id, "key": f"{doc_id}#s{n}", "member": s["member"],
                 "blob": None, "ctype": "", "text": "", "reason": s["reason"], "info": {}}
                for n, s in enumerate(skips)]
            rows += await _asyncio.gather(*(read(doc_id, f"{doc_id}#{n}", m.name, m.data,
                                                 m.ctype) for n, m in enumerate(members)))
            return rows or [{"doc_id": doc_id, "key": doc_id, "member": None, "blob": None,
                             "ctype": "", "text": "", "reason": "the zip holds no files",
                             "info": {}}]

        rows = [r for group in await _asyncio.gather(*(one(d) for d in doc_ids))
                for r in group]
        seen: dict[str, dict[str, Any]] = {}
        for r in rows:
            if r["blob"] is None:
                continue
            first = seen.setdefault(_hashlib.sha256(r["blob"]).hexdigest(), r)
            if first is not r and (r["member"] or first["member"]):
                r.update(blob=None, text="", dup_of=first, reason=(
                    f"the same file as {first['doc_id']}"
                    + (f" / {first['member']}" if first["member"] else "") + " — read once"))
        return rows

    def _row_label(row: dict[str, Any], name: str | None = None) -> str:
        """How a read row is named to the engine and the analyst: the document, and for
        a file inside a zip its path there ("Bank Statements.zip / Kotak/April.pdf")."""
        base = name or row["doc_id"]
        return f"{base} / {row['member']}" if row.get("member") else base

    def _budgeted(text: str, used: int) -> tuple[str, str | None]:
        """Apply the per-document and per-request limits; (text, note)."""
        note = None
        if len(text) > max_doc_chars:
            text, note = text[:max_doc_chars], f"truncated to {max_doc_chars} characters"
        room = total_budget - used
        if len(text) > room:
            text = text[:max(room, 0)]
            note = ("over this request's total document budget — "
                    + ("truncated" if text else "left out") + f" ({total_budget} characters)")
        return text, note

    def _scan_reason(info: dict[str, Any], what: str = "scanned PDF") -> str:
        if info.get("via") == "docrag":
            detail = "; ".join(w for w in info.get("warnings") or [] if "Sarvam" in w)
            return (f"{what} — OCR produced no text"
                    + (f" ({detail})" if detail else
                       " (set SARVAM_API_KEY on DocRAG to read scans)"))
        return ("scanned PDF — " + (
            "over the attachment limits for one draft" if engine.supports_documents else
            "this engine cannot read scans; configure DocRAG with Sarvam OCR "
            "(WORKFLOWS_DOCRAG_URL + SARVAM_API_KEY)"))

    def _why(reason: str | None, info: dict[str, Any]) -> str | None:
        """A skip reason the analyst can act on."""
        if reason == _SCANNED_PDF:
            return _scan_reason(info)
        if reason == _SCANNED_IMAGE:
            return _scan_reason(info, "image")
        return reason

    async def _doc_text(request: Request, caller: Any, who: str,
                        doc_id: str) -> tuple[str, str | None]:
        """(text, skip_reason). Text-like content comes back whole (bounded);
        formats with no extractor are skipped WITH the reason."""
        rows = await _read_docs(request, caller, who, [doc_id])
        if len(rows) != 1 or rows[0]["member"]:
            return "", "a zip archive — pick the document itself, not the archive"
        [row] = rows
        text, reason = row["text"], row["reason"]
        if reason is not None:
            return "", _why(reason, row["info"])
        if len(text) > max_doc_chars:
            return text[:max_doc_chars], f"truncated to {max_doc_chars} characters"
        return text, None

    def _pdf_block(blob: bytes) -> dict[str, Any]:
        import base64

        return {"type": "document",
                "source": {"type": "base64", "media_type": "application/pdf",
                           "data": base64.b64encode(blob).decode("ascii")}}

    async def _scan_blocks(request: Request, caller: Any, who: str,
                           doc_ids: list[str]) -> list[dict[str, Any]]:
        """Document blocks for the SCANNED PDFs among doc_ids — the files an engine
        with visual PDF support reads itself. Bounded; failures drop silently here
        because the caller already reported each document's fate at generate time."""
        blocks: list[dict[str, Any]] = []
        for doc_id in doc_ids:
            if len(blocks) >= _PDF_ATTACH_MAX_DOCS:
                break
            blob, ctype, err = await _doc_fetch(request, caller, who, doc_id)
            if err is not None or not blob or not is_pdf(ctype, blob):
                continue
            if len(blob) > _PDF_ATTACH_MAX_BYTES:
                continue
            _text, reason = extract_text(ctype, blob)
            if reason == _SCANNED_PDF:
                blocks.append(_pdf_block(blob))
        return blocks

    async def _deal_context(request: Any, caller: Any, who: str,
                            lending_id: str) -> tuple[str, dict[str, Any] | None]:
        """(the borrower and the line as the Register holds them, the entity row), read
        AS the caller (a role that cannot see the entity gets no entity facts). Plain
        "field: value" lines; empty fields are left out, an unreadable record is named."""
        import httpx

        async def read(path: str) -> dict[str, Any] | None:
            try:
                r = await request.app.state.http.get(
                    f"{base}{path}", headers=_reg_headers(request, caller, who, "GET", path))
            except httpx.HTTPError:
                return None
            body = r.json() if r.status_code < 300 else None
            return body if isinstance(body, dict) else None

        def lines(label: str, row: dict[str, Any] | None, keep: tuple[str, ...]) -> list[str]:
            if row is None:
                return [f"{label}: not readable on the Register"]
            out = [f"{label}:"]
            for k in keep:
                v = row.get(k)
                if v not in (None, "", [], {}):
                    out.append(f"  {k}: {str(v)[:600]}")
            return out

        line = await read(f"/v1/lending/{lending_id}")
        parts = lines("Lending line", line, _LENDING_FIELDS)
        entity = None
        if line and line.get("entity_id"):
            entity = await read(f"/v1/entities/{line['entity_id']}")
            parts += lines("Borrower (entity)", entity, _ENTITY_FIELDS)
            if entity is not None:
                entity = {**entity, "id": entity.get("id") or line["entity_id"]}
        if line and line.get("deal_id"):
            parts += lines("Deal", await read(f"/v1/deals/{line['deal_id']}"), _DEAL_FIELDS)
        parts.append("Facility rate, tenor, availability and security are NOT stored on the "
                     "Register before sanction: take them from the documents or the "
                     "analyst's instructions, else write 'not on record'.")
        return "\n".join(parts), entity

    async def _public_context(request: Any, caller: Any, who: str,
                              entity: dict[str, Any] | None) -> str:
        """What PRISM itself holds from public sources, for the public-checks log:

        * Tracxn's filings for the borrower's CIN, read AS the caller and from the
          CACHE ONLY — a paid fetch is always someone's decision (the 360's Fetch);
        * PULSE's news on the firm and its board (last 12 months), each headline
          checked to actually name them.

        Each source says what it is and when it was fetched, so a check can cite it;
        an unavailable source is named, never filled in."""
        import httpx

        from app.risk_grade import _VERDICT, mentions, name_core

        if entity is None:
            return ""
        out: list[str] = []
        board: list[str] = []
        path = "/v1/panorama/financials"
        try:
            r = await request.app.state.http.get(
                f"{base}{path}", params={"entity_id": str(entity.get("id")),
                                         "cached_only": "true"},
                headers=_reg_headers(request, caller, who, "GET", path))
            tx = r.json() if r.status_code < 300 else None
            tx_note = None if r.status_code < 300 else f"HTTP {r.status_code}"
        except (httpx.HTTPError, ValueError) as exc:
            tx, tx_note = None, exc.__class__.__name__
        if not isinstance(tx, dict) or not tx.get("resolved"):
            why = (tx or {}).get("note") if isinstance(tx, dict) else None
            if tx_note == "HTTP 409" and not why:
                why = "not configured on this deployment, or no CIN on the borrower's record"
            out.append(f"Tracxn (company filings): not available — {why or tx_note or 'no answer'}"
                       ". Nothing from Tracxn can verify a check on this draft.")
        else:
            fetched = str(tx.get("fetched_at") or "")[:10]
            le = tx.get("legal_entity") or {}
            out.append(f"Tracxn (company filings, CIN {tx.get('cin')}, fetched {fetched}):")
            out.append(f"  legal entity: {le.get('name')} · incorporated {le.get('incorporated')}"
                       f" · status {le.get('status')}")
            board = [str(m.get("name")) for m in tx.get("board") or [] if m.get("name")]
            if board:
                out.append("  board: " + "; ".join(
                    f"{m.get('name')} ({m.get('designation') or '—'}, since {m.get('since') or '—'})"
                    for m in (tx.get("board") or [])[:12]))
            holders = tx.get("shareholders") or []
            if holders:
                out.append("  shareholders: " + "; ".join(
                    f"{h.get('name')} {h.get('pct')}%" for h in holders[:10]))
            for key, label in (("revenue", "revenue"), ("ebitda", "EBITDA"),
                               ("net_profit", "net profit")):
                pts = ((tx.get("series") or {}).get(key) or {}).get("points") or []
                unit = ((tx.get("series") or {}).get(key) or {}).get("unit") or "unit as filed"
                if pts:
                    out.append(f"  {label} ({unit}, as filed — not converted): " + "; ".join(
                        f"{p.get('fy') or p.get('year')}: {p.get('value')}" for p in pts[-4:]))
        since = (_dt.date.today() - _dt.timedelta(days=365)).isoformat()
        # Who the news is about: every name the firm goes by (legal, trading, the news
        # names an analyst set) and its people (the Register's key people, then the
        # board). The CAM used to search one name and, with no Tracxn board for a
        # partnership, nobody — so it found nothing, or a namesake.
        firm_names = list(dict.fromkeys(
            str(n).strip() for n in [entity.get("legal_name"), entity.get("display_name"),
                                     *(entity.get("news_aliases") or [])]
            if str(n or "").strip()))
        people: list[tuple[str, str]] = []
        for p in [*(entity.get("key_people") or []), *({"name": b} for b in board)]:
            name = str((p.get("name") if isinstance(p, dict) else p) or "").strip()
            role = str(p.get("role") or "").strip() if isinstance(p, dict) else ""
            if name and all(name.casefold() != n.casefold() for n, _r in people):
                people.append((name, role))
        people = people[:6]
        # What the monitor already found and filed — searched under these names AND
        # checked (the firm named with its city or sector, a person with the firm, the
        # evidence read) — and what the desk did not dismiss. The cleanest news PRISM has.
        filed, filed_note = await _monitor_findings(request, caller, who,
                                                    str(entity.get("id") or ""), since)
        if filed_note:
            out.append(f"PULSE monitor findings (Register): {filed_note}")
        elif filed:
            out.append(f"PULSE monitor findings filed in the Register (last 12 months, "
                       f"{len(filed)}; checked by the monitor to be about the firm or its "
                       "people; dismissed ones left out):")
            out += [f"  - {line}" for _t, line in filed[:25]]
        else:
            out.append("PULSE monitor findings (Register): none filed for this firm in the "
                       "last 12 months.")
        # Studio's public-record agents: GST, EPFO, EPR, courts, CERSAI, customers … each
        # with its status and source; a check left for a person is named as not performed.
        out += await _public_record(request, caller, who, str(entity.get("id") or ""))
        pulse_url = (getattr(settings, "pulse_url", "") or "").rstrip("/")
        if not pulse_url:
            out.append("PULSE (live news search): not configured on this deployment.")
        elif firm_names:
            items: list[str] = []
            seen: set[str] = {t for t, _line in filed}
            failed = 0
            terms = [(name_core(n) or n, n, False) for n in firm_names]
            terms = list({t[0]: t for t in terms}.values())
            terms += [(n, n, True) for n, _r in people]
            roles = dict(people)
            for term, about, person in terms:
                try:
                    r = await request.app.state.http.get(
                        f"{pulse_url}/v1/news/search",
                        params={"q": f'"{term}"', "from": since, "limit": 20},
                        headers={"X-API-Key": getattr(settings, "pulse_api_key", "")},
                        timeout=60.0)
                    arts = (r.json() or {}).get("articles", []) if r.status_code < 300 else None
                except (httpx.HTTPError, ValueError):
                    arts = None
                if arts is None:
                    failed += 1
                    continue
                for a in arts:
                    title = str(a.get("headline") or a.get("title") or "").strip()
                    if not title or title.lower() in seen or not mentions(title, about,
                                                                          person=person):
                        continue
                    seen.add(title.lower())
                    sev = str(a.get("severity") or "").upper()
                    subject = f"{roles[about]} {about}" if roles.get(about) else about
                    items.append(f"  - {a.get('when') or '?'} · {title} — {a.get('source') or '?'}"
                                 f" · PULSE verdict {sev or 'untagged'}"
                                 f" ({_VERDICT.get(sev, '—')})"
                                 + (f" · about {subject}" if person else f" · matched '{about}'"))
            if failed == len(terms):
                out.append("PULSE (live news search): unreachable — not checked.")
            else:
                searched = "; ".join(firm_names) + (
                    " · people: " + "; ".join(f"{n} ({r})" if r else n for n, r in people)
                    if people else " · no key people on the Register")
                out.append(f"PULSE (live news search, last 12 months, as of "
                           f"{_dt.date.today()}; searched under {searched}; a headline is "
                           "kept only when it names the firm, or a person by full name):")
                out += items[:25] or ["  none found"]
        # The industry's own news — the credit team asked for "industry article checks
        # before describing data points": the borrower's sector, last six months, as
        # context for the industry section (never evidence about the borrower).
        sector = str(entity.get("sub_sector") or entity.get("sector") or "").strip()
        if pulse_url and sector:
            try:
                r = await request.app.state.http.get(
                    f"{pulse_url}/v1/news/search",
                    params={"q": f"{sector} India",
                            "from": (_dt.date.today() - _dt.timedelta(days=182)).isoformat(),
                            "limit": 10},
                    headers={"X-API-Key": getattr(settings, "pulse_api_key", "")},
                    timeout=60.0)
                arts = (r.json() or {}).get("articles", []) if r.status_code < 300 else None
            except (httpx.HTTPError, ValueError):
                arts = None
            if arts is None:
                out.append(f"Industry news ({sector}): PULSE unreachable — not checked.")
            else:
                heads = list(dict.fromkeys(
                    f"  - {a.get('when') or '?'} · {str(a.get('headline') or a.get('title'))
                                                    .strip()} — {a.get('source') or '?'}"
                    for a in arts if str(a.get("headline") or a.get("title") or "").strip()))
                out.append(f"Industry news ({sector}, last 6 months — context for the industry "
                           "analysis, not facts about this borrower):")
                out += heads[:10] or ["  none found"]
        out.append("Reading the news: a story is evidence only of what it reports — an "
                   "allegation is not a finding, a namesake is not the borrower, and a "
                   "sector story is context, not a fact about this firm.")
        return "\n".join(out)

    async def _public_record(request: Any, caller: Any, who: str, entity_id: str) -> list[str]:
        """The public-record dossier the Studio agents (and the people they handed
        portals to) saved for this firm, read AS the caller."""
        from app.public_record import saved_lines

        return await saved_lines(
            request.app.state.http, base,
            lambda method, path: _reg_headers(request, caller, who, method, path), entity_id)

    async def _monitor_findings(request: Any, caller: Any, who: str, entity_id: str,
                                since: str) -> tuple[list[tuple[str, str]], str | None]:
        """((title, line) for each News / Regulatory row the PULSE monitor filed for this
        firm in the window, newest first; note) — read AS the caller, so the Register's
        RBAC decides; rows the desk dismissed are left out."""
        import httpx

        if not entity_id:
            return [], "no entity on the Register"
        path = "/v1/external-intelligence"
        rows: list[dict[str, Any]] = []
        cursor: str | None = None
        while len(rows) < 300:
            q = {"entity_id": entity_id, "limit": 100, **({"cursor": cursor} if cursor else {})}
            try:
                r = await request.app.state.http.get(
                    f"{base}{path}", params=q,
                    headers=_reg_headers(request, caller, who, "GET", path))
            except httpx.HTTPError as exc:
                return [], f"unreachable ({exc.__class__.__name__})"
            if r.status_code >= 300:
                return [], f"not readable (HTTP {r.status_code})"
            body = r.json() or {}
            rows += body.get("items", []) if isinstance(body, dict) else body
            cursor = body.get("next_cursor") if isinstance(body, dict) else None
            if not cursor:
                break
        return monitor_lines(rows, since), None

    async def _open_report(request: Request, caller: Any, who: str,
                           lending_id: str) -> dict[str, Any] | None:
        """The line's current Draft/Returned CAM, or None."""
        path = "/v1/internal/cam-reports"
        r = await request.app.state.http.get(
            f"{base}{path}", params={"lending_id": lending_id},
            headers=_reg_headers(request, caller, who, "GET", path))
        if r.status_code >= 300:
            return None
        rows = r.json() or []
        live = [x for x in rows if x.get("status") in ("Draft", "Returned")]
        return live[-1] if live else None

    async def _record_turn(request: Request, caller: Any, who: str, report_id: str,
                           role: str, content: str, draft: str | None = None) -> None:
        path = f"/v1/internal/cam-reports/{report_id}/turns"
        body: dict[str, Any] = {"role": role, "content": content}
        if draft is not None:
            body["draft_md"] = draft
        r = await request.app.state.http.post(
            f"{base}{path}", json=body,
            headers=_reg_headers(request, caller, who, "POST", path))
        if r.status_code >= 300:
            raise RuntimeError(f"the register refused the workbench turn "
                               f"(HTTP {r.status_code}): {r.text[:300]}")

    async def _file_draft(request: Request, caller: Any, who: str, lending_id: str,
                          report: dict[str, Any], draft: str) -> dict[str, Any]:
        """Put a CAM draft PRISM has just written in the company's Cipher › CAM folder, as a
        Word file (release 429). Until now a draft lived only in the workbench until it was
        finalised, and the folder made for it stayed empty for every CAM still in work.
        Filed as the person who generated it. A draft that cannot be filed is still the
        workbench's draft: the reason goes back beside it, the generation is never failed."""
        version = report.get("report_version")
        now = _dt.datetime.now(_dt.UTC)
        title = f"CAM v{version} draft – {now:%d %b %Y}"
        try:
            blob = markdown_to_docx(draft, None, cam=True)
            up_path = f"/v1/lending/{lending_id}/documents/upload"
            up = await request.app.state.http.post(
                f"{base}{up_path}",
                files={"file": (f"CAM v{version} draft - {now:%Y-%m-%d %H%M}.docx", blob,
                                "application/vnd.openxmlformats-officedocument."
                                "wordprocessingml.document")},
                data={"section": "Sanction", "title": title, "doc_type": "CAM", "status": "On File"},
                headers=_reg_headers(request, caller, who, "POST", up_path))
        except Exception as exc:  # noqa: BLE001 — the draft itself is safe in the workbench
            _tlog.warning("cam_draft_not_filed lending=%s error=%s", lending_id, exc)
            return {"filed_document": None,
                    "filed_note": f"not filed in Cipher › CAM ({type(exc).__name__})"}
        if up.status_code == 409:               # the very same file is there already
            return {"filed_document": None, "filed_note": None}
        if up.status_code >= 300:
            _tlog.warning("cam_draft_not_filed lending=%s http=%s", lending_id, up.status_code)
            return {"filed_document": None,
                    "filed_note": "not filed in Cipher › CAM (the Register answered "
                                  f"HTTP {up.status_code})"}
        try:
            return {"filed_document": str((up.json() or {}).get("id") or "") or None, "filed_note": None}
        except ValueError:
            return {"filed_document": None, "filed_note": None}

    @app.get("/v1/cam/doc-text", tags=["CAM"],
             summary="What the engine will actually read from one document")
    async def cam_doc_text(doc_id: str, request: Request) -> Any:
        """The extracted text of a Data Register document — the workbench shows it so
        the analyst can SEE what goes to the engine (and copy it if they want to work
        outside). A document with no extractable text answers with the reason instead;
        a scanned PDF says it will be attached visually."""
        if (resp := denied(request.headers.get("X-API-Key"))) is not None:
            return resp
        who, err = await verified_email(request, "")
        if err is not None:
            return err
        caller, _ = caller_context(request, who)
        blob, ctype, fetch_err = await _doc_fetch(request, caller, who, doc_id)
        if fetch_err is not None:
            return problem(404, "Not found", f"Document {doc_id!r}: {fetch_err}")
        text, reason, info = await _extract(request, doc_id, blob or b"", ctype)
        truncated = len(text) > max_doc_chars
        out: dict[str, Any] = {"doc_id": doc_id, "content_type": ctype,
                               "text": text[:max_doc_chars], "truncated": truncated,
                               "via": info.get("via", "basic")}
        if info.get("warnings"):
            out["warnings"] = info["warnings"]
        if info.get("note"):
            out["note"] = info["note"]
        if reason is not None:
            attachable = reason == _SCANNED_PDF and engine.supports_documents
            out["reason"] = (reason if attachable or reason != _SCANNED_PDF
                             else _scan_reason(info))
            out["attachable"] = attachable
        return out

    # A filed letter is IMMUTABLE, so its extraction is too: the first read (the
    # sanction-terms dialog fires one the moment the letter uploads) computes and
    # CACHES per document; every later read — the CP checklist's "Read CP
    # conditions", another user, another session — answers in milliseconds from
    # here. Concurrent reads of the same document share ONE engine call. In-memory
    # by design: a service restart merely recomputes on the next click.
    _extract_cache: dict[str, tuple[float, dict]] = {}
    _extract_inflight: dict[str, Any] = {}
    _EXTRACT_TTL_S = 24 * 3600

    @app.post("/v1/cam/extract-terms", tags=["CAM"],
              summary="Read CP / CS / covenants OUT of a sanction letter (engine-parsed)")
    async def cam_extract_terms(payload: ExtractTermsIn, request: Request) -> Any:
        """The signed sanction letter already lists the Conditions Precedent, the
        Conditions Subsequent (with timelines) and the Reporting Covenants — nobody
        should re-type them into the terms form. The engine reads the letter and hands
        back the three lists as data; the analyst reviews and saves. Everything stays
        checkable: the response names the engine, and the analyst edits before seeding."""
        if (resp := denied(request.headers.get("X-API-Key"))) is not None:
            return resp
        who, err = await verified_email(request, "")
        if err is not None:
            return err
        caller, _ = caller_context(request, who)

        import asyncio as _asyncio
        import time as _time
        cache_key = str(payload.doc_id)
        hit = _extract_cache.get(cache_key)
        if hit and (_time.monotonic() - hit[0]) < _EXTRACT_TTL_S:
            return {**hit[1], "cached": True}
        pending = _extract_inflight.get(cache_key)
        if pending is not None:
            # someone is already reading this letter — share their answer
            try:
                result = await _asyncio.shield(pending)
                return {**result, "cached": True}
            except Exception:  # noqa: BLE001 — their failure; run our own read below
                pass
        fut: Any = _asyncio.get_event_loop().create_future()
        _extract_inflight[cache_key] = fut

        blob, ctype, fetch_err = await _doc_fetch(request, caller, who, payload.doc_id)
        if fetch_err is not None:
            _extract_inflight.pop(cache_key, None)
            if not fut.done():
                fut.set_exception(RuntimeError(str(fetch_err)))
            return problem(404, "Not found", f"Document {payload.doc_id!r}: {fetch_err}")
        text, reason, _info = await _extract(request, payload.doc_id, blob or b"", ctype)
        content: Any
        instruction = (
            "Read the sanction letter above (and the credit note, when given) and "
            "extract the sanction exactly as stated. Respond with ONLY a JSON object, "
            "no prose, shaped:\n"
            '{"cp_items": ["<each Condition Precedent, one short line>"],\n'
            ' "cs_items": [{"label": "<Condition Subsequent>", "timeline": "<as stated>"}],\n'
            ' "covenants": [{"name": "<reporting covenant>", '
            '"frequency": "Monthly|Quarterly|SemiAnnual|Annual", '
            '"timeline": "<as stated>"}],\n'
            ' "terms": {"amount_cr": <number, in ₹ crore>, '
            '"rate_kind": "Fixed|Floating", "rate_pct": <number>, '
            '"spread_pct": <number or null>, "tenor_months": <integer>, '
            '"emi_amount": <number or null>, "repayment_start": "YYYY-MM-DD or null", '
            '"day_count": "365|360", "penal_rate_pct": <number or null>, '
            '"moratorium_months": <integer or null>, '
            '"schedule_kind": "EMI|Bullet|Custom"}}\n'
            "Frequency: infer from the stated timeline (monthly→Monthly, quarter→"
            "Quarterly, half-year→SemiAnnual, annual→Annual); default Monthly. "
            "CLASSIFICATION — letters name these sections differently, so classify by "
            "NATURE, not by heading: cp_items are ONE-TIME conditions to satisfy "
            "BEFORE disbursement (whether headed 'Conditions Precedent', "
            "'Pre-disbursement conditions', 'Terms and Conditions', or just listed); "
            "cs_items are one-time conditions allowed AFTER disbursement with a "
            "stated timeline; covenants are ONLY the ONGOING, RECURRING obligations "
            "(periodic reporting, ratio maintenance like DSCR/FACR, insurance "
            "renewal). A one-time act is NEVER a covenant — when in doubt between a "
            "CP and a covenant, a condition without a recurring frequency is a CP. "
            "A typical sanction letter yields several cp_items; an empty cp_items "
            "list is almost always a misclassification — re-check before answering. "
            "GROUNDING: every item must correspond to a clause actually written in "
            "the letter — one listed clause yields ONE item (split only when a "
            "single clause plainly names distinct obligations), and the total item "
            "count across the three lists should track the letter's own "
            "enumeration, never exceed it by padding or paraphrase variants. "
            "In terms, use null for anything the documents do not state. Do not invent "
            "conditions or figures that are not in the documents.")
        extra = (f"\n\n===== CREDIT NOTE (committee approval) =====\n"
                 f"{payload.credit_note[:20_000]}" if payload.credit_note else "")
        if text.strip():
            content = (f"===== SANCTION LETTER =====\n{text[:max_doc_chars]}"
                       f"{extra}\n\n{instruction}")
        elif (reason == _SCANNED_PDF and engine.supports_documents and blob
              and len(blob) <= _PDF_ATTACH_MAX_BYTES):
            content = [_pdf_block(blob), {"type": "text", "text": extra + "\n\n" + instruction
                                          if extra else instruction}]
        else:
            _extract_inflight.pop(cache_key, None)
            if not fut.done():
                fut.set_exception(RuntimeError("unreadable letter"))
            why = _why(reason, _info)
            return problem(422, "Validation failed",
                           f"The letter could not be read{f' ({why})' if why else ''} "
                           "— enter the conditions by hand.")
        _SYSTEM = ("You extract structured data from credit documents. You answer with "
                   "JSON only — no commentary, no code fences.")
        try:
            reply = await engine.generate(
                request.app.state.http, _SYSTEM,
                [{"role": "user", "content": content}])
        except Exception as exc:  # noqa: BLE001 — vendor errors surface as text
            _extract_inflight.pop(cache_key, None)
            if not fut.done():
                fut.set_exception(RuntimeError(str(exc)))
            return problem(502, "Extraction failed", str(exc))
        import json as _json
        import re as _re

        def _parse(raw: str) -> dict:
            mm = _re.search(r"\{.*\}", raw, _re.DOTALL)
            try:
                return _json.loads(mm.group(0)) if mm else {}
            except ValueError:
                return {}

        data = _parse(reply)
        # A sanction letter with ZERO conditions precedent is almost always a
        # misclassification (everything swept into covenants) — the field hit it
        # three letters running. One corrective re-ask, only in that case: the
        # model is shown its own answer and told to re-split by nature.
        if (not (data.get("cp_items") or [])
                and (data.get("covenants") or data.get("cs_items"))):
            try:
                reply2 = await engine.generate(
                    request.app.state.http, _SYSTEM,
                    [{"role": "user", "content": content},
                     {"role": "assistant", "content": reply},
                     {"role": "user", "content":
                      "Your answer has an empty cp_items list, which is almost "
                      "certainly wrong for a sanction letter. Re-read the letter: "
                      "every ONE-TIME act required before disbursement is a CP even "
                      "when it sits under a generic 'Terms and Conditions' heading "
                      "or reads like documentation/security/fee work. Keep in "
                      "covenants ONLY genuinely recurring periodic obligations. "
                      "Answer again with the SAME JSON shape, complete."}])
                data2 = _parse(reply2)
                if data2.get("cp_items"):
                    data = data2
            except Exception:  # noqa: BLE001 — the first answer stands
                pass
        # CLAMPED to the register's own schema limits (covenant name 200, labels
        # 1000) — a letter whose clause runs long must never wedge the save with a
        # 422 the user cannot fix from the dialog.
        cp = [str(x).strip()[:1000] for x in (data.get("cp_items") or []) if str(x).strip()]
        cs = [({"label": str(x.get("label") or "").strip()[:1000],
                **({"timeline": str(x.get("timeline")).strip()[:200]} if x.get("timeline") else {})}
               if isinstance(x, dict) else {"label": str(x).strip()[:1000]})
              for x in (data.get("cs_items") or [])]
        cs = [x for x in cs if x["label"]]
        freq_ok = {"Monthly", "Quarterly", "SemiAnnual", "Annual"}
        cov = []
        for x in (data.get("covenants") or []):
            if not isinstance(x, dict) or not str(x.get("name") or "").strip():
                continue
            f = str(x.get("frequency") or "").strip()
            cov.append({"name": str(x["name"]).strip()[:200],
                        "frequency": f if f in freq_ok else "Monthly",
                        **({"timeline": str(x.get("timeline")).strip()[:200]}
                           if x.get("timeline") else {})})
        # The NUMERIC terms — validated field by field, null for anything unstated.
        terms_in = data.get("terms")
        raw_terms: dict[str, Any] = terms_in if isinstance(terms_in, dict) else {}
        terms: dict[str, Any] = {}

        def _num(key: str, lo: float, hi: float) -> None:
            v = raw_terms.get(key)
            if isinstance(v, (int, float)) and lo <= float(v) <= hi:
                terms[key] = float(v)

        _num("amount_cr", 0.0001, 1_000_000)
        _num("rate_pct", 0, 100)
        _num("spread_pct", 0, 100)
        _num("emi_amount", 0.0000001, 10**12)
        _num("penal_rate_pct", 0, 100)
        for key, hi in (("tenor_months", 600), ("moratorium_months", 120)):
            v = raw_terms.get(key)
            if isinstance(v, (int, float)) and 0 <= int(v) <= hi:
                terms[key] = int(v)
        for key, allowed in (("rate_kind", {"Fixed", "Floating"}),
                             ("day_count", {"365", "360"}),
                             ("schedule_kind", {"EMI", "Bullet", "Custom"})):
            v = str(raw_terms.get(key) or "").strip()
            if v in allowed:
                terms[key] = v
        rs = str(raw_terms.get("repayment_start") or "").strip()
        if _re.fullmatch(r"\d{4}-\d{2}-\d{2}", rs):
            terms["repayment_start"] = rs

        if not (cp or cs or cov or terms):
            _extract_inflight.pop(cache_key, None)
            if not fut.done():
                fut.set_exception(RuntimeError("extraction yielded nothing"))
            return problem(422, "Extraction failed",
                           "The engine did not return usable lists from this letter — "
                           "enter the conditions by hand (the offline stub engine "
                           "cannot parse documents).")
        result = {"engine": engine.name, "cp_items": cp, "cs_items": cs,
                  "covenants": cov, "terms": terms}
        _extract_cache[cache_key] = (_time.monotonic(), result)
        _extract_inflight.pop(cache_key, None)
        if not fut.done():
            fut.set_result(result)
        return result

    @app.post("/v1/cam/{lending_id}/generate", status_code=201, tags=["CAM"],
              summary="Draft a CAM from selected documents + the prompt doc")
    async def cam_generate(lending_id: str, payload: GenerateIn,
                           request: Request) -> Any:
        if (resp := denied(request.headers.get("X-API-Key"))) is not None:
            return resp
        who, err = await verified_email(request, "")
        if err is not None:
            return err
        caller, _ = caller_context(request, who)

        # The brief comes from the credit team — a prompt DOCUMENT or TYPED text; the
        # workbench never invents one. Refuse without either.
        if payload.prompt_text and payload.prompt_text.strip():
            prompt_text = payload.prompt_text
        elif payload.prompt_doc_id:
            prompt_text, skip = await _doc_text(request, caller, who, payload.prompt_doc_id)
            if not prompt_text.strip():
                return problem(422, "Validation failed",
                               f"The prompt document could not be read"
                               f"{f' ({skip})' if skip else ''} — the workbench drafts only "
                               "from the credit team's own prompts.")
        else:
            return problem(422, "Validation failed",
                           "Pick a prompt document or type the drafting brief — the "
                           "workbench drafts only from the credit team's own prompts.")

        included: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        parts: list[str] = []
        attachments: list[dict[str, Any]] = []
        used = 0
        for row in await _read_docs(request, caller, who, payload.source_doc_ids):
            doc_id, blob, reason, info = row["doc_id"], row["blob"], row["reason"], row["info"]
            label = _row_label(row)
            inside = {"file": row["member"]} if row["member"] else {}
            if blob is None:
                skipped.append({"doc_id": doc_id, **inside, "reason": reason})
                continue
            text = row["text"]
            if text.strip():
                text, note = _budgeted(text, used)
                if not text:
                    skipped.append({"doc_id": doc_id, **inside, "reason": note})
                    continue
                used += len(text)
                notes = [n for n in (note, info.get("note")) if n]
                included.append({"doc_id": doc_id, **inside, "via": info.get("via", "basic"),
                                 **({"note": "; ".join(notes)} if notes else {}),
                                 **({"warnings": info["warnings"]}
                                    if info.get("warnings") else {})})
                parts.append(f"\n\n===== DOCUMENT {label} =====\n{text}")
                continue
            # A SCAN has no text layer — but an engine with visual PDF support reads
            # the file itself, so hand it over instead of refusing.
            if (reason == _SCANNED_PDF and engine.supports_documents and blob
                    and len(blob) <= _PDF_ATTACH_MAX_BYTES
                    and len(attachments) < _PDF_ATTACH_MAX_DOCS):
                attachments.append(_pdf_block(blob))
                included.append({"doc_id": doc_id, **inside,
                                 "note": "scanned PDF — attached for the engine to read"})
                continue
            skipped.append({"doc_id": doc_id, **inside,
                            "reason": _why(reason, info) or "empty"})
        if not included:
            return problem(422, "Validation failed",
                           "None of the selected documents could be read — "
                           + "; ".join(f"{s['doc_id']}: {s['reason']}" for s in skipped))

        # Open the register's CAM version (one Draft at a time — the register enforces it).
        path = "/v1/internal/cam-reports"
        opened = await request.app.state.http.post(
            f"{base}{path}",
            json={"lending_id": lending_id, "deal_id": payload.deal_id,
                  "engine": engine.name, "source_doc_ids": payload.source_doc_ids,
                  "prompt_doc_id": payload.prompt_doc_id},
            headers=_reg_headers(request, caller, who, "POST", path))
        if opened.status_code >= 300:
            return problem(opened.status_code if opened.status_code in (403, 404, 409)
                           else 502, "CAM not opened", opened.text[:500])
        report = opened.json()

        first_ask = (f"{prompt_text.strip()}\n{''.join(parts)}")
        # Scanned PDFs ride as document blocks beside the text — the engine reads them
        # visually. (The durable transcript records WHICH documents, not the bytes.)
        content: Any = ([*attachments, {"type": "text", "text": first_ask}]
                        if attachments else first_ask)
        try:
            brief = (f"prompt doc {payload.prompt_doc_id}" if payload.prompt_doc_id
                     else "typed brief")
            await _record_turn(request, caller, who, report["id"], "user",
                               f"[generate] {brief}; "
                               f"documents: "
                               f"{', '.join(dict.fromkeys(d['doc_id'] for d in included))}"
                               + (f"; {len(attachments)} scanned PDF(s) attached"
                                  if attachments else ""))
            with metered() as meter:
                draft = await engine.generate(request.app.state.http, _SYSTEM,
                                              [{"role": "user", "content": content}])
            await _record_turn(request, caller, who, report["id"], "assistant",
                               draft, draft=draft)
        except RuntimeError as exc:
            return problem(502, "Drafting failed", f"{exc} The CAM version stays open — "
                           "retry the generation; nothing was filed.")
        filed = await _file_draft(request, caller, who, lending_id, report, draft)
        return {"report_id": report["id"], "report_version": report["report_version"],
                "engine": engine.name, "draft_md": draft, **filed,
                "included": included, "skipped": skipped, "usage": meter.summary()["llm"]}

    @app.post("/v1/cam/{lending_id}/refine", tags=["CAM"],
              summary="Rework the current CAM draft with a further instruction")
    async def cam_refine(lending_id: str, payload: RefineIn, request: Request) -> Any:
        if (resp := denied(request.headers.get("X-API-Key"))) is not None:
            return resp
        who, err = await verified_email(request, "")
        if err is not None:
            return err
        caller, _ = caller_context(request, who)
        report = await _open_report(request, caller, who, lending_id)
        # First ask on this line? The version OPENS ITSELF — the workbench is a
        # conversation from the first question, not a generate-then-talk two-step.
        if report is None:
            open_path = "/v1/internal/cam-reports"
            opened = await request.app.state.http.post(
                f"{base}{open_path}",
                json={"lending_id": lending_id, "engine": engine.name},
                headers=_reg_headers(request, caller, who, "POST", open_path))
            if opened.status_code >= 300:
                return problem(opened.status_code if opened.status_code in (403, 404, 409)
                               else 502, "CAM not opened", opened.text[:500])
            report = opened.json()
        # Rebuild the conversation from the durable transcript (engines are stateless).
        path = f"/v1/internal/cam-reports/{report['id']}"
        full = await request.app.state.http.get(
            f"{base}{path}", headers=_reg_headers(request, caller, who, "GET", path))
        turns = [{"role": t["role"], "content": t["content"]}
                 for t in (full.json().get("turns") or [])] if full.status_code < 300 else []
        # Documents sent WITH this turn: text extracts inline, scans as attachments,
        # anything unreadable named in the response — same honesty as generate.
        extra_parts: list[str] = []
        turn_attachments: list[dict[str, Any]] = []
        doc_notes: list[dict[str, Any]] = []
        used = 0
        for row in await _read_docs(request, caller, who, payload.source_doc_ids):
            doc_id, blob, reason, info = row["doc_id"], row["blob"], row["reason"], row["info"]
            inside = {"file": row["member"]} if row["member"] else {}
            if blob is None:
                doc_notes.append({"doc_id": doc_id, **inside, "reason": reason})
                continue
            text = row["text"]
            if text.strip():
                text, note = _budgeted(text, used)
                if not text:
                    doc_notes.append({"doc_id": doc_id, **inside, "reason": note})
                    continue
                used += len(text)
                extra_parts.append(f"\n\n===== DOCUMENT {_row_label(row)} =====\n{text}")
                notes = [n for n in (note, info.get("note")) if n]
                doc_notes.append({"doc_id": doc_id, **inside, "included": "text",
                                  "via": info.get("via", "basic"),
                                  **({"note": "; ".join(notes)} if notes else {}),
                                  **({"warnings": info["warnings"]}
                                     if info.get("warnings") else {})})
            elif (reason == _SCANNED_PDF and engine.supports_documents and blob
                    and len(blob) <= _PDF_ATTACH_MAX_BYTES
                    and len(turn_attachments) < _PDF_ATTACH_MAX_DOCS):
                turn_attachments.append(_pdf_block(blob))
                doc_notes.append({"doc_id": doc_id, **inside, "included": "attached"})
            else:
                doc_notes.append({"doc_id": doc_id, **inside, "reason": (
                    _why(reason, info) or "empty")})
        ask_text = payload.instruction + "".join(extra_parts)
        # The transcript stores text only, so the ORIGINAL scanned sources are
        # RE-ATTACHED on each turn — the engine keeps seeing the same pages.
        content: Any = ask_text
        blocks: list[dict[str, Any]] = list(turn_attachments)
        if engine.supports_documents and report.get("source_doc_ids"):
            blocks = [*await _scan_blocks(request, caller, who,
                                          list(report["source_doc_ids"])), *blocks]
        if blocks:
            content = [*blocks, {"type": "text", "text": ask_text}]
        turns.append({"role": "user", "content": content})
        try:
            sent = list(dict.fromkeys(d["doc_id"] for d in doc_notes if d.get("included")))
            await _record_turn(request, caller, who, report["id"], "user",
                               payload.instruction
                               + (f"\n[documents sent: {', '.join(sent)}]" if sent else ""))
            with metered() as meter, stage("ask" if not payload.update_draft else "update"):
                reply = await engine.generate(
                    request.app.state.http,
                    _SYSTEM if payload.update_draft else _ASK_SYSTEM, turns)
            # An ASK records the exchange (the transcript stays the audit answer to
            # "where did this figure come from?") but leaves draft_md alone.
            await _record_turn(request, caller, who, report["id"], "assistant",
                               reply, draft=reply if payload.update_draft else None)
        except RuntimeError as exc:
            return problem(502, "Drafting failed", str(exc))
        return {"report_id": report["id"], "report_version": report["report_version"],
                "engine": engine.name, "draft_md": reply,
                "updated_draft": payload.update_draft, "usage": meter.summary()["llm"],
                **({"documents": doc_notes} if payload.source_doc_ids else {})}

    @app.post("/v1/cam/{lending_id}/export-docx", tags=["CAM"],
              summary="Render workbench Markdown into a Word (.docx) file to review and upload")
    async def cam_export_docx(lending_id: str, payload: ExportDocxIn,
                              request: Request) -> Any:
        """The box content, as a Word document. Pure rendering — nothing is filed,
        no engine is called; the analyst reviews the file in Word and uploads it
        through the normal 'completed CAM' lane. With ``template_doc_id`` the draft is
        written into the CAM TEMPLATE's own package (its styles and letterhead); an
        unreadable template falls back to the plain document rather than failing."""
        if (resp := denied(request.headers.get("X-API-Key"))) is not None:
            return resp
        who, err = await verified_email(request, "")
        if err is not None:
            return err
        tmpl_blob = None
        if payload.template_doc_id:
            caller, _ = caller_context(request, who)
            tmpl_blob, _t, _e = await _doc_fetch(request, caller, who, payload.template_doc_id)
        if tmpl_blob:
            blob = markdown_into_template(
                payload.markdown, tmpl_blob, payload.title or None, cam=True,
                notice=("DRAFT — generated by PRISM from the CAM prompt and the deal's "
                        "documents. Verify every figure against the source documents "
                        "before filing, and delete this notice from the final CAM."))
        else:
            blob = markdown_to_docx(payload.markdown, payload.title or None, cam=True)
        safe = re.sub(r"[^A-Za-z0-9._ -]+", "_", payload.title or "CAM").strip() or "CAM"
        return Response(
            content=blob, media_type=_DOCX_TYPE,
            headers={"Content-Disposition": f'attachment; filename="{safe}.docx"'})

    @app.post("/v1/cam/{lending_id}/draft-letter", tags=["CAM"],
              summary="Draft the sanction letter as Word: template structure, CAM figures")
    async def cam_draft_letter(lending_id: str, payload: DraftLetterIn,
                               request: Request) -> Any:
        """The engine FILLS the sanction-letter template — its structure and wording,
        the CAM's + credit note's + typed terms' figures — and the result comes back
        as a .docx to review and hand-edit in Word. Nothing is filed: the analyst
        uploads the finished, signed letter through the normal lane."""
        if (resp := denied(request.headers.get("X-API-Key"))) is not None:
            return resp
        who, err = await verified_email(request, "")
        if err is not None:
            return err
        caller, _ = caller_context(request, who)
        # One fetch, two uses: the TEXT goes to the engine; the BYTES stay the
        # package the answer renders back into (styles, theme, logo, letterhead).
        tmpl_blob, _ctype, fetch_err = await _doc_fetch(
            request, caller, who, payload.template_doc_id)
        if fetch_err is not None:
            return problem(422, "Template unreadable",
                           f"The sanction letter template could not be read: {fetch_err}.")
        tmpl_text, tmpl_skip = extract_text(_ctype, tmpl_blob or b"")
        if not tmpl_text.strip():
            return problem(422, "Template unreadable",
                           f"The sanction letter template could not be read: "
                           f"{tmpl_skip or 'no text'}.")
        parts = [f"===== SANCTION LETTER TEMPLATE =====\n{tmpl_text}"]
        if payload.cam_doc_id:
            cam_text, cam_skip = await _doc_text(request, caller, who, payload.cam_doc_id)
            if cam_text.strip():
                parts.append(f"===== APPROVED CAM =====\n{cam_text}")
            else:
                parts.append(f"(The CAM document could not be read: {cam_skip or 'no text'})")
        if payload.credit_note:
            parts.append(f"===== COMMITTEE CREDIT NOTE =====\n{payload.credit_note}")
        typed = {k: v for k, v in (payload.terms or {}).items()
                 if v not in (None, "", [])}
        if typed:
            parts.append("===== TERMS ALREADY TYPED BY THE ANALYST (these override "
                         "the documents) =====\n"
                         + "\n".join(f"{k}: {v}" for k, v in sorted(typed.items())))
        parts.append(
            "Draft the sanction letter now: follow the TEMPLATE's structure, sections "
            "and wording; fill every figure and particular from the CAM, the credit "
            "note and the typed terms (typed terms win on conflict). Where a value is "
            "genuinely not on record, leave a [____] placeholder for the analyst. "
            "Begin EXACTLY where the template's text begins and mirror its opening "
            "block once — never add a document title, letterhead line or heading the "
            "template itself does not have. "
            "Formatting: every section title (CREDIT FACILITY DETAILS, REPAYMENT, "
            "FEE, INTEREST & CHARGES, …) is a '## ' heading; tabular particulars are "
            "Markdown tables with a header row, label in the first column; wrap the "
            "key commercial terms the borrower must not miss — sanctioned amount, "
            "rate, tenor, crucial conditions — in ==double equals== (yellow marker); "
            "wrap deal-variable figures the analyst must verify — notice periods, "
            "day counts, dates, anything that changes per deal — in ::double "
            "colons:: (blue marker), exactly where the template marks them. "
            "Output the LETTER ONLY, in clean Markdown — no commentary.")
        system = (
            "You draft SANCTION LETTERS for a climate-finance lender. You fill the "
            "credit team's own template faithfully — structure, clauses and tone — "
            "with figures taken ONLY from the supplied documents and terms; never "
            "invent a number. Missing values become [____] placeholders.")
        try:
            reply = await engine.generate(
                request.app.state.http, system,
                [{"role": "user", "content": "\n\n".join(parts)}])
        except RuntimeError as exc:
            return problem(502, "Letter drafting failed", str(exc))
        # Rendered INTO the template package — its fonts, colors and letterhead
        # are the credit team's, so the draft looks like the letter, not a memo.
        # letterhead=True adds the letter's visual language: navy section bars,
        # navy table headers with white text, navy bold label columns, and
        # ==highlights== as yellow marker.
        blob = markdown_into_template(
            reply, tmpl_blob or b"", letterhead=True,
            notice=("DRAFT — machine-generated by PRISM from the template, the CAM "
                    "and the credit note. Verify every figure, condition and [____] "
                    "placeholder against the committee's approval before signing, "
                    "and delete this notice from the final letter."))
        return Response(
            content=blob, media_type=_DOCX_TYPE,
            headers={"Content-Disposition":
                     'attachment; filename="Sanction letter - draft.docx"'})

    # ------------------------------------------------------------------ staged drafting
    # Generate CAM runs as a JOB: tens of engine calls take minutes, far past what a
    # proxied request should hold open. The job lives in this process (like the terms
    # cache) — a restart loses it and the analyst simply generates again.
    import asyncio as _aio
    import re as _re
    import time as _t
    import uuid as _uuid
    from types import SimpleNamespace

    _jobs: dict[str, dict[str, Any]] = {}
    _job_tasks: set[Any] = set()
    _digests = DigestCache(directory=getattr(settings, "cam_digest_cache_dir", "") or None)
    # What a run that stopped had already paid for, for the run that follows it.
    _runs = RunStore(directory=getattr(settings, "cam_digest_cache_dir", "") or None)
    _SENT = _re.compile(r"\[documents sent: ([^\]]+)\]")

    def _owner(request: Request, who: str) -> str:
        """Whose job this is: the verified identity, or — in the dev posture, where
        there is none — the e-mail the gateway forwards."""
        return (who or request.headers.get("X-User-Email") or "").strip().lower()

    def _job_view(job: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in job.items() if not k.startswith("_")}

    def _conversation_notes(turns: list[dict[str, Any]], limit: int = 40_000) -> str:
        """The analyst's questions and the answers they got — context for the writers.
        Long assistant turns (earlier drafts) are clipped; the most recent part wins."""
        lines = []
        for t in turns:
            text = _SENT.sub("", str(t.get("content") or "")).strip()
            if not text or text.startswith("[generate"):
                continue
            who_ = "Analyst" if t.get("role") == "user" else "Assistant"
            lines.append(f"{who_}: {text if who_ == 'Analyst' else text[:4000]}")
        joined = "\n\n".join(lines)
        return joined[-limit:]

    async def _run_staged(job: dict[str, Any], ctx: Any, caller: Any, who: str,
                          report: dict[str, Any], prompt_text: str, doc_ids: list[str],
                          titles: dict[str, str], turns: list[dict[str, Any]],
                          instruction: str, template_id: str | None = None) -> None:
        meter = UsageMeter()

        def progress(stage: str, done: int, total: int) -> None:
            job.update(stage=stage, done=done, total=total, updated=_t.time(),
                       usage=meter.summary())

        with metered(meter):
            await _staged_body(job, ctx, caller, who, report, prompt_text, doc_ids, titles,
                               turns, instruction, template_id, progress)
        job["usage"] = meter.summary()
        u = job["usage"]
        _tlog.info(
            "cam_draft_usage job=%s status=%s engine=%s llm_calls=%d failed=%d "
            "input_tokens=%d cached_tokens=%d output_tokens=%d reasoning_tokens=%d "
            "inr=%.2f llm_inr=%.2f ocr_inr=%.2f resumed_steps=%d "
            "documents_read=%d skipped=%d "
            "sarvam_jobs=%d sarvam_pages=%d ocr_pages=%d seconds=%.0f",
            job["job_id"], job.get("status"), job.get("engine") or engine.name,
            u["llm"]["calls"], u["llm"]["failed"], u["llm"]["input_tokens"],
            u["llm"]["cached_tokens"], u["llm"]["output_tokens"],
            u["llm"]["reasoning_tokens"], u["cost"]["inr"], u["cost"]["llm_inr"],
            u["cost"]["ocr_inr"],
            int(job.get("resumed") or 0), u["documents"]["read"], u["documents"]["skipped"],
            u["documents"]["sarvam_jobs"], u["documents"]["sarvam_pages_submitted"],
            u["documents"]["ocr_pages"], (job.get("finished") or _t.time()) - job["started"],
            extra={"event": "cam_draft_usage", "job_id": job["job_id"],
                   "lending_id": job.get("lending_id"), "status": job.get("status"),
                   "usage": u})

    async def _staged_body(job: dict[str, Any], ctx: Any, caller: Any, who: str,
                           report: dict[str, Any], prompt_text: str, doc_ids: list[str],
                           titles: dict[str, str], turns: list[dict[str, Any]],
                           instruction: str, template_id: str | None, progress: Any) -> None:
        from app import digital_presence as dp

        researching: _aio.Task[dict[str, Any]] | None = None
        resume = None
        undrafted: list[str] = []
        try:
            # One word asked of the engine before anything is read or spent: an account
            # with no credit is said now, not after the documents (27 Oct, 20 Dec).
            try:
                with stage("preflight"):
                    await engine.generate(ctx.app.state.http, "Answer in one word.",
                                          [{"role": "user", "content": "Reply: ready"}])
            except OutOfCredit as exc:
                raise RunStopped(str(exc)) from exc
            except RuntimeError:
                pass                      # anything else is the run's to meet, with its retries
            progress("Reading documents", 0, len(doc_ids))
            # The firm's public footprint is researched while its documents are read.
            deal, entity = await _deal_context(ctx, caller, who, str(job["lending_id"]))
            researching = _aio.create_task(dp.research(ctx.app.state.http, settings, entity))
            rows = await _read_docs(ctx, caller, who, doc_ids)
            docs: list[SourceDoc] = []
            notes: list[dict[str, Any]] = []
            for row in rows:
                name = _row_label(row, titles.get(row["doc_id"]))
                info = row["info"]
                blob = row["blob"]
                if row.get("dup_of") is not None:
                    first = row["dup_of"]
                    row["reason"] = (f"the same file as "
                                     f"{_row_label(first, titles.get(first['doc_id']))}"
                                     " — read once")
                if row["text"].strip():
                    docs.append(SourceDoc(row["key"], name, row["text"],
                                          info.get("doc_type") or "", info.get("pages")))
                    notes.append({"doc_id": row["key"], "document": name,
                                  "via": info.get("via", "basic"),
                                  **info.get("figures", {}),
                                  **({"note": info["note"]} if info.get("note") else {}),
                                  **({"warnings": info["warnings"]}
                                     if info.get("warnings") else {})})
                elif (row["reason"] == _SCANNED_PDF and engine.supports_documents and blob
                      and len(blob) <= _PDF_ATTACH_MAX_BYTES):
                    # An engine that reads PDFs itself (Anthropic) gets the scan, as the
                    # single-call workbench always did.
                    docs.append(SourceDoc(row["key"], name, "", "", None,
                                          blocks=[_pdf_block(blob)]))
                    notes.append({"doc_id": row["key"], "document": name,
                                  "via": "attached scan"})
                else:
                    reason = row["reason"]
                    notes.append({"doc_id": row["key"], "document": name,
                                  "reason": _why(reason, info) or "empty",
                                  **{k: v for k, v in info.get("figures", {}).items()
                                     if k != "via"}})
            if not docs:
                raise RuntimeError("None of the documents could be read — "
                                   + "; ".join(f"{n['document']}: {n.get('reason')}"
                                               for n in notes))
            analyst = _conversation_notes(turns)
            if instruction:
                analyst = f"{analyst}\n\nAnalyst's instruction for this draft: {instruction}"
            if not researching.done():
                progress(dp.STAGE, 0, 1)
            presence = await researching
            unsaved = await dp.save(
                ctx.app.state.http, base,
                lambda method, path: _reg_headers(ctx, caller, who, method, path),
                str((entity or {}).get("id") or ""), presence)
            job.update(digital_presence={
                "state": presence["state"], "facts": len(presence.get("facts") or []),
                "why": presence.get("why") or "", **({"not_saved": unsaved} if unsaved else {})})
            public = "\n".join(filter(None, [await _public_context(ctx, caller, who, entity),
                                             *dp.context_lines(presence)]))
            master = parse_master_prompt(prompt_text)
            http = ctx.app.state.http
            template_text = ""
            if master is None and template_id:
                template_text, _skip = await _doc_text(ctx, caller, who, template_id)
            if master is None:
                # Not a sectioned master prompt: one call, as the workbench always did.
                job.update(mode="single")
                progress("Drafting", 0, 1)
                used, parts = 0, []
                for d in docs:
                    text, _note = _budgeted(d.text, used)
                    used += len(text)
                    if text:
                        parts.append(f"\n\n===== DOCUMENT: {d.name} =====\n{text}")
                if template_text:
                    parts.insert(0, "\n\n===== CAM TEMPLATE (reproduce its structure: the "
                                    "same sections, order and headings) =====\n"
                                    + template_text[:max_doc_chars])
                ask = (f"{prompt_text.strip()}\n\n===== THE DEAL ON THE REGISTER (facts of "
                       f"record) =====\n{deal}\n\n===== PUBLIC SOURCES PRISM HOLDS "
                       f"=====\n{public}\n\n{analyst}".strip() + "".join(parts)
                       + "\n\nPrepare the complete CAM report now, following the prompt "
                       "document's instructions exactly.")
                scans = [b for d in docs for b in (d.blocks or [])]
                content: Any = ([*scans, {"type": "text", "text": ask}] if scans else ask)
                with stage("single_draft"):
                    draft = await engine.generate(http, _SYSTEM,
                                                  [{"role": "user", "content": content}])
                workpaper, calls = "", 1
            else:
                job.update(mode="staged", sections=len(master.sections))
                resume = _runs.open(str(report["id"]))
                # A resumed run reads the context the stopped run read, so its answers match.
                deal, public = resume.held("deal", deal), resume.held("public", public)
                result = await draft_staged(
                    generate=lambda sys, t, **kw: engine.generate(http, sys, t, **kw),
                    system=_SYSTEM, prompt=master, docs=docs, analyst_notes=analyst,
                    cache=_digests, model_id=engine.name, progress=progress,
                    concurrency=int(getattr(settings, "cam_pipeline_concurrency", 4)),
                    call_budget=int(getattr(settings, "cam_call_budget_chars", 360_000)),
                    sub_sheet_chars=int(getattr(settings, "cam_sub_sheet_chars", 60_000)),
                    digest_part_chars=int(getattr(settings, "cam_digest_part_chars", 90_000)),
                    deal_context=deal, public_context=public, retry_delay_s=10.0,
                    harness=str(job.get("harness") or "v1"),
                    critic=_critic(http), rubric_path=getattr(settings, "cam_rubric_path", ""),
                    signal_overrides=job.get("_overrides") or None,
                    whole_review=bool(getattr(settings, "cam_whole_review", False)),
                    resume=resume,
                    repair_together=bool(getattr(settings, "cam_repair_together", False)),
                    # Only an engine that sends a reasoning effort has one to lower.
                    digest_effort=((getattr(settings, "cam_digest_reasoning_effort", "")
                                    or None)
                                   if "reasoning_effort" in getattr(engine, "extra_body", {})
                                   else None),
                    repair_effort=((getattr(settings, "cam_repair_reasoning_effort", "")
                                    or None)
                                   if "reasoning_effort" in getattr(engine, "extra_body", {})
                                   else None),
                    section_effort=((getattr(settings, "cam_section_reasoning_effort", "")
                                     or None)
                                    if "reasoning_effort" in getattr(engine, "extra_body", {})
                                    else None),
                    escalate=bool(getattr(settings, "cam_escalate_reasoning", True)))
                draft, workpaper, calls = result.draft_md, result.workpaper_md, result.calls
                undrafted = result.undrafted
                # What the drafter could not read of a document joins that document's row.
                rows_by_id = {n["doc_id"]: n for n in notes if n.get("doc_id")}
                for n in result.notes:
                    fate = rows_by_id.get(n.get("doc_id") or "")
                    if fate is not None and "note" in n and "reason" not in n:
                        fate["note"] = "; ".join(filter(None, [fate.get("note"), n["note"]]))
                    else:
                        notes.append(n)
                job.update(qa=result.qa, figures=result.figures, findings=result.findings,
                           reviews=result.reviews, resumed=result.resumed, whole=result.whole)
            if annex := dp.annex_md(presence, "ANNEXURE"):
                draft = f"{draft.rstrip()}\n\n{annex}\n"
            await _record_turn(ctx, caller, who, report["id"], "user",
                               f"[generate — {job.get('mode')}] documents: "
                               + ", ".join(d.name for d in docs))
            await _record_turn(ctx, caller, who, report["id"], "assistant", draft, draft=draft)
            job.update(await _file_draft(ctx, caller, who, str(job["lending_id"]), report, draft))
            if undrafted:
                # Filed with gaps: what was paid for stays for the regenerate, which asks only
                # for the missing parts, and the job says the earlier memo was replaced.
                earlier = bool((report.get("draft_md") or "").strip())
                job.update(undrafted=undrafted, warning=(
                    f"{len(undrafted)} part(s) could not be drafted: {'; '.join(undrafted)}. "
                    + ("This draft replaced the memo saved before it. " if earlier else "")
                    + (f"Generate again on the same documents: what was written is kept for "
                       f"{resume.days} days and only these parts are asked again."
                       if resume is not None else "Generate again to write them.")))
            elif resume is not None:
                resume.finish()           # filed whole: nothing is left for a later run to take
            job.update(status="done", stage="Done", draft_md=draft, workpaper_md=workpaper,
                       documents=notes, calls=calls, engine=engine.name,
                       finished=_t.time())
        except Exception as exc:  # noqa: BLE001 — the job reports it; nothing half-filed
            # The traceback goes to the log: "[<class 'decimal.InvalidOperation'>]" alone
            # (23 Nov) said nothing of where it happened.
            _tlog.exception("cam_draft_failed job=%s stage=%s", job.get("job_id"),
                            job.get("stage"))
            job.update(status="failed", error=failure_text(exc, str(job.get("stage") or "")),
                       finished=_t.time())
        finally:
            if researching is not None:
                researching.cancel()      # the wait only: what is found is kept in PULSE

    @app.post("/v1/cam/{lending_id}/draft", status_code=202, tags=["CAM"],
              summary="Generate the CAM in stages (digest → dataset → sections) as a job")
    async def cam_draft(lending_id: str, payload: StagedDraftIn, request: Request) -> Any:
        """Starts the staged drafter and answers at once with a job id; poll
        ``GET /v1/cam/jobs/{job_id}`` for progress and the draft. With the credit
        team's sectioned master prompt the CAM is written section by section from
        per-document fact sheets and a locked financial dataset; any other prompt is
        drafted in one call."""
        if (resp := denied(request.headers.get("X-API-Key"))) is not None:
            return resp
        who, err = await verified_email(request, "")
        if err is not None:
            return err
        caller, _ = caller_context(request, who)
        if payload.prompt_text and payload.prompt_text.strip():
            prompt_text = payload.prompt_text
        elif payload.prompt_doc_id:
            prompt_text, skip = await _doc_text(request, caller, who, payload.prompt_doc_id)
            if not prompt_text.strip():
                return problem(422, "Validation failed",
                               f"The prompt document could not be read"
                               f"{f' ({skip})' if skip else ''}.")
        else:
            return problem(422, "Validation failed",
                           "Pick a prompt document or type the drafting brief.")
        report = await _open_report(request, caller, who, lending_id)
        if report is None:
            open_path = "/v1/internal/cam-reports"
            opened = await request.app.state.http.post(
                f"{base}{open_path}", json={"lending_id": lending_id, "engine": engine.name},
                headers=_reg_headers(request, caller, who, "POST", open_path))
            if opened.status_code >= 300:
                return problem(opened.status_code if opened.status_code in (403, 404, 409)
                               else 502, "CAM not opened", opened.text[:500])
            report = opened.json()
        path = f"/v1/internal/cam-reports/{report['id']}"
        full = await request.app.state.http.get(
            f"{base}{path}", headers=_reg_headers(request, caller, who, "GET", path))
        turns = (full.json().get("turns") or []) if full.status_code < 300 else []
        # Every document the analyst has put in front of the engine on this CAM.
        ids: list[str] = []
        for doc_id in [*payload.source_doc_ids, *(report.get("source_doc_ids") or []),
                       *(i.strip() for t in turns for m in _SENT.finditer(str(t.get("content")))
                         for i in m.group(1).split(","))]:
            if doc_id and doc_id not in ids and doc_id not in (payload.prompt_doc_id,
                                                               payload.template_doc_id):
                ids.append(doc_id)
        if not ids:
            return problem(422, "Validation failed",
                           "Tick the deal documents the CAM should be drafted from.")
        job_id = _uuid.uuid4().hex
        job = {"job_id": job_id, "lending_id": lending_id, "report_id": report["id"],
               "report_version": report.get("report_version"), "status": "running",
               "stage": "Starting", "done": 0, "total": 0, "documents_requested": len(ids),
               "started": _t.time(), "_who": _owner(request, who),
               "harness": payload.harness or (getattr(settings, "cam_harness", "") or "v1"),
               "_overrides": dict(payload.signal_overrides)}
        # Keep the finished ones for a while (the UI polls); cap the table.
        for old in sorted(_jobs.values(), key=lambda j: j["started"])[:-100]:
            _jobs.pop(old["job_id"], None)
        _jobs[job_id] = job
        ctx = SimpleNamespace(headers=dict(request.headers), app=request.app)
        task = _aio.create_task(_run_staged(job, ctx, caller, who, report, prompt_text, ids,
                                            dict(payload.doc_titles), turns,
                                            (payload.instruction or "").strip(),
                                            payload.template_doc_id))
        _job_tasks.add(task)
        task.add_done_callback(_job_tasks.discard)
        return _job_view(job)

    @app.get("/v1/cam/jobs/{job_id}", tags=["CAM"],
             summary="Progress and result of a staged CAM draft")
    async def cam_job(job_id: str, request: Request) -> Any:
        if (resp := denied(request.headers.get("X-API-Key"))) is not None:
            return resp
        who, err = await verified_email(request, "")
        if err is not None:
            return err
        job = _jobs.get(job_id)
        if job is None or job.get("_who") != _owner(request, who):
            return problem(404, "Not found", "No such drafting job (it may have expired "
                           "after a restart — generate again).")
        return _job_view(job)

    async def _filed_copy(request: Request, caller: Any, who: str, lending_id: str,
                          data: bytes) -> dict[str, Any] | None:
        """The live document holding exactly these bytes for the line's company (or, with
        no company, the line), read as the caller. The Register's duplicate refusal does
        not name it, so it is found by checksum."""
        want = hashlib.sha256(data).hexdigest()
        line_path = f"/v1/lending/{lending_id}"
        line = await request.app.state.http.get(
            f"{base}{line_path}", headers=_reg_headers(request, caller, who, "GET", line_path))
        entity = (line.json() or {}).get("entity_id") if line.status_code < 300 else None
        params: dict[str, Any] = ({"entity_id": entity} if entity else
                                  {"subject_type": "lending", "subject_id": lending_id})
        path, cursor = "/v1/documents", None
        for _ in range(20):                       # 2,000 documents, the API's 100 a page
            q = {**params, "limit": 100, **({"cursor": cursor} if cursor else {})}
            r = await request.app.state.http.get(
                f"{base}{path}", params=q, headers=_reg_headers(request, caller, who, "GET", path))
            if r.status_code >= 300:
                return None
            body = r.json() or {}
            rows = body.get("items", []) if isinstance(body, dict) else body
            hit = next((d for d in rows if d.get("checksum") == want and str(
                d.get("status") or "") not in ("Superseded", "Removed", "Rejected")), None)
            if hit is not None:
                return dict(hit)
            cursor = body.get("next_cursor") if isinstance(body, dict) else None
            if not cursor:
                return None
        return None

    @app.post("/v1/cam/{lending_id}/finalise", tags=["CAM"],
              summary="File the draft to the Data Register and submit it to committee")
    async def cam_finalise(lending_id: str, payload: FinaliseIn, request: Request) -> Any:
        if (resp := denied(request.headers.get("X-API-Key"))) is not None:
            return resp
        who, err = await verified_email(request, "")
        if err is not None:
            return err
        caller, _ = caller_context(request, who)
        report = await _open_report(request, caller, who, lending_id)

        # The uploaded-document lane: the analyst filled the CAM in Word and uploaded
        # it. Filing is WORKBENCH work — the document is attached to the version and the
        # version stays Draft. The committee request is a separate, deliberate step
        # ("Send to credit committee"), which reads this filed document. No open draft
        # is fine (they may have worked entirely outside): a version row is opened to
        # carry the file.
        if payload.document_id:
            if report is None:
                open_path = "/v1/internal/cam-reports"
                opened = await request.app.state.http.post(
                    f"{base}{open_path}",
                    json={"lending_id": lending_id, "engine": "analyst:document"},
                    headers=_reg_headers(request, caller, who, "POST", open_path))
                if opened.status_code >= 300:
                    return problem(502, "Filing failed",
                                   f"The register would not open a CAM version (HTTP "
                                   f"{opened.status_code}): {opened.text[:300]}")
                report = opened.json()
            turn_path = f"/v1/internal/cam-reports/{report['id']}/turns"
            filed = await request.app.state.http.post(
                f"{base}{turn_path}",
                json={"role": "user",
                      "content": f"[uploaded CAM] The analyst filed the completed CAM "
                                 f"document (document {payload.document_id}) — the "
                                 f"committee copy once this goes to committee.",
                      "document_id": payload.document_id},
                headers=_reg_headers(request, caller, who, "POST", turn_path))
            if filed.status_code >= 300:
                return problem(502, "Filing failed", filed.text[:500])
            return {"report_id": report["id"],
                    "report_version": report["report_version"],
                    "document_id": payload.document_id, "status": "Draft"}

        if report is None:
            return problem(404, "Not found",
                           "This line has no CAM draft in progress — generate one first.")
        draft = (report.get("draft_md") or "").strip()
        if not draft:
            return problem(422, "Validation failed",
                           "The current CAM version has no draft text yet.")
        title = payload.title or f"CAM v{report['report_version']}"
        # File the draft as a Data Register document under the Sanction shelf…
        up_path = f"/v1/lending/{lending_id}/documents/upload"
        up = await request.app.state.http.post(
            f"{base}{up_path}",
            files={"file": (f"{title}.md", draft.encode("utf-8"), "text/markdown")},
            data={"section": "Sanction", "title": title, "doc_type": "CAM",
                  "status": "On File"},
            headers=_reg_headers(request, caller, who, "POST", up_path))
        if up.status_code == 409:
            # The Register keeps one copy of each file a company holds. A finalise whose
            # upload went through and whose submit failed is retried with the same bytes:
            # the copy already on file is the one to submit, not a refusal to show.
            found = await _filed_copy(request, caller, who, lending_id, draft.encode("utf-8"))
            if found is None:
                return problem(502, "Filing failed",
                               f"The register holds this CAM text already but PRISM could not "
                               f"find which document it is: {up.text[:300]}")
            doc = found
        elif up.status_code >= 300:
            return problem(502, "Filing failed",
                           f"The register refused the CAM document (HTTP "
                           f"{up.status_code}): {up.text[:300]}")
        else:
            doc = up.json()
        # …then submit that version to the committee, carrying the document id.
        sub_path = f"/v1/internal/cam-reports/{report['id']}/submit"
        sub = await request.app.state.http.post(
            f"{base}{sub_path}", json={"document_id": str(doc.get("id") or "")},
            headers=_reg_headers(request, caller, who, "POST", sub_path))
        if sub.status_code >= 300:
            return problem(502, "Submit failed", sub.text[:500])
        return {"report_id": report["id"], "report_version": report["report_version"],
                "document_id": str(doc.get("id") or ""),
                "checksum": doc.get("checksum"), "status": "Submitted"}

