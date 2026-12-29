"""Which Data Register folder a found file belongs in, and which files are worth keeping.

Shared by the mailbox reader (attachments) and the Drive reader (customer folders).
The folder keys are the Data Register's own sections — Kannan's thirteen folders
(adopted 4 Dec 2026): kyc, prom, ops, fin, bank, proj, deal, work, cam, sanc_disb,
monitor, corr, meet. A Drive subfolder's name speaks first ("Financials/FY25/…" → fin), then the
file name ("HDFC statement Apr-Sep.pdf" → bank). Nothing recognisable → ``None``,
and the register files it under "From email" / "From Drive" for a person to sort.
Within the folder, ``row_for`` picks the checklist row the file is ("Stock statements",
"Bank statements — 12 months"): the file is shown ON that row (release 390) — still
*Needs review*, and the screen counts a required row as on file only once a person
accepts it (or the team filed it in its own Drive), so nothing completes the checklist
without a person checking it.
"""

from __future__ import annotations

import re

# Order matters: the first rule that matches wins, so the narrower phrases come first
# ("bank statement analysis" before "bank statement", "promoter CIBIL" before "CIBIL").
# Kannan's thirteen folders per company (brief v2, 28 Nov 2026; adopted 4 Dec 2026):
#   01 kyc  Company KYC & Corporate Documents   08 work  Analyst Workings
#   02 prom Promoters & Management              09 cam   Credit Appraisal & Approvals
#   03 ops  Business & Operations               10 sanc_disb Sanctions, Agreements & Disbursements
#   04 fin  Financial Statements & Tax          11 monitor Monitoring & Collections
#   05 bank Banking & Existing Borrowings       12 corr  General Correspondence & Clarifications
#   06 proj Projects, Assets & Security         13 meet  Meetings & Meeting Records
#   07 deal Funding Requests & Transactions
_RULES: list[tuple[str, str]] = [
    # 10 — our facility, from sanction to money out
    ("sanc_disb", r"disburs|drawdown|draw ?down|facility agreement|loan agreement|hypothecation|"
                  r"deed of guarantee|guarantee deed|conditions? precedent|\bcps?\b|\bcs\b ?compliance|"
                  r"pre.?disbursement|post.?disbursement|security creation|charge creation|\bchg.?1\b|"
                  r"sanction letter.{0,20}evam|evam.{0,20}sanction|executed (agreement|documents?)|"
                  r"signed (agreement|sanction)|\bnach\b|\bpdc\b|lien marking"),
    # 11 — while the loan runs
    ("monitor", r"stock ?statements?|stock_statement|drawing power|\bdp\b ?(statement|working)?|"
                r"covenants?|compliance certificate|\bqis\b|\bmsod\b|monitoring|collections?|"
                r"repayment schedule|end ?use certificate|unhedged|insurance (policy|renewal)|\bfiu\b"),
    # 02 — the people behind the company
    ("prom", r"promoters?|directors?'? ?(kyc|pan|aadhaa?r|itr|net ?worth|cibil|profile|resume|cv)|"
             r"\bdin\b|guarantors?|personal (itr|net ?worth|cibil|kyc|balance sheet)|"
             r"net ?worth|networth|\bnw\b|aadhaa?r|passport|voter|driving licen|"
             r"management (profile|team)|key managerial"),
    # 13 — meetings
    ("meet", r"meeting notes|minutes of (the )?meeting|\bmom\b|meeting minutes|call notes|"
             r"notes by gemini|read ai|otter|discussion notes"),
    # 09 — Evam's credit appraisal and approvals
    ("cam", r"\bcam\b|credit appraisal|credit memo|credit notes?|credit quer(y|ies)|"
            r"approval note|credit committee|\bic\b ?(note|approval)|approvals?\b"),
    # 08 — Evam's own analysis of the customer's documents
    ("work", r"analyst workings?|workings?|spreads?\b|financial model|\bmodel\b|"
             r"bank statement analysis|\bbsa\b|gst analysis|ratio analysis|analysis"),
    # 05 — existing banking, borrowings and the company's bureau
    ("bank", r"bank ?statement|statement of account|"
             r"\b(hdfc|icici|sbi|axis|kotak|idfc|indusind|federal|canara|pnb|rbl|yes|bob|"
             r"union|indian|boi|uco|idbi)\b.{0,30}\bstatements?\b|\bsoa\b|bank|sanction letter|sanction|"
             r"loan ?(statement|outstanding)|repayment|emi|overdraft|\bod\b|\bcc limit|"
             r"cash credit|debt|borrowing|lender|\bnoc\b|\blien\b|cibil|crif|bureau|experian|equifax"),
    # 04 — the company's numbers and taxes
    ("fin", r"financial|audited|audit report|balance ?sheet|\bbs\b|p ?& ?l|p ?and ?l|pnl|"
            r"profit|provisional|\bitr\b|income tax|26 ?as|cma|projection|forecast|"
            r"\bmis\b|ledger|trial balance|revenue|cash ?flows?|form 3c[abd]|tax audit|computation|"
            r"gst ?returns?|gstr|\btds\b|tds return|tax ?documents?|statutory|epf|esic|\btax\b"),
    # 01 — the company's identity and corporate records
    ("kyc", r"kyc|\bpan\b|certificate of incorporation|"
            r"\bcoi\b|incorporation|\bmoa\b|\baoa\b|memorandum|articles of association|"
            r"gst ?(certificate|registration|reg)|udyam|msme|shareholding|share ?holding|"
            r"cap ?table|director|board resolution|constitution|partnership deed|"
            r"llp agreement|\blei\b|legal entity identifier|roc filing|\bmca\b|pas ?filing|\bpas.?3\b"),
    # 03 — what the business does
    ("ops", r"company (profile|overview|brochure)|corporate (profile|brochure|presentation)|"
            r"\bdeck\b|presentation|brochure|order ?book|work ?orders?|\bloa\b|letter of award|"
            r"purchase orders?|\bpo\b|customer list|top (ten|10) customers|customers|business details|"
            r"operat|capacity|production|process"),
    # 06 — the project, the assets and the security
    ("proj", r"\bdpr\b|project report|project|technical|ppa|offtake|land|lease (deed|agreement)|"
             r"land lease|lease deed|environment|clearance|epc|engineering|site|capex|quotation|"
             r"feasibility|\bsld\b|single line diagram|\bga\b ?layout|layout|pvsyst|approval letters?|"
             r"property papers?|title deed|\bie\b ?report|valuation|security documents?|mortgage|asset"),
    # 07 — the funding request and the transaction
    ("deal", r"term ?sheet|mandate|\bim\b|information memorandum|teaser|pitch|\bnda|"
             r"non.?disclosure|engagement letter|loi|letter of intent|agreement|proposal|"
             r"funding request|loan application|requirement|\bipo\b|lender discussion"),
    # 12 — what fits nowhere else
    ("corr", r"correspondence|clarifications?|quer(y|ies)|response to"),
    # a person's paper, known only by the honorific in its name ("ITR Shri X", "Vijay sir")
    ("prom", r"\b(mr|mrs|ms|shri|smt)\b\.? |\bsir\b"),
]
_COMPILED = [(k, re.compile(rx, re.I)) for k, rx in _RULES]

