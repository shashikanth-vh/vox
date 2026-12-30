"""A name for a file whose own name says nothing (release 410, Dec 2026).

"document (8).pdf", "scan0012.pdf", "IMG-20240312-WA0007.jpg", "New Microsoft Excel
Worksheet.xlsx": the desk cannot tell these apart in a folder. PRISM already reads every
file (its text, or OCR of a scan's pages) to find copies; the same first page says what
the file IS, and that becomes its name:

    Balance Sheet - FY 2023-24.pdf
    ITR-V Acknowledgement - Namita Banka - AY 2024-25.pdf
    Bank Statement - HDFC Bank - Apr 2025 to Mar 2026.pdf
    GST Registration Certificate.pdf

How a name is made, from the first page only:

1. **What it is** - the first of about seventy kinds of paper (below) whose own heading
   words appear, the one nearest the top of the page winning. Words unique to a form
   ("Form GST REG-06", "Indian Income Tax Return Acknowledgement") count anywhere on the
   page. Everyday words ("balance sheet", "sanction letter") count only as a HEADING: at
   the start of a short line among the page's first lines - a letter that merely mentions
   a sanction letter, or a report that lists a balance sheet, is not one. An identity card
   is only a page with few words on it (a consent form that lists "driving licence" is not).
2. **Whose** - a bank's name for a statement or a sanction; a person's or another
   company's name when the page is about someone other than the company the file is
   filed under (a promoter's return, a group company's balance sheet).
3. **When** - the assessment year, financial year, month or date range the page states.
4. When no kind fits, the page's own heading line is the name - only if it reads as words.
   Otherwise the file keeps its name.

Never in a name: Aadhaar, PAN, account or acknowledgement numbers. The original name is
kept (``meta.original_name``) and can be put back; a file a person named is never renamed.
"""

from __future__ import annotations

import re
from typing import Any

NAME_VERSION = 2                    # 2: a PDF page is read in the order it LOOKS (heading first)
MAX_NAME = 110                      # characters, without the extension
HEAD_CHARS = 3000                   # of the first page that are read
TOP = 700                           # "near the top": where a heading is

# Words that say nothing about a file. Mirrored in SQL (``nameless_sql``): keep to plain
# lower-case words.
GENERIC = """document documents doc docs newdoc scan scans scanned scanner scanning camscanner adobe image
images img pic pics picture photo photos file files download downloads attachment attachments untitled
unnamed noname book binder sheet worksheet workbook new microsoft excel word powerpoint presentation text pdf
jpeg jpg png xls xlsx docx ppt pptx txt csv print printout printed page pages copy copies final signed
compressed whatsapp screenshot screen shot at am pm wa dsc pxl mvimg temp tmp output export ilovepdf smallpdf
sejda merged merge combined organized rotated converted unlocked optimized reduced resized edited
of the and to""".split()
# A month is a name in its folder ("April-25.pdf" among bank statements) - except beside a
# scanner's or a phone's own word ("Adobe Scan 12 Dec 2024", "WhatsApp Image … Mar …").
MONTHS = """jan january feb february mar march apr april may jun june jul july aug august sep sept september
oct october nov november dec december mon tue wed thu fri sat sun""".split()
DEVICE = "scan scanned scanner camscanner adobe whatsapp screenshot img image photo dsc pxl".split()

_EXT_RX = re.compile(r"\.[a-z0-9]{1,6}$", re.I)
_GENERIC_SET, _MONTH_SET, _DEVICE_SET = set(GENERIC), set(MONTHS), set(DEVICE)


def says_nothing(filename: str | None) -> bool:
    """True for a name made only of generic words, numbers and dates."""
    stem = _EXT_RX.sub("", (filename or "").rsplit("/", 1)[-1].lower())
    all_words = [w for w in re.sub(r"[^a-z]+", " ", stem).split() if len(w) > 1]
    words = [w for w in all_words if w not in _GENERIC_SET]
    if not words:
        return True
    return all(w in _MONTH_SET for w in words) and any(w in _DEVICE_SET for w in all_words)


def nameless_sql(column: Any) -> Any:
    """The same test in SQL, for finding the files still to be named."""
    from sqlalchemy import and_, func, or_

    stem = func.regexp_replace(func.lower(column), r"\.[a-z0-9]{1,6}$", "")
    letters = func.regexp_replace(stem, r"[^a-z]+", " ", "g")
    bare = func.regexp_replace(letters, r"\m(" + "|".join(GENERIC) + r"|[a-z])\M", "", "g")
    no_months = func.regexp_replace(bare, r"\m(" + "|".join(MONTHS) + r")\M", "", "g")
    return or_(func.btrim(bare) == "",
               and_(func.btrim(no_months) == "", letters.op("~")(r"\m(" + "|".join(DEVICE) + r")\M")))


def ext_of(filename: str | None) -> str:
    m = _EXT_RX.search((filename or "").rsplit("/", 1)[-1])
    return m.group(0).lower() if m else ""


# --------------------------------------------------------------------------- what it is
# (name, pattern, where, wants) - ``where``: "any" = these words are the form's own and
# count anywhere on the page; "top" = only near the top. ``wants``: which of bank / party /
# period (ay, fy, month, range, date) the name carries when the page states them.
# "block" = within the first TOP characters, for what spans lines (a table's header row).
# "card" in ``wants``: only a page with few words on it.
def _k(name: str, rx: str, where: str = "top",
       wants: str = "") -> tuple[str, re.Pattern[str], str, list[str]]:
    return name, re.compile(rx, re.I), where, wants.split()


