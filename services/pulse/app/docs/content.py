"""When a file's name and folders say nothing ("scan_0012.pdf", "Document (3).pdf"),
read what is IN it and choose its Data Register folder and checklist row.

1. The text: a PDF's first pages (pypdf), a Word / PowerPoint file's words, an Excel
   workbook's sheet names and cell text (all read from the file's own XML — no extra
   libraries), a CSV or text file. A scan with no text layer has none: it waits for a
   person, as before.
2. The model (Sarvam, the mail engine) is shown the file's name, its folders and the
   first few thousand characters, and answers with one folder and row from the fixed
   lists below — anything else is ignored. Below the confidence bar it is not used.
3. With no model, only the document's own title (its first lines) is read with the
   same rules as file names.

Only for files whose name and folders said nothing; a person still reviews each one.
"""

from __future__ import annotations

import html
import io
import logging
import re
import zipfile
from typing import Any

from app.docs.classify import ROWS, _clean, ext_of, row_for, section_for

log = logging.getLogger("pulse.docs")

MAX_TEXT = 3500
MIN_CONFIDENCE = 0.6

SECTION_TITLES: dict[str, str] = {
    "kyc": "Company KYC & Corporate Documents", "prom": "Promoters & Management",
    "ops": "Business & Operations", "fin": "Financial Statements & Tax",
    "bank": "Banking & Existing Borrowings", "proj": "Projects, Assets & Security",
    "deal": "Funding Requests & Transactions", "work": "Analyst Workings",
    "cam": "Credit Appraisal & Approvals",
    "sanc_disb": "Sanctions, Agreements & Disbursements (Evam's facility)",
    "monitor": "Monitoring & Collections", "corr": "General Correspondence & Clarifications",
    "meet": "Meetings & Meeting Records",
}
ROW_TITLES: dict[str, str] = {
    "coi": "Certificate of Incorporation", "moa": "MOA & AOA", "pan": "Company PAN",
    "gst": "GST Registration", "shp": "Shareholding pattern",
    "dirkyc": "Promoter / Director KYC", "pnw": "Promoter net worth statements",
    "pitr": "Promoter ITRs", "pcibil": "Promoter CIBIL / bureau",
    "profile": "Company profile / deck", "cust": "Customers and suppliers",
    "orders": "Work orders / LOAs / POs",
    "af3": "Audited financials", "prov": "Provisional financials", "itr": "Company ITR acknowledgements",
    "cma": "Projections / CMA data", "gstr": "GST returns", "stat": "Statutory dues confirmation",
    "bs12": "Bank statements", "sanc": "Existing loan sanction letters (other lenders)",
    "soa": "Loan outstanding / SOA", "cibc": "CIBIL consent letter", "rtr": "Repayment track record",
    "dpr": "Project report / DPR", "ppa": "PPA / offtake agreement", "land": "Land documents",
    "env": "Environmental clearances", "security": "Security documents / valuations",
    "mand": "Mandate letter", "im": "Information Memorandum", "ts": "Term sheet",
    "spreads": "Spreads / financial model", "bsa": "Bank statement analysis", "gsta": "GST analysis",
    "camdoc": "CAM", "cquery": "Credit queries and responses", "capprove": "Credit approvals",
    "fsanc": "Evam's sanction letter (this facility)", "agmt": "Signed facility agreements",
    "cpcs": "CP / CS compliance", "disb": "Disbursement proofs",
    "stock": "Stock statements", "cov": "Covenant / compliance certificates",
    "collect": "Repayment / collection records",
}

_TAG_RX = re.compile(r"<[^>]+>")


def _xml_text(raw: bytes) -> str:
    s = raw.decode("utf-8", "ignore")
    s = re.sub(r"</(w:p|a:p|si|row)>", "\n", s)
    return html.unescape(_TAG_RX.sub(" ", s))


def text_of(data: bytes, filename: str, mime: str = "") -> str:
    """The first few thousand characters a person would read; "" when none."""
    ext = ext_of(filename)
    out = ""
    try:
        if ext == "pdf" or mime == "application/pdf" or data[:5] == b"%PDF-":
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted:
                try:
                    reader.decrypt("")
                except Exception:  # noqa: BLE001 - a locked PDF has no readable text
                    return ""
            parts = []
            for page in reader.pages[:3]:
                parts.append(page.extract_text() or "")
                if sum(len(p) for p in parts) > MAX_TEXT:
                    break
            out = "\n".join(parts)
        elif ext in ("docx", "pptx", "xlsx", "xlsm") and data[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                names = z.namelist()
                if ext == "docx":
                    picks = [n for n in names if n == "word/document.xml"]
                elif ext == "pptx":
                    picks = sorted((n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)),
                                   key=lambda n: int(re.findall(r"\d+", n)[-1]))[:4]
                else:
                    picks = [n for n in ("xl/workbook.xml", "xl/sharedStrings.xml") if n in names]
                buf = []
                for n in picks:
                    info = z.getinfo(n)
                    if info.file_size > 20 * 1024 * 1024:
                        continue
                    if n == "xl/workbook.xml":
                        sheets = re.findall(rb'<sheet [^>]*name="([^"]+)"', z.read(n))
                        buf.append("Sheets: " + ", ".join(html.unescape(x.decode("utf-8", "ignore"))
                                                         for x in sheets))
                    else:
                        buf.append(_xml_text(z.read(n)))
                out = "\n".join(buf)
        elif ext in ("csv", "txt"):
            out = data[:MAX_TEXT * 2].decode("utf-8", "ignore")
    except Exception as exc:  # noqa: BLE001 - an unreadable file simply has no text
        log.info("pulse_doc_text_unreadable", extra={"file": filename[:120], "error": str(exc)[:200]})
        return ""
    out = re.sub(r"[ \t\r\f\v]+", " ", out)
    out = re.sub(r"\n\s*\n+", "\n", out).strip()
    return out[:MAX_TEXT]