# Drive subfolder names that are a filing scheme of their own — Kannan's 13 folders
# (and the six- and nine-folder names used before, so folders laid out either way read
# right). Read before the generic words: "10 Sanctions, Agreements & Disbursements" is
# Evam's facility, not an existing lender's sanction.
_FOLDER_RULES: list[tuple[str | None, re.Pattern[str]]] = [(k, re.compile(rx, re.I)) for k, rx in [
    ("prom", r"promoters?\s*(and|&)?\s*(management|directors?)?|directors?\s*kyc|guarantors?"),
    ("kyc", r"company kyc|corporate documents|kyc\s*(and|&)\s*constitutional"),
    ("sanc_disb", r"sanctions?,?\s*(agreements?|and|&)|disbursements?|post.?sanction|executed documents?"),
    ("monitor", r"monitoring|collections?|stock statements?"),
    ("work", r"analyst workings?|workings?"),
    ("cam", r"credit appraisal|approvals?|\bcam\b"),
    ("deal", r"funding requests?|deal documents?|transactions?"),
    ("ops", r"business\s*(and|&)\s*operations"),
    ("fin", r"financial statements|financials?\s*(and|&)\s*tax|compliance\s*(and|&)\s*bureau"),
    ("bank", r"banking\s*(and|&)\s*(existing|debt)|existing borrowings"),
    ("proj", r"projects?,?\s*assets|business\s*(and|&)\s*project|project\s*(and|&)\s*technical"),
    ("corr", r"general correspondence|clarifications?"),
    ("meet", r"meetings?\s*(and|&)?\s*meeting records|^\s*\d*\s*meetings?\b|minutes"),
    (None, r"^\s*\d*\s*others?\s*$"),
]]