KINDS = [
    # --- tax
    _k("ITR-V Acknowledgement", r"indian income tax return acknowledgement|"
                                r"income tax return verification form|\bitr\s*-?\s*v\b",
       "any", "party ay"),
    _k("Income Tax Return", r"indian income tax return\b|\bitr\s*-?\s*[1-7]\b", "any", "party ay"),
    _k("Computation of Income", r"computation of (total )?income|statement of (total )?income",
       "top", "party ay"),
    _k("Form 26AS", r"form\s*(no\.?\s*)?26\s*as\b|annual tax statement", "any", "party ay"),
    _k("Form 16", r"form\s*(no\.?\s*)?16a?\b.{0,80}certificate|certificate under section 203",
       "any", "party ay"),
    _k("Tax Audit Report (Form 3CA-3CD)", r"form\s*(no\.?\s*)?3c[abd]\b", "any", "party ay"),
    _k("Income Tax Intimation", r"intimation u/?s\.? ?143|intimation under section 143", "any", "party ay"),
    _k("TDS Challan", r"challan\s*(no\.?\s*)?(/\s*)?itns\s*28[01]|tds challan|challan receipt",
       "any", "month"),
    _k("GST Registration Certificate", r"form\s*gst\s*reg\s*-?\s*0?6|registration certificate.{0,120}gstin",
       "any", ""),
    _k("GSTR-3B", r"gstr\s*-?\s*3b", "any", "month fy"),
    _k("GSTR-1", r"gstr\s*-?\s*1\b", "any", "month fy"),
    _k("GSTR-9", r"gstr\s*-?\s*9c?\b", "any", "fy"),
    _k("GSTR-2A / 2B", r"gstr\s*-?\s*2[ab]\b", "any", "month fy"),
    _k("GST Payment Challan", r"gst (payment )?challan|form gst pmt", "any", "month"),
    _k("PF / ESI Challan", r"provident fund.{0,60}challan|\bepfo\b.{0,80}challan|\besic?\b.{0,60}challan|"
                           r"electronic challan cum return",
       "block", "month"),
    # --- identity
    _k("PAN Card", r"permanent account number card|"
                   r"income tax department.{0,120}(govt\.?|government) of india", "any", "card party"),
    _k("Aadhaar Card", r"unique identification authority|\buidai\b|aadhaar\s*-\s*aam|"
                       r"aadhaar.{0,300}\b\d{4}\s\d{4}\s\d{4}\b|"
                       r"\b\d{4}\s\d{4}\s\d{4}\b.{0,300}aadhaar|"
                       r"government of india.{0,300}\b\d{4}\s\d{4}\s\d{4}\b", "any", "card"),
    _k("Passport", r"republic of india.{0,60}passport|\bpassport no\b", "any", "card party"),
    _k("Driving Licence", r"driving licen[cs]e", "any", "card party"),
    _k("Voter ID", r"election commission of india|elector'?s? photo identity", "any", "card party"),
    _k("Cancelled Cheque", r"cancel+ed cheque|\bcancel+ed\b.{0,200}\bifsc?\b|\bifsc?\b.{0,200}\bcancel+ed\b",
       "any", "card bank"),
    # --- company papers
    _k("Certificate of Incorporation", r"certificate of incorporation", "top", "party"),
    _k("Memorandum of Association", r"memorandum of association", "top", "party"),
    _k("Articles of Association", r"articles of association", "top", "party"),
    _k("Udyam Registration Certificate", r"udyam registration (certificate|number)|udyog aadhaar",
       "top", "party"),
    _k("Importer-Exporter Code", r"importer[- ]exporter code|\biec\b.{0,40}certificate", "top", "party"),
    _k("Shops & Establishments Certificate", r"shops? (and|&) (commercial )?establishments?", "top", ""),
    _k("Factory Licence", r"licen[cs]e to work a factory|factories act.{0,80}licen[cs]e", "top", ""),
    _k("Trade Licence", r"trade licen[cs]e", "top", ""),
    _k("Consent to Operate", r"consent (to|for) (operate|establish)|pollution control board", "top", ""),
    _k("Board Resolution", r"(certified )?(true )?copy of (the )?resolution|board resolution|"
                           r"resolution passed (at|by) the (meeting of the )?board",
       "top", "party date"),
    # the extract a lender asks for, typed across the letterhead in one run (release 424)
    _k("Board Resolution", r"certified (true )?copy of (the )?minutes of (the )?.{0,40}board meeting|"
                           r"copy of (the )?minutes of (the )?.{0,40}meeting.{0,60}of the board of directors",
       "block", "party date"),
    _k("Shareholding Pattern", r"share ?holding pattern|list of share ?holders", "top", "party date"),
    _k("List of Directors", r"list of directors|details of directors", "top", "party"),
    _k("MCA Master Data", r"company master data|llp master data", "top", "party"),
    _k("Company Profile", r"company profile|corporate profile|about (the company|us)\b", "top", "party"),
    _k("Notice of General Meeting", r"notice of (the )?(annual|extra-?ordinary) general meeting",
       "top", "party"),
    _k("Notice of General Meeting", r"notice is hereby given.{0,120}general meeting", "block", "party"),
    _k("Form {0}-{1}", r"\bform\s*(?:no\.?\s*)?(aoc|mgt|dir|inc|pas|chg|adt|dpt|sh)\s*-?\s*(\d{1,2}[a-z]?)\b",
       "top", "party fy"),
    # --- financials
    _k("Independent Auditor's Report", r"independent auditor'?s?'? report", "top", "party fy"),
    _k("Directors' Report", r"director'?s'? reports?|board'?s'? report|report of the (board of )?directors",
       "top", "party fy"),
    _k("Annual Report", r"\bannual report\b", "top", "party fy"),
    _k("Financial Statements", r"(standalone|consolidated)? ?financial statements? for (the )?(period|year)",
       "top", "party fy"),
    _k("Notes to Financial Statements",
       r"notes (forming part of|to|on) (the )?(financial statements|accounts)", "top", "party fy"),
    _k("Audited Financial Statements", r"audited financial (statements?|results)", "top", "party fy"),
    _k("Provisional Financial Statements",
       r"provisional (balance sheet|financials?|financial statements?|profit)", "top", "party fy"),
    _k("Balance Sheet", r"balance sheet as (at|on)|\bbalance sheet\b", "top", "party fy"),
    _k("Balance Sheet", r"equity and liabilities.{0,200}"
                        r"(share ?holders?'? ?funds?|equity share capital|share capital)",
       "block", "party fy"),
    _k("Profit & Loss Statement", r"(statement of )?profit (and|&) loss|trading (and|&) profit",
       "top", "party fy"),
    _k("Profit & Loss Statement", r"revenue from operations.{0,300}\btotal (income|revenue|expenses)\b",
       "block", "party fy"),
    _k("Cash Flow Statement", r"cash flow statement|statement of cash flows?", "top", "party fy"),
    _k("Trial Balance", r"trial balance", "top", "party fy"),
    _k("CMA Data", r"\bcma data\b|credit monitoring arrangement", "top", "party"),
    _k("Projected Financials", r"projected (balance sheet|financials?|profit|cash flow)|"
                               r"financial projections?", "top", "party"),
    _k("Net Worth Certificate", r"net ?worth certificate|certificate of net ?worth|statement of net ?worth",
       "top", "party date"),
    _k("CA Certificate", r"to whom(soever)? it may concern.{0,400}chartered accountants?|"
                         r"chartered accountants?.{0,300}to whom(soever)? it may concern",
       "block", "party date"),
    _k("Debtors Ageing", r"(debtors?|receivables?) age?ing|age?ing of (debtors?|receivables?)",
       "top", "date"),
    _k("Creditors Ageing", r"(creditors?|payables?) age?ing|age?ing of (creditors?|payables?)",
       "top", "date"),
    _k("Stock Statement", r"stock statement|statement of stock|inventory statement", "top", "month date"),
    _k("Sales Summary", r"sales (summary|register)|month ?wise sales", "top", "fy range"),
    # --- banking and borrowings
    _k("Bank Statement", r"statement of account\b(?!s)|account statement|"
                         r"statement (for|of) (the )?(a/?c|account)\b(?!s)",
       "top", "bank range"),
    _k("Bank Statement",
       r"\bnarration\b.{0,80}\b(withdrawals?|debit)\b.{0,80}\b(deposits?|credit)\b.{0,60}\bbalance\b",
       "block", "bank range"),
    # a sanction, said by the lender - not a letter that mentions one
    _k("Sanction Letter",
       r"sanction letter\b(?! (dated|dt|no|ref|of|from|issued|and|is|was|as|attached|copy))|"
       r"letter of sanction|sanction of (the )?(following )?(credit|loan|term loan|working capital|facilit)",
       "top", "bank date"),
    _k("Sanction Letter", r"pleased to sanction|"
                          r"(pleased to|hereby) (inform|advise|convey).{0,60}(has|have) (been )?sanctioned|"
                          r"facilit(y|ies) (has|have) been sanctioned|"
                          r"sanctioned the following", "block", "bank date"),
    _k("Loan Statement of Account", r"loan (account )?statement|statement of loan account",
       "top", "bank range"),
    _k("Repayment Schedule", r"repayment schedule|amorti[sz]ation schedule", "top", "bank"),
    _k("No Dues Certificate", r"no dues? certificate|no objection certificate", "top", "bank date"),
    _k("CIBIL Consent Letter", r"consent.{0,120}(cibil|credit information|credit bureau)|"
                               r"authori[sz]e.{0,120}\bcibil\b",
       "top", "party date"),
    _k("Credit Bureau Report", r"credit information report|cibil (report|score|rank|msme rank|transunion)|"
                               r"(commercial|consumer|company) credit report|"
                               r"(experian|equifax|crif).{0,40}report", "top", "party date"),
    _k("Credit Rating Letter", r"rating (letter|rationale)|ratings? assigned|has assigned.{0,60}rating",
       "top", "date"),
    _k("Term Sheet", r"indicative term ?sheet|\bterm ?sheet\b", "top", "date"),
    _k("Loan Agreement", r"(loan|facility|credit facility) agreement", "top", "bank date"),
    _k("Deed of Hypothecation", r"deed of hypothecation|hypothecation deed", "top", "bank date"),
    _k("Deed of Guarantee", r"deed of guarantee|guarantee deed|personal guarantee", "top", "party date"),
    _k("Demand Promissory Note", r"demand promissory note", "top", "date"),
    # --- projects, assets, operations
    _k("Valuation Report", r"valuation report|report (on|of) valuation", "top", "date"),
    _k("Title Search Report", r"title (search|investigation) report|legal scrutiny report", "top", "date"),
    _k("Sale Deed", r"\bsale deed\b|deed of (absolute )?sale", "top", "date"),
    _k("Lease / Rent Agreement", r"(lease|rent(al)?|leave (and|&) licen[cs]e) (deed|agreement)",
       "top", "date"),
    _k("Power Purchase Agreement", r"power purchase agreement", "top", "party date"),
    _k("Detailed Project Report", r"detailed project report|\bproject report\b|techno[- ]economic",
       "top", "party"),
    _k("Insurance Policy", r"insurance policy|policy schedule|certificate of insurance", "top", "date"),
    _k("Electricity Bill", r"electricity bill|energy bill", "top", "month"),
    _k("Purchase Order", r"\bpurchase order\b", "top", "party date"),
    _k("Work Order", r"\bwork order\b|letter of (award|intent)", "top", "party date"),
    _k("Tax Invoice", r"\btax invoice\b|\bproforma invoice\b", "top", "party date"),
    _k("E-Way Bill", r"e-?way bill", "top", "date"),
    _k("Information Memorandum", r"information memorandum|investment memorandum|\bteaser\b", "top", "party"),
    _k("Credit Appraisal Memorandum", r"credit appraisal (memorandum|memo|note)", "top", "party date"),
    _k("Mandate Letter", r"mandate letter|letter of mandate|engagement letter", "top", "party date"),
]