def _menu() -> str:
    """The folders of the Data Register (release 414) a found document can go to, each with
    what goes in it and its checklist rows. PRISM's own shelves are left out."""
    from app.docs import folders

    lines = []
    for code, (where, rows, examples) in folders.LEAVES.items():
        if code in folders.OWN:
            continue
        said = ", ".join(f"{r} = {ROW_TITLES[r]}" for r in rows)
        lines.append(f"- {code}: {where}. {examples}" + (f"  (rows: {said})" if said else "  (no rows)"))
    return "\n".join(lines)


PROMPT = f"""You file documents for Evam, a lending and debt-advisory firm, into a company's
Data Register. Choose the ONE folder (and, if one fits, the ONE checklist row in that folder)
the document belongs to, from this list only:

{_menu()}

Notes: the first groups (kyc_, biz_, fin_, debt_, proj_, op_, cust_) are papers the customer
gave. "debt_sanction" / "sanc" is another lender's sanction to the company; "lend_final" /
"fsanc" is Evam's own sanction. A promoter's or director's personal papers go to
kyc_promoter (a bureau report on anyone to in_bureau); a guarantor's to kyc_guarantor; the
company's own to kyc_borrower or fin_stmt. The in_ folders are reports others made ABOUT the
company (Probe, ScoreMe, bureau, valuations, legal opinions, lenders' offers and queries).
lend_, syn_ and am_ are Evam's own work on a loan from Evam, a syndication, or an asset sale.
Answer with JSON only: {{"section": "<folder code or null>", "row": "<row code or null>",
"confidence": <0 to 1>, "what": "<what the document is, in under 8 words>"}}.
Say null when the text does not show what the document is."""


_GREETING_RX = re.compile(r"^(dear|to\b|respected|hi\b|hello|sir\b|madam|ref(erence)?\b|date\b|"
                          r"subject\b|sub\b|kind attn|attn)", re.I)


def _title_lines(text: str) -> str:
    """The document's own heading: its first line that is not a greeting, address
    line, date or reference."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not _GREETING_RX.match(ln.strip())][:1]
    return " ".join(lines)[:160]


async def place_by_content(extractor: Any, filename: str, folders: list[str], text: str,
                           *, company: str = "") -> dict[str, Any] | None:
    """``{"section", "row", "how", "what"}`` or None when the content does not say."""
    if not text.strip():
        return None
    engine_ok = extractor is not None and getattr(extractor, "provider", "stub") != "stub"
    if engine_ok:
        from app.mail.extract import EngineUnavailableError, ExtractError

        ask = (f"File name: {filename}\nFolders: {' / '.join(folders) or '-'}\n"
               + (f"Company: {company}\n" if company else "")
               + f"Text (start of the document):\n{text[:MAX_TEXT]}")
        try:
            ans = await extractor.ask_json(PROMPT, ask, key="section", max_tokens=1024)
        except EngineUnavailableError:
            engine_ok = False
        except ExtractError as exc:
            log.info("pulse_doc_place_unanswered", extra={"file": filename[:120], "error": str(exc)[:200]})
            return None
        else:
            sec = str(ans.get("section") or "").strip().lower()
            row = str(ans.get("row") or "").strip().lower()
            try:
                conf = float(ans.get("confidence") or 0)
            except (TypeError, ValueError):
                conf = 0.0
            from app.docs import folders as new

            # a folder of the list — or one of the thirteen older codes, still valid
            known = (new.is_folder(sec) and sec not in new.OWN) or sec in SECTION_TITLES
            if not known or conf < MIN_CONFIDENCE:
                return None
            if row not in {*new.rows_of(sec), *(r for r, _ in ROWS.get(sec, []))}:
                row = ""
            return {"section": sec, "row": row or None, "how": f"read the document ({conf:.2f})",
                    "what": str(ans.get("what") or "")[:80]}
    # No model: the document's own title, read like a file name — and only a title that
    # names a checklist row ("STATEMENT OF ACCOUNT", "SANCTION LETTER") is trusted.
    title = _clean(_title_lines(text))
    title_sec = section_for(title, [])
    title_row = row_for(title_sec, title, []) if title_sec else None
    if title_sec is None or title_row is None:
        return None
    return {"section": title_sec, "row": title_row, "how": "the document's title", "what": title[:80]}