# Release 414 — Drive folders laid out in the new structure (Customer Provided Info /
# Evam Intelligence / Evam Workings). Only the names the older rules above read wrongly or
# not at all are here; they answer with the new folder's own code (app.docs.folders). A
# dict answers by the kind of deal the folder sits under ("Syndication – Nov 2026").
# None = a level of the structure that names no folder itself: the next folder decides.
_L, _S, _A = "Lending", "Syndication", "AssetMonetisation"
_NEW_FOLDER_RULES: list[tuple[str | dict[str, str] | None, re.Pattern[str]]] = [
    (k, re.compile(rx, re.I)) for k, rx in [
        (None, r"^\W*\d*\W*(customer provided info(rmation)?|company record|business data|operational data|"
               r"evam intelligence|evam workings?|cipher|debt profile\s*(and|&)\s*sanction letters?)\W*$"),
        ("kyc_borrower", r"borrower'?s? kyc"),
        ("kyc_guarantor", r"guarantor'?s?\s*kyc|^\W*\d*\W*guarantors?\W*$"),
        ("kyc_promoter", r"promoter'?s?\s*kyc"),
        ("biz_profile", r"business profile"),
        ("lend_final", r"final sanction"),
        ("debt_profile", r"^\W*\d*\W*debt profile\W*$"),
        ("debt_sanction", r"^\W*\d*\W*sanction letters?\W*$"),
        ("op_gst", r"^\W*\d*\W*gst\s*(statements?|returns?)\W*$"),
        ("op_supcust", r"suppliers?.{0,6}customers?|customers?.{0,6}suppliers?"),
        ("op_orders", r"^\W*\d*\W*order ?book\W*$"),
        ("cust_corr", r"customer clarifications?|clarifications?\s*(and|&)\s*correspondence"),
        ("in_vox", r"^\W*\d*\W*vox\W*$"),
        ("in_pulse", r"^\W*\d*\W*pulse\W*$"),
        ("in_probe", r"^\W*\d*\W*probe\s*(42)?(\s*reports?)?\W*$"),
        ("in_scoreme", r"score ?me"),
        ("in_bureau", r"bureau reports?"),
        ("in_lender", r"lenders?\s*(and|&)\s*market"),
        ("in_other", r"independent reports?"),
        # under a lending line (or no deal named) the older rule reads it: "work"
        ({_S: "syn_work", _A: "am_dd"}, r"analyst workings?"),
        ({_L: "lend_agmt", _S: "lend_agmt", _A: "lend_agmt"}, r"cp\s*/?\s*cs|agreements?,?\s*cp"),
        ({_L: "syn_nda", _S: "syn_nda", _A: "am_nda"}, r"nda\s*(and|&)\s*mandate|mandate\s*(and|&)\s*nda"),
        ("am_teaser", r"teaser"),
        ("syn_im", r"\bim\b\s*(and|&)\s*presentations?"),
        ("syn_subm", r"lender\W?wise|submissions?"),
        ("syn_query", r"quer(y|ies)\s*(and|&)\s*responses?"),
        ("am_dd", r"due diligence"),
        ("am_nbo", r"\bnbos?\b|non\W?binding"),
        ("am_binding", r"binding offers?"),
    ]]
_KIND_RX = [(_A, re.compile(r"asset\s*(monetis|monetiz|sale)|monetisation|monetization", re.I)),
            (_S, re.compile(r"syndicat", re.I)), (_L, re.compile(r"\blending\b|\bloan\b", re.I))]


def _clean(s: str) -> str:
    return re.sub(r"[_\-.]+", " ", s or "").lower()