# Banks and lenders, as a statement or a sanction letter prints them.
_BANKS = [
    ("State Bank of India", r"state bank of india|\bsbi\b"), ("HDFC Bank", r"hdfc bank"),
    ("ICICI Bank", r"icici bank"),
    ("Axis Bank", r"axis bank"), ("Kotak Mahindra Bank", r"kotak mahindra|kotak bank"),
    ("Union Bank of India", r"union bank of india"), ("Canara Bank", r"canara bank"),
    ("Bank of Baroda", r"bank of baroda"), ("Punjab National Bank", r"punjab national bank"),
    ("Bank of India", r"\bbank of india\b"), ("Indian Bank", r"\bindian bank\b"),
    ("Indian Overseas Bank", r"indian overseas bank"), ("Central Bank of India", r"central bank of india"),
    ("UCO Bank", r"uco bank"), ("Bank of Maharashtra", r"bank of maharashtra"), ("IDBI Bank", r"idbi bank"),
    ("IndusInd Bank", r"indusind bank"), ("Yes Bank", r"\byes bank\b"), ("IDFC First Bank", r"idfc first"),
    ("Federal Bank", r"federal bank"), ("RBL Bank", r"rbl bank"), ("Bandhan Bank", r"bandhan bank"),
    ("South Indian Bank", r"south indian bank"), ("Karur Vysya Bank", r"karur vysya"),
    ("City Union Bank", r"city union bank"), ("DCB Bank", r"dcb bank"), ("Karnataka Bank", r"karnataka bank"),
    ("AU Small Finance Bank", r"au small finance"), ("ESAF Small Finance Bank", r"esaf"),
    ("Tata Capital", r"tata capital"), ("Bajaj Finance", r"bajaj finance|bajaj finserv"),
    ("Aditya Birla Capital", r"aditya birla (capital|finance)"),
    ("Godrej Capital", r"godrej (capital|finance)"),
    ("L&T Finance", r"l\s*&\s*t finance"), ("Northern Arc", r"northern arc"), ("SIDBI", r"\bsidbi\b"),
    ("Poonawalla Fincorp", r"poonawalla"), ("Cholamandalam", r"cholamandalam"),
    ("Shriram Finance", r"shriram finance"),
    ("Mahindra Finance", r"mahindra (&|and) mahindra financial|mahindra finance"),
]
_BANK_RX = [(n, re.compile(rx, re.I)) for n, rx in _BANKS]

