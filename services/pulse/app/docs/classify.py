"""Which Data Register folder a found file belongs in, and which files are worth keeping.

Shared by the mailbox reader (attachments) and the Drive reader (customer folders).
The folder keys are the Data Register's own sections — the nine folders (Dec 2026):
kyc, prom, fin, bank, comp, proj, deal, sanc_disb, monitor. A Drive subfolder's name speaks first ("Financials/FY25/…" → fin), then the
file name ("HDFC statement Apr-Sep.pdf" → bank). Nothing recognisable → ``None``,
and the register files it under "From email" / "From Drive" for a person to sort.
Every file arrives as *Needs review*: this only chooses the folder, never a checklist
row, so nothing fills a required document without a person checking it.
"""

from __future__ import annotations

import re

# Order matters: the first rule that matches wins, so the narrower phrases come first
# ("bank statement" before "statement", "gst return" before "gst"). The nine Data
# Register folders (Dec 2026): kyc, prom, fin, bank, comp, proj, deal, sanc_disb, monitor.
_RULES: list[tuple[str, str]] = [
    ("comp", r"gst ?returns?|gstr|crif|bureau|experian|equifax|company cibil|commercial cibil|"
             r"statutory|compliance(?! certificate)|epf|esic|tds return|\btds\b|roc filing|tax ?documents?|"
             r"pas ?filing|\bmca\b ?filings?|\bcibil\b"),
    # after sanction: our facility's agreements, conditions and disbursement
    ("sanc_disb", r"disburs|drawdown|draw ?down|facility agreement|loan agreement|hypothecation|"
                  r"deed of guarantee|guarantee deed|conditions? precedent|\bcps?\b|\bcs\b ?compliance|"
                  r"pre.?disbursement|post.?disbursement|security creation|charge creation|\bchg.?1\b|"
                  r"sanction letter.{0,20}evam|evam.{0,20}sanction|executed (agreement|documents?)|"
                  r"signed (agreement|sanction)|\bnach\b|\bpdc\b|lien marking"),
    # while the loan runs: stock, covenants, collections
    ("monitor", r"stock ?statements?|stock_statement|drawing power|\bdp\b ?(statement|working)?|"
                r"covenants?|compliance certificate|\bqis\b|\bmsod\b|monitoring|collections?|"
                r"end ?use certificate|unhedged|insurance (policy|renewal)|\bfiu\b"),
    ("bank", r"bank ?statement|statement of account|"
             r"\b(hdfc|icici|sbi|axis|kotak|idfc|indusind|federal|canara|pnb|rbl|yes|bob|"
             r"union|indian|boi|uco|idbi)\b.{0,30}\bstatements?\b|\bsoa\b|bank|sanction letter|sanction|"
             r"loan ?(statement|outstanding)|repayment|emi|overdraft|\bod\b|\bcc limit|"
             r"cash credit|debt|borrowing|lender|\bnoc\b|\blien\b"),
    # the people behind the company: promoters', directors', guarantors' own papers
    ("prom", r"promoters?|directors?'? ?(kyc|pan|aadhaa?r|itr|net ?worth|cibil|profile|resume|cv)|"
             r"\bdin\b|guarantors?|personal (itr|net ?worth|cibil|kyc|balance sheet)|"
             r"net ?worth|networth|\bnw\b|aadhaa?r|passport|voter|driving licen|"
             r"management (profile|team)|key managerial"),
    ("fin", r"financial|audited|audit report|balance ?sheet|\bbs\b|p ?& ?l|p ?and ?l|pnl|"
            r"profit|provisional|\bitr\b|income tax|26 ?as|cma|projection|forecast|"
            r"\bmis\b|ledger|trial balance|valuation|revenue|cash ?flows?|"
            r"form 3c[abd]|tax audit|computation"),
    ("kyc", r"kyc|\bpan\b|certificate of incorporation|"
            r"\bcoi\b|incorporation|\bmoa\b|\baoa\b|memorandum|articles of association|"
            r"gst ?(certificate|registration|reg)|udyam|msme|shareholding|share ?holding|"
            r"cap ?table|director|board resolution|constitution|partnership deed|"
            r"llp agreement|\blei\b|legal entity identifier"),
    # what the business does and the project being financed
    ("proj", r"\bdpr\b|project report|project|technical|ppa|offtake|land|lease deed|"
             r"environment|clearance|epc|engineering|site|capex|quotation|feasibility|\bsld\b|"
             r"single line diagram|\bga\b ?layout|layout|pvsyst|approval letters?|property papers?|"
             r"title deed|lease (deed|agreement)|land lease|\bie\b ?report|work ?orders?|\bloa\b|letter of award|purchase orders?|\bpo\b|"
             r"order book|business details|company (profile|overview)|customer list|top (ten|10) customers|"
             r"process"),
    ("deal", r"term ?sheet|mandate|\bim\b|information memorandum|teaser|pitch|deck|\bnda|"
             r"credit notes?|credit appraisal|credit memo|\bcam\b|analyst workings?|"
             r"non.?disclosure|engagement letter|loi|letter of intent|agreement|proposal|"
             r"funding request|loan application|\bipo\b|queries|query"),
    # a person's paper, known only by the honorific in its name ("ITR Shri X", "Vijay sir")
    ("prom", r"\b(mr|mrs|ms|shri|smt)\b\.? |\bsir\b"),
]
_COMPILED = [(k, re.compile(rx, re.I)) for k, rx in _RULES]

# Drive subfolder names that are a filing scheme of their own — the nine-folder
# standard ("02 Promoters & Management", "08 Sanction, Agreements & Disbursement"…) and
# Kannan's 13 (brief v2, 28 Nov 2026). Read before the generic words: "10 Sanctions,
# Agreements & Disbursements" is Evam's facility, not an existing lender's sanction.
_FOLDER_RULES: list[tuple[str | None, re.Pattern[str]]] = [(k, re.compile(rx, re.I)) for k, rx in [
    ("prom", r"promoters?\s*(and|&)?\s*(management|directors?)?|directors?\s*kyc|guarantors?"),
    ("kyc", r"company kyc|corporate documents|kyc\s*(and|&)\s*constitutional"),
    ("sanc_disb", r"sanctions?,?\s*(agreements?|and|&)|disbursements?|post.?sanction|executed documents?"),
    ("monitor", r"monitoring|collections?|stock statements?"),
    ("deal", r"deal documents?|funding requests?|credit appraisal|analyst workings?|\bcam\b"),
    ("fin", r"financial statements"),
    ("bank", r"banking\s*(and|&)\s*(existing|debt)"),
    ("comp", r"compliance\s*(and|&)\s*bureau"),
    ("proj", r"projects?,?\s*assets|business\s*(and|&)\s*(operations|project)"),
    (None, r"general correspondence|meetings?\s*(and|&)?\s*meeting records|^\s*\d*\s*meetings?\b|"
           r"^\s*\d*\s*others?\s*$"),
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