def _deal_kind(folders: list[str]) -> str:
    """The kind of deal a folder chain sits under: the innermost folder that names one."""
    for name in reversed(folders):
        for kind, rx in _KIND_RX:
            if rx.search(name or ""):
                return kind
    return _L


def _new_folder(cleaned: str, folders: list[str]) -> tuple[bool, str | None]:
    """``(matched, folder code)`` for one folder name against the new structure's names."""
    for key, rx in _NEW_FOLDER_RULES:
        if not rx.search(cleaned):
            continue
        if not isinstance(key, dict):
            return True, key
        kind = _deal_kind(folders)
        if kind in key:
            return True, key[kind]
    return False, None


def section_for(filename: str, folders: list[str] | None = None) -> str | None:
    """The Data Register folder key, or None. ``folders`` are the Drive subfolder names
    under the company's folder, outermost first — the innermost that says something
    wins over the file name."""
    for name in reversed(folders or []):
        cleaned = _clean(name)
        hit, leaf = _new_folder(cleaned, folders or [])
        if hit:
            if leaf is not None:
                return leaf
            continue           # a level of the structure: the folder above, or the name, decides
        for key, rx in _FOLDER_RULES:
            if rx.search(cleaned):
                if key is not None:
                    return key
                break          # a folder that names no section: the file name decides
        else:
            hit = _match(cleaned)
            if hit:
                return hit
    stem = re.sub(r"\.[a-z0-9]{1,6}$", "", filename or "", flags=re.I)
    return _match(_clean(stem))


def _match(text: str) -> str | None:
    if not text.strip():
        return None
    for key, rx in _COMPILED:
        if rx.search(text):
            return key
    return None


# --------------------------------------------------------------------------- #
# Which checklist row, within the folder
# --------------------------------------------------------------------------- #
# The row keys are the screen's own (ATLAS documentsService REQ_DOCS — the keys people's
# uploads carry): kept identical there, in the Register (READER_ROWS) and here; a test
# reads the screen's file and checks. Folders 12 and 13 have no rows. First match wins.
ROWS: dict[str, list[tuple[str, str]]] = {
    "kyc": [("coi", r"certificate of incorporation|incorporation|\bcoi\b|\bcin\b"),
            ("moa", r"\bmoa\b|\baoa\b|memorandum|articles of association"),
            ("shp", r"shareholding|share ?holding|\bshp\b|cap ?table|\bben ?\d|beneficial owner"),
            ("gst", r"\bgst\b|\breg.?06\b|gstin"),
            ("pan", r"\bpan\b|permanent account number")],
    "prom": [("pcibil", r"cibil|crif|bureau|experian|equifax|credit (report|score)"),
             ("pnw", r"net ?worth|networth|\bnw\b|personal balance sheet|asset.?liabilit"),
             ("pitr", r"\bitr\b|income tax return|computation|26 ?as"),
             ("dirkyc", r"kyc|\bpan\b|aadhaa?r|passport|voter|driving licen|\bdin\b|director|promoter|"
                        r"photo|address proof|identity")],
    "ops": [("orders", r"work ?orders?|\bloa\b|letter of award|purchase orders?|\bpo\b|\bwo\b"),
            ("cust", r"customers?|order ?book|debtors?|clientele|receivables? ageing|sales ledger"),
            ("profile", r"profile|deck|presentation|pitch|brochure|overview|about us")],
    "fin": [("gstr", r"gstr|gst ?(returns?|statements?)|\b3b\b|\br1\b"),
            ("itr", r"\bitr\b|income tax return|computation|26 ?as|form 3c[abd]|tax audit"),
            ("cma", r"\bcma\b|projections?|forecast|projected"),
            ("prov", r"provisional|unaudited|\bmis\b|management accounts|trial balance|\bytd\b"),
            ("stat", r"statutory|\btds\b|\bepf\b|\bpf\b|\besic?\b|professional tax|challan"),
            ("af3", r"audited|audit report|annual report|financial statements?|balance ?sheet|\bafs\b|"
                    r"p ?& ?l|profit|financials?")],
    "bank": [("cibc", r"consent"),
             ("soa", r"\bsoa\b|loan ?(statement|outstanding|account statement)|outstanding|"
                     r"repayment schedule|amorti[sz]ation"),
             ("rtr", r"track record|\brtr\b|repayment (track|history)"),
             ("sanc", r"sanction"),
             ("bs12", r"bank ?statements?|statement of account|account statement|\bstatements?\b")],
    "proj": [("dpr", r"\bdpr\b|project report|feasibility|techno.?economic"),
             ("ppa", r"\bppa\b|power purchase|offtake|off.?take"),
             ("env", r"environment|clearance|\bcte\b|\bcto\b|pollution|consent to (establish|operate)"),
             ("security", r"valuation|security|hypothecation|mortgage|charge|insurance|\bie\b ?report"),
             ("land", r"land|lease|khata|patta|title deed|sale deed|bhunaksha|7.?12|encumbrance|"
                      r"property|registry|mutation")],
    "deal": [("mand", r"mandate|engagement letter"),
             ("im", r"information memorandum|\bim\b|teaser"),
             ("ts", r"term ?sheet|heads? of terms|\bhot\b|indicative terms")],
    "work": [("bsa", r"bank statement analysis|\bbsa\b|perfios|banking analysis"),
             ("gsta", r"gst analysis"),
             ("spreads", r"spreads?|model|workings?|ratio")],
    "cam": [("cquery", r"quer(y|ies)|clarifications?|responses?"),
            ("capprove", r"approvals?|committee|\bic\b|minutes"),
            ("camdoc", r"\bcam\b|credit appraisal|credit memo|credit note")],
    "sanc_disb": [("disb", r"disburs|drawdown|draw ?down|\butr\b|transfer advice|release"),
                  ("cpcs", r"conditions? (precedent|subsequent)|\bcps?\b|\bcs\b|compliance|"
                           r"pre.?disbursement"),
                  ("agmt", r"agreement|deed|executed|signed|hypothecation|guarantee|\bnach\b|\bpdc\b"),
                  ("fsanc", r"sanction")],
    "monitor": [("stock", r"stock|inventory|drawing power|\bdp\b|\bqis\b|\bmsod\b"),
                ("cov", r"covenant|compliance cert|end ?use|unhedged|insurance"),
                ("collect", r"collection|repayment|\bemi\b|receipt|nach|installment|instalment")],
}
_ROWS_RX = {sec: [(row, re.compile(rx, re.I)) for row, rx in rows] for sec, rows in ROWS.items()}


