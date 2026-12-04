"""Which Data Register folder a found file belongs in, and which files are worth keeping.

Shared by the mailbox reader (attachments) and the Drive reader (customer folders).
The folder keys are the Data Register's own sections (kyc, fin, bank, comp, proj,
deal). A Drive subfolder's name speaks first ("Financials/FY25/…" → fin), then the
file name ("HDFC statement Apr-Sep.pdf" → bank). Nothing recognisable → ``None``,
and the register files it under "From email" / "From Drive" for a person to sort.
Every file arrives as *Needs review*: this only chooses the folder, never a checklist
row, so nothing fills a required document without a person checking it.
"""

from __future__ import annotations

import re

# Order matters: the first rule that matches wins, so the narrower phrases come first
# ("bank statement" before "statement", "gst return" before "gst").
_RULES: list[tuple[str, str]] = [
    ("comp", r"gst ?returns?|gstr|cibil|crif|bureau|experian|equifax|"
             r"statutory|compliance|epf|esic|tds return|\btds\b|roc filing|tax ?documents?|pas ?filing|"
             r"\bmca\b ?filings?"),
    ("bank", r"bank ?statement|statement of account|"
             r"\b(hdfc|icici|sbi|axis|kotak|idfc|indusind|federal|canara|pnb|rbl|yes|bob|"
             r"union|indian|boi|uco|idbi)\b.{0,30}\bstatements?\b|\bsoa\b|bank|sanction letter|sanction|"
             r"loan ?(agreement|statement|outstanding)|repayment|emi|overdraft|\bod\b|\bcc limit|"
             r"cash credit|debt|borrowing|lender|stock ?statements?|stock_statement|drawing power|"
             r"sanction|\bnoc\b|lien"),
    ("fin", r"financial|audited|audit report|balance ?sheet|\bbs\b|p ?& ?l|p ?and ?l|pnl|"
            r"profit|provisional|\bitr\b|income tax|26 ?as|cma|projection|forecast|"
            r"\bmis\b|ledger|trial balance|valuation|revenue|net ?worth|\bnw\b|cash ?flows?|"
            r"form 3c[abd]|tax audit|computation"),
    ("kyc", r"kyc|\bpan\b|aadha?ar|passport|voter|driving licen|certificate of incorporation|"
            r"\bcoi\b|incorporation|\bmoa\b|\baoa\b|memorandum|articles of association|"
            r"gst ?(certificate|registration|reg)|udyam|msme|shareholding|share ?holding|"
            r"cap ?table|director|promoter|board resolution|constitution|partnership deed|"
            r"llp agreement|\bdin\b"),
    ("proj", r"\bdpr\b|project report|project|technical|ppa|offtake|land|lease deed|"
             r"environment|clearance|epc|engineering|site|capex|quotation|feasibility|\bsld\b|"
             r"single line diagram|\bga\b ?layout|layout|pvsyst|approval letters?|property papers?|"
             r"title deed|\bie\b ?report"),
    ("deal", r"term ?sheet|mandate|\bim\b|information memorandum|teaser|pitch|deck|\bnda|"
             r"credit notes?|credit appraisal|credit memo|\bcam\b|"
             r"non.?disclosure|engagement letter|loi|letter of intent|agreement|proposal|"
             r"work ?orders?|\bloa\b|letter of award|purchase orders?|\bpo\b|order book|"
             r"business details|\bipo\b|queries|query"),
]
_COMPILED = [(k, re.compile(rx, re.I)) for k, rx in _RULES]

# Drive subfolder names that are a filing scheme of their own — Kannan's 13 folders per
# company (brief v2, 28 Nov 2026). Read before the generic words: "10 Sanctions,
# Agreements & Disbursements" is Evam's deal, not an existing lender's sanction.
_FOLDER_RULES: list[tuple[str | None, re.Pattern[str]]] = [(k, re.compile(rx, re.I)) for k, rx in [
    ("kyc", r"company kyc|corporate documents|promoters?\s*(and|&)\s*management"),
    ("deal", r"deal documents?|business\s*(and|&)\s*operations|funding requests?|credit appraisal|"
             r"sanctions?,?\s*agreements|disbursements?"),
    ("fin", r"financial statements|analyst workings?"),
    ("bank", r"banking\s*(and|&)\s*existing|monitoring\s*(and|&)\s*collections?"),
    ("proj", r"projects?,?\s*assets"),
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