_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_MON = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
        r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_YEARS = r"(20\d\d)\s*[-–/]\s*(20)?(\d\d)\b"
_AY_RX = re.compile(r"(?:assessment year|a\.?\s?y\.?)\s*[:\-]?\s*" + _YEARS, re.I)
_FY_RX = re.compile(r"(?:financial year|fin(?:ancial)?\.? ?yr|f\.?\s?y\.?|year)\s*[:\-]?\s*" + _YEARS, re.I)
_ASAT_RX = re.compile(r"(?:as (?:at|on)|(?:year|period) end(?:ed|ing)(?: on)?)\s*[:\-]?\s*"
                      r"(\d{1,2})(?:st|nd|rd|th)?[\s\-./,]*"
                      + _MON + r"[\s\-./,]*(20\d\d)", re.I)
_ASAT_NUM_RX = re.compile(r"(?:as (?:at|on)|(?:year|period) end(?:ed|ing)(?: on)?)\s*[:\-]?\s*"
                          r"(\d{1,2})[./-](\d{1,2})[./-](20\d\d)", re.I)
_MONTH_RX = re.compile(r"(?:for the month of|month\s*[:\-]|tax period\s*[:\-]?|return period\s*[:\-]?|"
                       r"bill(?:ing)? (?:month|period)\s*[:\-]?)\s*"
                       + _MON + r"[\s,\-']*(20\d\d)", re.I)
_DMY = r"(\d{1,2})[./-](\d{1,2})[./-](20\d\d|\d\d)"
_RANGE_RX = re.compile(r"(?:from|period|between)?\s*[:\-]?\s*" + _DMY
                       + r"\s*(?:to|till|until|and|-|–)\s*[:\-]?\s*" + _DMY, re.I)