def _new_rows() -> None:
    """The rows of each new folder (release 414), read with the same words as before, in
    the order the older folders tried them."""
    from app.docs import folders as new

    by_row = {row: rx for rows in _ROWS_RX.values() for row, rx in rows}
    order = [row for rows in ROWS.values() for row, _ in rows]
    for code, (_, rows, _what) in new.LEAVES.items():
        _ROWS_RX[code] = [(r, by_row[r]) for r in sorted(rows, key=order.index) if r in by_row]


_new_rows()

_FY_FOLDER_RX = re.compile(r"^\W*(?:f\W?y\W*)?(20\d{2})\W*-\W*(\d{2}|20\d{2})\W*$|"
                           r"^\W*f\W?y\W*(\d{2}|20\d{2})\W*$", re.I)
_PERSON_HOME_RX = re.compile(r"promoter'?s?\s*kyc|"
                             r"^\W*\d*\W*promoters?(\s*(and|&)\s*(management|directors?))?\W*$", re.I)
_NOT_A_PERSON_RX = re.compile(r"\b(kyc|pan|aadhaa?r|itr|cibil|net ?worth|documents?|docs?|papers?|"
                              r"statements?|passport|photos?|others?|misc|personal|individual|"
                              r"directors?|promoters?|guarantors?|fy|ay)\b|\d", re.I)


def folder_hints(folders: list[str] | None) -> dict[str, str]:
    """What the team's own folders say beyond the folder itself (release 414): the
    financial year of an "FY26" / "FY 2025-26" / "2025-26" folder, and the person a
    folder directly under "Promoter KYC" is named after."""
    out: dict[str, str] = {}
    chain = [f for f in (folders or []) if (f or "").strip()]
    for name in reversed(chain):
        m = _FY_FOLDER_RX.match(name.strip())
        if not m:
            continue
        if m.group(3):
            year = int(m.group(3)[-2:])
        elif int(m.group(2)[-2:]) == (int(m.group(1)) + 1) % 100:
            year = int(m.group(2)[-2:])
        else:
            continue
        out["fy"] = f"FY{year:02d}"
        break
    for i, name in enumerate(chain[:-1]):
        inner = " ".join(re.sub(r"[_.]+", " ", chain[i + 1]).split())
        words = inner.split()
        if (_PERSON_HOME_RX.search(_clean(name)) and 2 <= len(words) <= 4
                and all(re.fullmatch(r"[A-Za-z][A-Za-z'.]*", w) for w in words)
                and not _NOT_A_PERSON_RX.search(inner)):
            out["person"] = " ".join(w if w.isupper() and len(w) <= 2 else w.capitalize() for w in words)
    return out


