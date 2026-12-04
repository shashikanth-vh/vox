"""Which Data Register folder a found file belongs in, and which files are worth keeping.

Shared by the mailbox reader (attachments) and the Drive reader (customer folders).
The folder keys are the Data Register's own sections — Kannan's thirteen folders
(adopted 4 Dec 2026): kyc, prom, ops, fin, bank, proj, deal, work, cam, sanc_disb,
monitor, corr, meet. A Drive subfolder's name speaks first ("Financials/FY25/…" → fin), then the
file name ("HDFC statement Apr-Sep.pdf" → bank). Nothing recognisable → ``None``,
and the register files it under "From email" / "From Drive" for a person to sort.
Every file arrives as *Needs review*: this only chooses the folder, never a checklist
row, so nothing fills a required document without a person checking it.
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


def _clean(s: str) -> str:
    return re.sub(r"[_\-.]+", " ", s or "").lower()


def section_for(filename: str, folders: list[str] | None = None) -> str | None:
    """The Data Register folder key, or None. ``folders`` are the Drive subfolder names
    under the company's folder, outermost first — the innermost that says something
    wins over the file name."""
    for name in reversed(folders or []):
        cleaned = _clean(name)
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