# GST returns print the year and the month apart: "Year 2024-25 ... Period March"
_MONTH_ONLY_RX = re.compile(r"(?:tax period|return period|period|month)\s*[:\-]?\s*" + _MON + r"\b", re.I)
_ANY_SPAN_RX = re.compile(_YEARS)
_RANGE_MON_RX = re.compile(r"(\d{1,2})[\s\-]*" + _MON
                           + r"[\s\-,]*(20\d\d)\s*(?:to|till|until|-|–)\s*(\d{1,2})[\s\-]*"
                           + _MON + r"[\s\-,]*(20\d\d)", re.I)
_DATE_RX = re.compile(r"(?:dated?|date)\s*[:\-]?\s*(\d{1,2})(?:st|nd|rd|th)?[\s./-]*(?:" + _MON
                      + r"|(\d{1,2}))[\s./,-]*(20\d\d)", re.I)


def _mon(word: str) -> int:
    return _MONTHS.index(word[:3].lower()) + 1


def _my(m: int, y: int) -> str:
    return f"{_MONTHS[m - 1].title()} {y}"


def _span(y1: str, y2: str) -> str | None:
    a, b = int(y1), int(y2)
    return f"{a}-{b:02d}" if (a + 1) % 100 == b else None


def _fy_of(month: int, year: int) -> str:
    start = year if month >= 4 else year - 1
    return f"FY {start}-{(start + 1) % 100:02d}"


def period(head: str, wants: list[str]) -> str | None:
    """The period the page states, in the first form the kind asks for."""
    for w in wants:
        if w == "ay":
            m = _AY_RX.search(head)
            if m and (s := _span(m.group(1), m.group(3))):
                return f"AY {s}"
        elif w == "fy":
            m = _FY_RX.search(head)
            if m and (s := _span(m.group(1), m.group(3))):
                return f"FY {s}"
            m = _ASAT_RX.search(head)
            if m:
                return _fy_of(_mon(m.group(2)), int(m.group(3)))
            m = _ASAT_NUM_RX.search(head)
            if m and 1 <= int(m.group(2)) <= 12:
                return _fy_of(int(m.group(2)), int(m.group(3)))
            m = _RANGE_RX.search(head)             # "for period 01/04/2024 to 31/03/2025"
            if m and (m.group(1), m.group(2), m.group(4), m.group(5)) == ("01", "04", "31", "03"):
                return _fy_of(4, int(m.group(3)) + (2000 if len(m.group(3)) == 2 else 0))
            m = re.search(r"(?:as (?:at|on)|(?:year|period) ended?(?: on)?)\s*" + _MON
                          + r"\s*(\d{1,2})(?:st|nd|rd|th)?,?\s*(20\d\d)", head, re.I)
            if m:                                  # "as at March 31, 2025", "year ended March 31, 2025"
                return _fy_of(_mon(m.group(1)), int(m.group(3)))
        elif w == "month":
            m = _MONTH_RX.search(head)
            if m:
                return _my(_mon(m.group(1)), int(m.group(2)))
            m, y = _MONTH_ONLY_RX.search(head), _ANY_SPAN_RX.search(head)
            if m and y and _span(y.group(1), y.group(3)):
                mon = _mon(m.group(1))
                return _my(mon, int(y.group(1)) + (0 if mon >= 4 else 1))
        elif w == "range":
            m = _RANGE_MON_RX.search(head)
            if m:
                return f"{_my(_mon(m.group(2)), int(m.group(3)))} to {_my(_mon(m.group(5)), int(m.group(6)))}"
            m = _RANGE_RX.search(head)
            if m and 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(5)) <= 12:
                y1, y2 = (int(g) + (2000 if len(g) == 2 else 0) for g in (m.group(3), m.group(6)))
                a, b = _my(int(m.group(2)), y1), _my(int(m.group(5)), y2)
                return a if a == b else f"{a} to {b}"
        elif w == "date":
            m = _DATE_RX.search(head)
            if m:
                mon = _mon(m.group(2)) if m.group(2) else int(m.group(3))
                if 1 <= mon <= 12 and 1 <= int(m.group(1)) <= 31:
                    return f"{int(m.group(1)):02d} {_MONTHS[mon - 1].title()} {m.group(4)}"
    return None


# --------------------------------------------------------------------------- whose
_CORP_RX = re.compile(r"\b(private limited|pvt\.? ?ltd\.?|limited|ltd\.?|llp)\b", re.I)
_ENTITY_RX = re.compile(
    r"((?:\(?[A-Za-z0-9][A-Za-z0-9&.,'/\-]*\)?[ \t]+){1,8}"
    r"(?i:private limited|pvt\.? ?ltd\.?|limited|ltd\.?|llp))(?![A-Za-z])")
_BEFORE_NAME = set("""of for to m/s m/s. messrs messrs. the members shareholders name by with from is are
that this a an office reg regd registered statements accounts company regarding between and/or""".split())
_NOT_PARTY_RX = re.compile(
    r"chartered accountants?|& co\b|and co\b|associates|advocates?|\bbank\b|financ|capital|"
    r"insurance|depository|registrar|government|ministry|department|authority|board|"
    r"corporation of india|services limited$", re.I)
_PERSON_RX = re.compile(
    r"(?i:\bname\b\s*(?:of (?:the )?(?:assessee|deductee|employee|applicant|holder))?)\s*[:\-/]?\s*\n?\s*"
    r"((?:(?:mr|mrs|ms|shri|smt|dr)\.? )?[A-Z][A-Za-z.]{1,20}(?: [A-Z][A-Za-z.]{0,20}){1,3})\b")