def row_for(section: str | None, filename: str, folders: list[str] | None = None) -> str | None:
    """The checklist row within ``section`` the file is, or None (it stays in the folder,
    not on a row). The file's own name speaks first, then its folders, innermost first."""
    rows = _ROWS_RX.get(section or "")
    if not rows:
        return None
    stem = _clean(re.sub(r"\.[a-z0-9]{1,6}$", "", filename or "", flags=re.I))
    for text in [stem, *(_clean(f) for f in reversed(folders or []))]:
        if not text.strip():
            continue
        for row, rx in rows:
            if rx.search(text):
                return row
    return None


def placement(filename: str, folders: list[str] | None = None) -> tuple[str | None, str | None]:
    """(folder, row) from the name and the folders; either may be None."""
    sec = section_for(filename, folders)
    return sec, row_for(sec, filename, folders)


# --------------------------------------------------------------------------- #
# Which files are kept
# --------------------------------------------------------------------------- #
DOC_EXT = {"pdf", "doc", "docx", "xls", "xlsx", "xlsm", "xlsb", "csv", "ppt", "pptx",
           "odt", "ods", "odp", "rtf", "txt", "zip", "rar", "7z"}
IMAGE_EXT = {"jpg", "jpeg", "png", "tif", "tiff", "heic", "webp", "bmp"}
SKIP_EXT = {"ics", "vcf", "eml", "msg", "dat", "p7s", "asc", "sig", "htm", "html", "gif"}
MIN_IMAGE_BYTES = 60_000            # signature logos and icons are smaller
MAX_BYTES = 50 * 1024 * 1024


def ext_of(filename: str) -> str:
    m = re.search(r"\.([A-Za-z0-9]{1,6})$", filename or "")
    return m.group(1).lower() if m else ""


def keep_reason(filename: str, mime: str, size: int, *, inline: bool = False) -> str | None:
    """None = keep it. Otherwise why it was left out (for the status counts)."""
    ext = ext_of(filename)
    if not filename or filename.lower() in ("winmail.dat", "noname"):
        return "not a document"
    if size and size > MAX_BYTES:
        return "too large"
    if ext in SKIP_EXT or (mime or "").startswith(("text/calendar", "message/")):
        return "not a document"
    if ext in IMAGE_EXT or (mime or "").startswith("image/"):
        if inline:
            return "inline image"
        if size and size < MIN_IMAGE_BYTES:
            return "small image"
        return None
    if ext in DOC_EXT:
        return None
    return "not a document"


# Evam's own papers that ride on a customer thread (Kannan, 28 Nov 2026): our fee
# invoices and fee notes, and PRISM's draft CAMs. Only when WE sent them — a customer's
# own invoices are its business data.
_EVAM_FEE_RX = re.compile(r"(tax\s*)?invoice|proforma|fee\s*(note|letter|request|schedule)|"
                          r"\bfees?\b.*\b(evam|advisory|retainer)\b|retainer", re.I)
_DRAFT_CAM_RX = re.compile(r"\bcam\b.*\bdraft\b|\bdraft\b.*\bcam\b|prism.{0,10}cam", re.I)


def evam_own_reason(filename: str, *, from_us: bool) -> str | None:
    """None = file it. Else why it is Evam's own paper, not the customer's."""
    if not from_us:
        return None
    stem = _clean(re.sub(r"\.[a-z0-9]{1,6}$", "", filename or "", flags=re.I))
    if _DRAFT_CAM_RX.search(stem):
        return "PRISM draft CAM"
    if _EVAM_FEE_RX.search(stem):
        return "Evam fee record"
    return None