_RELATIVE_RX = re.compile(r"(father|husband|mother|guardian|spouse)(['\u2019]?s)?$", re.I)


def person_match(text: str) -> re.Match[str] | None:
    """The person a form names — not their father or husband ("Father's Name …")."""
    for m in _PERSON_RX.finditer(text):
        if not _RELATIVE_RX.search(text[max(0, m.start() - 14):m.start()].strip()):
            return m
    return None


_NOT_PERSON = set("""of the and address father fathers date birth pan aadhaar number status assessment year
form income tax department government india permanent account card signature male female gender name
designation filed original revised return""".split())


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _same_party(name: str, companies: list[str]) -> bool:
    k = _squash(_CORP_RX.sub(" ", name))
    for c in companies:
        ck = _squash(_CORP_RX.sub(" ", c))
        if k and ck and (k == ck or k.startswith(ck) or ck.startswith(k)):
            return True
    return False


def _title(s: str) -> str:
    """ALL CAPS → Title Case, short words and acronyms kept."""
    s = " ".join(s.split())
    if s.upper() != s:
        # mixed case is kept; a stray lower-case word in a name is put right ("Inframat industries")
        return " ".join(w.capitalize() if w.islower() and len(w) > 3 else w for w in s.split())
    small = {"of", "and", "the", "for", "to", "in", "on", "as", "at", "by", "or"}
    out = []
    for i, w in enumerate(s.split()):
        low = w.lower()
        if i and low in small:
            out.append(low)
        elif len(w) <= 3 and w.isalpha() and low not in {"pvt", "ltd", "co", "new", "sri", "sun", "one",
                                                         "all", "for"}:
            out.append(w)                                    # an acronym: GST, PAN, LLP
        else:
            out.append(w.capitalize() if "." not in w else w.title())
    return " ".join(out)


def party(head: str, companies: list[str]) -> str | None:
    """Whose paper this is, when it is NOT the company it is filed under: another company
    printed near the top, else the person named on the form."""
    for m in _ENTITY_RX.finditer(head[:TOP]):
        words = m.group(1).split()
        # "To the Members of Inframat Alloys Private Limited": the name starts after "of"
        cut = max((i for i, w in enumerate(words[:-1]) if w.lower().strip(",:-") in _BEFORE_NAME
                   or w.endswith((",", ":")) or not w[:1].isalnum()), default=-1)
        name = " ".join(words[cut + 1:]).strip(" .-")
        if len(_squash(_CORP_RX.sub(" ", name))) < 4 or not name[:1].isupper():
            continue                                   # only the tail was left
        if _NOT_PARTY_RX.search(name) or len(_squash(name)) < 6:
            continue
        return None if _same_party(name, companies) else _title(name)
    pm = person_match(head[:HEAD_CHARS])
    if pm:
        name = re.sub(r"^(mr|mrs|ms|shri|smt|dr)\.? ", "", " ".join(pm.group(1).split()), flags=re.I)
        words = name.split()
        if (2 <= len(words) <= 4 and all(w.strip(".").isalpha() for w in words)
                and not any(w.lower().strip(".") in _NOT_PERSON for w in words)
                and not _same_party(name, companies)):
            return _title(name)
    return None


_TABLE_START_RX = re.compile(
    r"\b(narration|particulars|withdrawals?|chq|cheque no|transaction (date|details)|value d(ate|t))\b", re.I)


def bank(head: str, *, statement: bool = False) -> str | None:
    """The bank printed at the head of the page. On a statement: only above the
    transactions, whose narrations name every bank money came from."""
    m = _TABLE_START_RX.search(head) if statement else None
    top = head[:min(400, m.start() if m else 400)] if statement else head[:1500]
    hits = [(h.start(), n) for n, rx in _BANK_RX if (h := rx.search(top))]
    return min(hits)[1] if hits else None


# --------------------------------------------------------------------------- the heading
_SKIP_LINE_RX = re.compile(
    r"^(dear|to\b|respected|hi\b|hello|sir\b|madam|ref(erence)?\b|date[d:]?\b|subject\b|sub\b|"
    r"kind attn|attn|page \d|from\b|cin\b|gstin\b|pan\b|phone|tel\b|mob|e-?mail|www\.|http|"
    r"regd|registered office|address|plot|door|flat|no\.|"
    r"the (branch |chief |general |senior |asst\.? |assistant |deputy )*(manager|director|officer|"
    r"secretary|commissioner|registrar|president|chairman)|m/s|messrs|yours|thanking|regards|"
    r"kind attention|attention)", re.I)
# Words of an address or a letterhead: a line with one is not what the page is about.
_ADDRESS_RX = re.compile(
    r"\b(road|rd|street|nagar|post|dist|district|taluk|village|floor|building|tower|plot|sector|phase|"
    r"layout|colony|cross|main|near|opp|pin|india|bangalore|bengaluru|mumbai|delhi|chennai|hyderabad|"
    r"pune|kolkata|gurugram|gurgaon|noida|ahmedabad|coimbatore|hosur|tamil ?nadu|karnataka|maharashtra|"
    r"telangana|andhra|gujarat|haryana|rajasthan|kerala|border|office|branch|location|website|"
    r"private limited|pvt|ltd|llp|associates|chartered accountants?)\b", re.I)
_TABLE_RX = re.compile(
    r"\b(particulars?|note no|amount|amt|s\.? ?no|sr\.? ?no|date|narration|current year|previous year|"
    r"debit|credit|balance|qty|quantity|rate|total|description|remarks)\b", re.I)
# An ALL-CAPITALS line is a title only when it names a kind of paper: a village or a
# panchayat in a letterhead is in capitals too.
_PAPER_WORD_RX = re.compile(
    r"\b(reports?|statements?|certificates?|letters?|agreements?|deeds?|profiles?|lists?|schedules?|details|"
    r"summary|notes?|memo(randum)?|proposals?|offers?|quotations?|invoices?|orders?|receipts?|applications?|"
    r"forms?|declarations?|undertakings?|resolutions?|minutes|notices?|polic(y|ies)|licen[cs]es?|registers?|"
    r"returns?|computation|projections?|estimates?|valuation|brochure|presentation|plans?|budgets?|analysis|"
    r"age?ing|data|sheets?|accounts?|confirmations?|consents?|authori[sz]ations?|mandates?|sanctions?|terms|"
    r"annexures?|workings?|calculations?|reconciliations?|ledgers?|queries|clarifications?|replies|responses?)\b",
    re.I)
_DANGLING_RX = re.compile(r"\b(of|for|the|and|to|in|on|with|by|at|from|as|a|an|&)$", re.I)
_SUBJECT_RX = re.compile(r"^\s*(?:sub(?:ject)?|reg(?:arding)?|re)\s*[:.\-]+\s*(.{8,120})$", re.I | re.M)


def heading(head: str, companies: list[str]) -> str | None:
    """What the page says it is, when no kind fits: a letter's subject line, or an
    ALL-CAPITALS title among its first lines. (Any line that merely looks like a title was
    tried and gave place names and letterheads: a wrong name is worse than "document (8)".)"""
    lines = [ln for ln in head[:1000].splitlines()[:10] if ln.strip() and ln.upper() == ln]
    m = _SUBJECT_RX.search(head[:1500])
    if m:
        lines = [m.group(1), *lines]                   # a letter says what it is about
    for i, raw in enumerate(lines):
        line = " ".join(raw.split()).strip(" .:-_|*#")
        if not (12 <= len(line) <= 90) or _SKIP_LINE_RX.match(line) or _ADDRESS_RX.search(line):
            continue
        if raw.rstrip().endswith((",", ";")) or not line.isascii():
            continue                                   # part of an address; a decorated brochure
        alpha = sum(c.isalpha() for c in line)
        plain = sum(c.isalnum() or c in " .,/&()'-" for c in line)
        words = re.findall(r"[A-Za-z]{3,}", line)
        tokens = line.split()
        if plain / len(line) < 0.95 or alpha / len(line) < 0.55 or len(words) < 2:
            continue
        if line[0].isdigit() or line[0] in "([" or re.match(r"([ivxlIVXL]{1,5}|[A-Za-z])[.)] ", line):
            continue                                   # a numbered row or a list item
        if (sum(1 for t in tokens if re.search(r"[A-Za-z]", t) and re.search(r"\d", t))
                or any(len(t) > 22 for t in tokens)):
            continue                                   # codes and reference strings
        if len(_TABLE_RX.findall(line)) >= 2:
            continue                                   # a table's header row
        caps = sum(1 for t in tokens if t[:1].isupper())
        subject = bool(m) and i == 0
        if caps / len(tokens) < 0.6 and not subject:
            continue                                   # a sentence, not a title (a subject line may be one)
        if _DANGLING_RX.search(line):
            continue                                   # cut off at the line's end ("OFFER FOR THE SUPPLY OF")
        if not subject and not _PAPER_WORD_RX.search(line):
            continue                                   # capitals, but a place or a name — not a kind of paper
        # OCR noise reads as "words" with no vowels or one letter repeated
        if (sum(1 for w in words if re.search(r"[aeiouAEIOU]", w) and len(set(w.lower())) > 1)
                / len(words) < 0.8):
            continue
        if _same_party(line, companies) or len(words) < 3:
            continue                                   # a letterhead, or too little to be a name
        return _title(line)
    return None


# --------------------------------------------------------------------------- the name
_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
                         "\u2013": "-", "\u2014": "-"})
_BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def _clean(name: str) -> str:
    name = " ".join(_BAD_CHARS.sub(" ", name).split()).strip(" .-")
    return name[:MAX_NAME].rstrip(" .-")


TOP_LINES = 16                      # a heading is among these
TOP_ROWS = 4                        # …of a spreadsheet: its title rows
CARD_WORDS = 150                    # an identity card has few words on it
_LIST_ITEM_RX = re.compile(r"\s*(\(?\d{1,2}[.)]|\(?[a-z][.)]|[ivx]{1,4}[.)]|[-*\u2022])\s", re.I)


def suggest(head: str | None, companies: list[str] | None = None, *,
            sheet: bool = False) -> dict[str, str] | None:
    """``{"name", "how"}`` for a first page, or None when the page does not say what it is.
    ``sheet``: the page is a spreadsheet's first rows (only its title rows can name it)."""
    head = (head or "")[:HEAD_CHARS].translate(_QUOTES)
    if len(re.findall(r"[A-Za-z]{3,}", head)) < 3:
        return None
    companies = [c for c in (companies or []) if c]
    # each line's spaces squeezed (a letterhead's padding must not push the heading away)
    head = "\n".join(" ".join(ln.split()) for ln in head.splitlines() if ln.strip())
    flat = " ".join(head.split())
    lines = head.split("\n")[:(TOP_ROWS if sheet else TOP_LINES)]
    few_words = len(re.findall(r"[A-Za-z]{2,}", head)) <= CARD_WORDS
    best: tuple[int, int, Any] | None = None
    for order, kind in enumerate(KINDS):
        name, rx, where, wants = kind
        if "card" in wants and not few_words:
            continue
        m, pos = None, 0
        if where == "any":
            m = rx.search(flat)
            pos = m.start() if m else 0
        elif where == "block":
            m = rx.search(flat[:TOP])
            pos = m.start() if m else 0
        else:
            # a heading: at the start of a short line among the page's first lines
            offset = 0
            for ln in lines:
                if len(ln) <= 90 and not _LIST_ITEM_RX.match(ln):
                    hit = rx.search(ln)
                    if hit and hit.start() <= 30:
                        m, pos = hit, offset + hit.start()
                        break
                offset += len(ln) + 1
        if m and (best is None or (pos, order) < best[:2]):
            best = (pos, order, (name.format(*(g.upper() for g in m.groups() if g)) if "{" in name else name,
                                 *kind[1:], name))
    if best is None:
        h = None if sheet else heading(head, companies)
        return {"name": _clean(h), "how": "its heading"} if h else None
    name, _, _, wants, kind_name = best[2]
    parts = [name]
    if "bank" in wants and (b := bank(flat, statement=name == "Bank Statement")):
        parts.append(b)
    if "party" in wants and (p := party(head, companies)):
        parts.append(p)
    if when := period(flat, [w for w in wants if w in ("ay", "fy", "month", "range", "date")]):
        parts.append(when)
    # "kind": which of KINDS the page is (release 416: it also says which folder it goes in)
    return {"name": _clean(" - ".join(parts)), "how": "what its first page says", "kind": kind_name}


def unique(name: str, ext: str, taken: set[str]) -> str:
    """``name + ext``, numbered when the company already has a file called that."""
    cand, n = f"{name}{ext}", 1
    while cand.lower() in taken:
        n += 1
        cand = f"{name} ({n}){ext}"
    return cand


# --------------------------------------------------------------------------- applying it
def owed(filename: str | None, meta: dict[str, Any] | None) -> bool:
    """A nameless file PRISM has not tried to name yet."""
    try:
        tried = int((meta or {}).get("name_v") or 0)
    except (TypeError, ValueError):
        tried = 0
    return tried < NAME_VERSION and says_nothing(filename)


async def apply(session: Any, tenant_id: Any, d: Any, head: str | None, meta: dict[str, Any], *,
                actor: str = "PRISM") -> str | None:
    """Name ``d`` from its first page when its own name says nothing. ``meta`` is the
    document's meta being built (the caller stores it). Returns the new name, or None.

    The original name is kept in ``meta.original_name``; a file that was named before
    (by PRISM or put back by a person) is left alone."""
    from datetime import UTC, datetime

    from sqlalchemy import func, select

    from app.db.base import AuditLog
    from app.models import Document, Entity

    old = d.original_filename or d.title
    if not says_nothing(old):
        return None
    meta["name_v"] = NAME_VERSION                   # tried: not looked at again
    if meta.get("original_name") or meta.get("name_kept"):
        return None
    companies: list[str] = []
    if d.entity_id is not None:
        e = await session.get(Entity, d.entity_id)
        if e is not None:
            companies = [x for x in (e.display_name, e.legal_name) if x]
    s = suggest(head, companies, sheet=ext_of(old) in (".xlsx", ".xlsm", ".xls", ".csv"))
    if not s or not s["name"]:
        return None
    await session.flush()                           # names given earlier in this pass count
    taken = {str(x).lower() for x in (await session.execute(
        select(func.coalesce(Document.original_filename, Document.title)).where(
            Document.tenant_id == tenant_id, Document.entity_id == d.entity_id, Document.id != d.id,
            Document.deleted_at.is_(None),
            Document.status.notin_(("Superseded", "Removed", "Rejected"))))).scalars() if x}
    new = unique(s["name"], ext_of(old), taken)
    if d.title in (None, "", old) or says_nothing(d.title):
        d.title = new[:300]
    d.original_filename = new[:300]
    meta["original_name"] = old
    meta["named"] = {"by": "PRISM", "how": s["how"], "at": datetime.now(UTC).isoformat()}
    session.add(AuditLog(tenant_id=tenant_id, actor=actor, action="document.named", resource_type="documents",
                         resource_id=str(d.id), changes={"from": old, "to": new, "how": s["how"]}))
    return new


async def restore(session: Any, tenant_id: Any, d: Any, *, actor: str) -> str:
    """Put the original name back, for good: PRISM does not name this file again."""
    from app.db.base import AuditLog

    meta = dict(d.meta or {})
    old = meta.pop("original_name", None)
    if not old:
        return d.original_filename or d.title
    was = d.original_filename
    if d.title == was:
        d.title = old[:300]
    d.original_filename = old[:300]
    meta.pop("named", None)
    meta.update(name_kept=True, name_v=NAME_VERSION)
    d.meta = meta
    d.updated_by = actor
    session.add(AuditLog(tenant_id=tenant_id, actor=actor, action="document.name_restored",
                         resource_type="documents", resource_id=str(d.id), changes={"from": was, "to": old}))
    await session.flush()
    return old
