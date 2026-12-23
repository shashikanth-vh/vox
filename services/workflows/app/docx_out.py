"""Markdown → .docx, stdlib only — the mirror of ``extract_text``'s docx branch.

The workbench conversation ends with the CAM's text sitting in the box as Markdown.
The analyst's deliverable is a WORD file (the committee reads Word, the template is
Word), so this module renders that Markdown into a properly-styled .docx: real
Heading styles (the document outline works in Word's navigation pane), bold/italic/
code runs, bullet and numbered lists, tables with borders, and an Arial base font.

Deliberately dependency-free: a .docx is a zip of a few XML parts, and PRISM already
READS them with the stdlib — writing them the same way keeps the image unchanged.
What this is NOT: a full Markdown engine. It covers what the drafting engine actually
emits (headings, emphasis, lists, tables, code fences); anything else lands as plain
paragraph text rather than being dropped.
"""

from __future__ import annotations

import io
import re
import zipfile
from xml.sax.saxutils import escape

_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'

_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
    '</Types>')

_ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
    '</Relationships>')

_DOC_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    '</Relationships>')


def _style(sid: str, name: str, size_half_pts: int, *, bold: bool = True,
           outline: int | None = None, color: str | None = None,
           space_before: int = 240, space_after: int = 120) -> str:
    ppr = (f'<w:pPr><w:keepNext/><w:spacing w:before="{space_before}" w:after="{space_after}"/>'
           + (f'<w:outlineLvl w:val="{outline}"/>' if outline is not None else '')
           + '</w:pPr>')
    rpr = ('<w:rPr>' + ('<w:b/>' if bold else '')
           + (f'<w:color w:val="{color}"/>' if color else '')
           + f'<w:sz w:val="{size_half_pts}"/><w:szCs w:val="{size_half_pts}"/></w:rPr>')
    return (f'<w:style w:type="paragraph" w:styleId="{sid}">'
            f'<w:name w:val="{name}"/><w:basedOn w:val="Normal"/>{ppr}{rpr}</w:style>')


# Arial throughout (a professional default); headings carry outline levels so the
# document navigates like a real Word file, not a wall of bolded paragraphs.
_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    f'<w:styles {_W}>'
    '<w:docDefaults><w:rPrDefault><w:rPr>'
    '<w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/>'
    '<w:sz w:val="21"/><w:szCs w:val="21"/>'
    '</w:rPr></w:rPrDefault>'
    '<w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault>'
    '</w:docDefaults>'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
    + _style("Title", "Title", 40, outline=None, space_before=0, space_after=240)
    + _style("Heading1", "heading 1", 30, outline=0)
    + _style("Heading2", "heading 2", 26, outline=1)
    + _style("Heading3", "heading 3", 23, outline=2)
    + '</w:styles>')


# ---- inline runs ----------------------------------------------------------- #
# The letterhead template speaks TWO marker colors, and the marks mirror them:
# ==text== is YELLOW (key clauses the borrower must not miss);
# ::text:: is CYAN (deal-variable figures the analyst must verify — notice days,
# day counts, dates — exactly what the template marks in blue).
_INLINE = re.compile(
    r'(\*\*.+?\*\*|__.+?__|==[^=\n]+?==|::[^:\n]+?::|\*[^*\n]+\*'
    # An underscore inside a word is part of it ("Debt Profile_Format_June 2026").
    r'|(?<!\w)_[^_\n]+_(?!\w)|`[^`\n]+`)')


def _runs(text: str, *, bold: bool = False, color: str | None = None,
          size: int | None = None) -> str:
    """**bold**, *italic*, `code`, ==yellow==, ::cyan:: → <w:r> runs. ``size`` is in
    half-points (table text is set smaller than body text)."""
    out: list[str] = []
    for piece in _INLINE.split(text):
        if not piece:
            continue
        b, i, mono = bold, False, False
        mark: str | None = None
        if piece.startswith(('**', '__')) and piece.endswith(('**', '__')) and len(piece) > 4:
            b, piece = True, piece[2:-2]
        elif piece.startswith('==') and piece.endswith('==') and len(piece) > 4:
            mark, piece = 'yellow', piece[2:-2]
        elif piece.startswith('::') and piece.endswith('::') and len(piece) > 4:
            mark, piece = 'cyan', piece[2:-2]
        elif piece.startswith(('*', '_')) and piece.endswith(('*', '_')) and len(piece) > 2:
            i, piece = True, piece[1:-1]
        elif piece.startswith('`') and piece.endswith('`') and len(piece) > 2:
            mono, piece = True, piece[1:-1]
        rpr = ('<w:rPr>' + ('<w:b/>' if b else '') + ('<w:i/>' if i else '')
               + ('<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/>' if mono else '')
               + (f'<w:color w:val="{color}"/>' if color else '')
               + (f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>' if size else '')
               + (f'<w:highlight w:val="{mark}"/>' if mark else '')
               + '</w:rPr>') if (b or i or mono or mark or color or size) else ''
        out.append(f'<w:r>{rpr}<w:t xml:space="preserve">{escape(piece)}</w:t></w:r>')
    return ''.join(out) or '<w:r><w:t xml:space="preserve"></w:t></w:r>'


def _p(text: str, *, style: str | None = None, indent: int = 0,
       bullet: bool = False, number: str | None = None, bold: bool = False,
       color: str | None = None, fill: str | None = None, size: int | None = None,
       tight: bool = False, align: str | None = None) -> str:
    ppr = ''
    if style or indent or bullet or fill or tight or align:
        ppr = ('<w:pPr>'
               + (f'<w:pStyle w:val="{style}"/>' if style else '')
               + (f'<w:shd w:val="clear" w:fill="{fill}"/>' if fill else '')
               + ('<w:spacing w:before="0" w:after="0" w:line="240" w:lineRule="auto"/>'
                  if tight else '')
               + (f'<w:ind w:left="{indent}" w:hanging="240"/>' if (bullet or number) and indent
                  else f'<w:ind w:left="{indent}"/>' if indent else '')
               + (f'<w:jc w:val="{align}"/>' if align else '')
               + '</w:pPr>')
    lead = ''
    if bullet:
        lead = '<w:r><w:t xml:space="preserve">•  </w:t></w:r>'
    elif number:
        lead = f'<w:r><w:t xml:space="preserve">{escape(number)}  </w:t></w:r>'
    return f'<w:p>{ppr}{lead}{_runs(text, bold=bold, color=color, size=size)}</w:p>'


def _code_p(text: str) -> str:
    return ('<w:p><w:pPr><w:spacing w:after="0"/><w:ind w:left="360"/></w:pPr>'
            '<w:r><w:rPr><w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/>'
            '<w:sz w:val="18"/></w:rPr>'
            f'<w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>')


_TBL_BORDER = ('<w:tblBorders>'
               + ''.join(f'<w:{side} w:val="single" w:sz="4" w:color="BFBFBF"/>'
                         for side in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'))
               + '</w:tblBorders>')


# The letterhead's table language: a dark accent band with white bold text for
# header rows, and the label column in accent bold. The accent is READ FROM THE
# TEMPLATE (its own band fills, else its Heading1 color) so a re-branded template
# restyles the output with no code change; this navy is only the last resort.
_NAVY = '1F4D78'
# The EVAM CAM master prompt's Block C (C4 table design): dark-navy header band with white
# bold text and light-blue zebra rows; C6: every major section starts on a new page.
_CAM_HEAD = '1F3864'
_CAM_ZEBRA = 'D6E4F0'
_PAGE_BREAK = '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'


def _is_dark(hex6: str) -> bool:
    r, g, b = (int(hex6[i:i + 2], 16) for i in (0, 2, 4))
    return (0.299 * r + 0.587 * g + 0.114 * b) < 150


def _template_accent(doc_xml: str, styles_xml: str) -> str:
    """The template's own band color: the most frequent DARK shading fill in its
    body (its banner cells), else its Heading1 color if dark, else navy."""
    fills = [f.upper() for f in re.findall(r'w:fill="([0-9A-Fa-f]{6})"', doc_xml)
             if _is_dark(f)]
    if fills:
        return max(set(fills), key=fills.count)
    m = re.search(r'w:styleId="Heading1".*?<w:color w:val="([0-9A-Fa-f]{6})"',
                  styles_xml, re.S)
    if m and _is_dark(m.group(1)):
        return m.group(1).upper()
    return _NAVY


# A4 with 2 cm margins: the text block a CAM table spans, in twentieths of a point.
_TEXT_WIDTH = 9638
_CAM_CELL = 18                     # 9 pt: dense financial tables fit the page width
_NUMERIC = re.compile(r'^[\s(₹]*(?:rs\.?\s*)?[-–+]?[\d,]+(?:\.\d+)?\s*(?:%|x|lakh|cr|days)?\)?$',
                      re.I)


def _plain(cell: str) -> str:
    return re.sub(r'[*_`=:]{2}|[*_`]', '', cell).strip()


def _col_widths(rows: list[list[str]]) -> list[int]:
    """Column widths in proportion to what each column holds — a label column of long
    phrases gets room, a column of figures stays narrow — across the full text width.
    Word's auto layout instead squeezed long cells into slivers and left the page half
    empty (the credit team's review of the first Pulze CAM)."""
    cols = max(len(r) for r in rows)
    weight = []
    for c in range(cols):
        texts = [_plain(r[c]) for r in rows if c < len(r)]
        longest_word = max((len(w) for t in texts for w in t.split()), default=4)
        avg = sum(len(t) for t in texts) / max(len(texts), 1)
        weight.append(max(min(avg, 60.0), longest_word * 0.9, 4.0))
    total = sum(weight)
    widths = [max(int(_TEXT_WIDTH * w / total), 700) for w in weight]
    scale = _TEXT_WIDTH / sum(widths)
    return [int(w * scale) for w in widths]


# Signal colours (fill, text) — the credit picture read at a glance. A cell that IS a
# signal ("GREEN", "AMBER — to resolve") is shaded; so is a severity ("High") in a
# column headed Severity / Risk / Rating. The credit team asked for the negatives to be
# ANALYSED, not told: colour carries the weight so the prose does not have to shout.
_SIGNAL = {"GREEN": ("C6EFCE", "006100"), "AMBER": ("FFEB9C", "7F5200"),
           "RED": ("FFC7CE", "9C0006")}
_SEVERITY = {"high": "RED", "critical": "RED", "moderate": "AMBER", "medium": "AMBER",
             "low": "GREEN"}
_SIGNAL_CELL = re.compile(r"^\s*(GREEN|AMBER|RED)\b")
_SEVERITY_HEAD = re.compile(r"severity|risk|rating|signal|grade", re.I)


def _signal(cell: str, heading: str) -> tuple[str, str] | None:
    plain = _plain(cell)
    m = _SIGNAL_CELL.match(plain)
    if m:
        return _SIGNAL[m.group(1)]
    word = re.match(r"\s*([A-Za-z]+)", plain)
    if word and _SEVERITY_HEAD.search(heading):
        key = _SEVERITY.get(word.group(1).lower())
        if key and len(plain.split()) <= 4:
            return _SIGNAL[key]
    return None


def _cam_table(rows: list[list[str]], header: bool) -> str:
    """The EVAM CAM table (master prompt C4): full width, sized columns, 9 pt text on
    tight spacing, navy header band repeated on every page, zebra rows that never split
    across a page, figures right-aligned, signals (GREEN / AMBER / RED) shaded."""
    widths = _col_widths(rows)
    heads = [_plain(c) for c in rows[0]] if header and rows else []
    xml = ['<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/><w:tblLayout w:type="fixed"/>'
           + _TBL_BORDER
           + '<w:tblCellMar><w:top w:w="30" w:type="dxa"/><w:left w:w="70" w:type="dxa"/>'
             '<w:bottom w:w="30" w:type="dxa"/><w:right w:w="70" w:type="dxa"/>'
             '</w:tblCellMar></w:tblPr><w:tblGrid>'
           + ''.join(f'<w:gridCol w:w="{w}"/>' for w in widths) + '</w:tblGrid>']
    for r, cells in enumerate(rows):
        is_head = header and r == 0
        xml.append('<w:tr><w:trPr><w:cantSplit/>' + ('<w:tblHeader/>' if is_head else '')
                   + '</w:trPr>')
        body_row = r - (1 if header else 0)
        for c, cell in enumerate(cells):
            numeric = c > 0 and bool(_NUMERIC.match(_plain(cell)))
            if is_head:
                shade = f'<w:shd w:val="clear" w:fill="{_CAM_HEAD}"/>'
                para = _p(cell, bold=True, color='FFFFFF', size=_CAM_CELL, tight=True,
                          align='right' if numeric else None)
            elif (sig := _signal(cell, heads[c] if c < len(heads) else "")) is not None:
                shade = f'<w:shd w:val="clear" w:fill="{sig[0]}"/>'
                para = _p(cell, size=_CAM_CELL, tight=True, bold=True, color=sig[1])
            else:
                shade = (f'<w:shd w:val="clear" w:fill="{_CAM_ZEBRA}"/>'
                         if body_row % 2 == 1 else '')
                para = _p(cell, size=_CAM_CELL, tight=True, align='right' if numeric else None)
            xml.append(f'<w:tc><w:tcPr><w:tcW w:w="{widths[c]}" w:type="dxa"/>{shade}'
                       f'<w:vAlign w:val="center"/></w:tcPr>{para}</w:tc>')
        xml.append('</w:tr>')
    xml.append('</w:tbl>')
    xml.append('<w:p><w:pPr><w:spacing w:before="0" w:after="60"/></w:pPr></w:p>')
    return ''.join(xml)


def _table(rows: list[list[str]], header: bool, *, letterhead: bool = False,
           accent: str = _NAVY, cam: bool = False) -> str:
    if cam:
        return _cam_table(rows, header)
    xml = ['<w:tbl><w:tblPr>'
           '<w:tblW w:w="0" w:type="auto"/>' + _TBL_BORDER
           + '<w:tblCellMar><w:left w:w="80" w:type="dxa"/><w:right w:w="80" w:type="dxa"/></w:tblCellMar>'
           '</w:tblPr>']
    heads = [_plain(c) for c in rows[0]] if header and rows else []
    for r, cells in enumerate(rows):
        is_head = header and r == 0
        xml.append('<w:tr>')
        for c, cell in enumerate(cells):
            sig = None if is_head else _signal(cell, heads[c] if c < len(heads) else "")
            if sig is not None:
                shade = f'<w:shd w:val="clear" w:fill="{sig[0]}"/>'
                para = _p(cell, bold=True, color=sig[1])
            elif is_head and letterhead:
                shade = f'<w:shd w:val="clear" w:fill="{accent}"/>'
                para = _p(cell, bold=True, color='FFFFFF')
            elif is_head:
                shade = '<w:shd w:val="clear" w:fill="F2F2F2"/>'
                para = _p(cell, bold=True)
            elif letterhead and c == 0:
                shade = ''
                para = _p(cell, bold=True, color=accent)
            else:
                shade = ''
                para = _p(cell)
            xml.append(f'<w:tc><w:tcPr>{shade}</w:tcPr>{para}</w:tc>')
        xml.append('</w:tr>')
    xml.append('</w:tbl>')
    # Word requires a paragraph after a table (a table may not end the body directly,
    # and back-to-back tables merge without one).
    xml.append('<w:p/>')
    return ''.join(xml)


_HR = re.compile(r'^\s{0,3}(-{3,}|\*{3,}|_{3,})\s*$')
_HEADING = re.compile(r'^(#{1,6})\s+(.*)$')
_BULLET = re.compile(r'^(\s*)[-*+]\s+(.*)$')
_NUMBERED = re.compile(r'^(\s*)(\d+)[.)]\s+(.*)$')


def _split_row(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip('|').split('|')]


def _is_separator(line: str) -> bool:
    body = line.strip().strip('|')
    return bool(body) and all(re.fullmatch(r'\s*:?-{3,}:?\s*', c) for c in body.split('|'))


# ---- the CAM cover page ---------------------------------------------------- #
# The drafter writes the title block as plain lines under "# Credit Appraisal
# Memorandum" (lender, borrower, constitution, facility, terms, dates, preparer).
# Rendered as body text the borrower's name was a 10.5pt line under the lender's —
# the committee reads the cover for WHO, so the borrower leads and the lender signs.
# The IRG report opens the same way (its own title), and gets the same cover.
_COVER_H1 = re.compile(r'^#\s+(credit appraisal memorandum|internal risk grade report)\s*$', re.I)
_COVER_FACTS = ('document date', 'financial data', 'banking data', 'debtor data',
                'debt data', 'prepared by', 'risk grade', 'graded by')


def _cover_run(text: str, *, size: int, bold: bool = False, color: str | None = None,
               caps: bool = False, spacing: int = 0) -> str:
    rpr = ('<w:rPr>' + ('<w:b/>' if bold else '') + ('<w:caps/>' if caps else '')
           + (f'<w:spacing w:val="{spacing}"/>' if spacing else '')
           + (f'<w:color w:val="{color}"/>' if color else '')
           + f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/></w:rPr>')
    return f'<w:r>{rpr}<w:t xml:space="preserve">{escape(text)}</w:t></w:r>'


def _cover_p(runs: str, *, before: int = 0, after: int = 120, border: str | None = None,
             fill: str | None = None, indent: int = 0) -> str:
    return ('<w:p><w:pPr>'
            + (f'<w:pBdr><w:bottom w:val="single" w:sz="12" w:space="8" w:color="{border}"/>'
               '</w:pBdr>' if border else '')
            + (f'<w:shd w:val="clear" w:fill="{fill}"/>' if fill else '')
            + f'<w:spacing w:before="{before}" w:after="{after}"/>'
            + (f'<w:ind w:left="{indent}" w:right="{indent}"/>' if indent else '')
            + f'</w:pPr>{runs}</w:p>')


def _cover_fact(piece: str) -> tuple[str, str]:
    """'Prepared by: X' and 'Banking data as of Jul-2026' alike → (label, value)."""
    piece = piece.strip()
    if ':' in piece:
        label, _, value = piece.partition(':')
        return label.strip(), value.strip()
    m = re.match(r'(?i)(.*?\b(?:as of|runs? to|up to))\s+(.+)$', piece)
    return (m.group(1).strip(), m.group(2).strip()) if m else (piece, '')


def _cover_pieces(line: str) -> list[str]:
    """One line of dates as its facts: split at a semicolon outside brackets, and only where
    a new label follows — "FY26 (provisional; audited through FY25)" is one value, and cut at
    every semicolon its tail became a label of its own."""
    out: list[str] = []
    for piece in re.split(r';(?![^()]*\))', line):
        if out and not (piece.strip().lower().startswith(_COVER_FACTS)
                        or re.search(r'\bas of\b', piece, re.I)
                        or re.match(r'\s*[A-Z][\w ]{2,30}:', piece)):
            out[-1] += f';{piece}'
        elif piece.strip():
            out.append(piece)
    return out


def _cam_cover(lines: list[str], accent: str) -> str:
    """The title block as a cover page: eyebrow, the BORROWER large, its constitution,
    the facility band, a facts grid (dates, preparer), the lender small at the foot."""
    lines = [ln.strip() for ln in lines if ln.strip()]
    eyebrow = next((ln.split(':', 1)[1] for ln in lines if ln.startswith('__eyebrow__:')),
                   'Credit Appraisal Memorandum')
    lines = [ln for ln in lines if not ln.startswith('__eyebrow__:')]
    lender = next((ln for ln in lines if ln.lower().startswith('evam finance')), '')
    rest = [ln for ln in lines if ln != lender]
    facts = [ln for ln in rest if ln.lower().startswith(_COVER_FACTS)]
    facility = [ln for ln in rest if ln.lower().startswith('proposed facility')]
    plain = [ln for ln in rest if ln not in facts and ln not in facility]
    name = plain.pop(0) if plain else ''
    profile = plain.pop(0) if plain else ''
    terms = [ln for ln in plain if '|' in ln]
    other = [ln for ln in plain if ln not in terms]
    grey, ink = '595959', '262626'

    out = [_cover_p(_cover_run(eyebrow, size=22, bold=True,
                               color=accent, caps=True, spacing=40), before=1800, after=240)]
    if name:
        out.append(_cover_p(_cover_run(name, size=60, bold=True, color=accent, caps=True),
                            after=120))
    if profile:
        out.append(_cover_p(_cover_run(profile, size=26, color=grey), after=360,
                            border=accent))
    for ln in facility:
        label, _, value = ln.partition(':')
        out.append(_cover_p(_cover_run(label.strip(), size=18, bold=True, color=grey,
                                       caps=True, spacing=20), before=240, after=40))
        out.append(_cover_p(_cover_run(value.strip() or ln, size=30, bold=True, color=ink),
                            after=80))
    for ln in terms:
        out.append(_cover_p(_cover_run('   ·   '.join(p.strip() for p in ln.split('|')),
                                       size=20, color=ink), after=80))
    for ln in other:
        out.append(_cover_p(_runs(ln), after=80))
    if facts:
        cell = ('<w:tc><w:tcPr><w:tcW w:w="{w}" w:type="dxa"/>'
                '<w:tcBorders><w:bottom w:val="single" w:sz="4" w:color="D9D9D9"/></w:tcBorders>'
                '<w:tcMar><w:top w:w="80" w:type="dxa"/><w:bottom w:w="80" w:type="dxa"/>'
                '</w:tcMar></w:tcPr>{p}</w:tc>')
        rows = []
        for label, value in (_cover_fact(piece) for ln in facts
                             for piece in _cover_pieces(ln)):
            rows.append('<w:tr>'
                        + cell.format(w=2800, p=_cover_p(_cover_run(
                            label, size=17, bold=True, color=grey, caps=True,
                            spacing=10), after=0))
                        + cell.format(w=6800, p=_cover_p(_runs(value), after=0))
                        + '</w:tr>')
        out.append('<w:p><w:pPr><w:spacing w:before="480" w:after="0"/></w:pPr></w:p>')
        out.append('<w:tbl><w:tblPr><w:tblW w:w="9600" w:type="dxa"/>'
                   '<w:tblLayout w:type="fixed"/></w:tblPr>'
                   '<w:tblGrid><w:gridCol w:w="2800"/><w:gridCol w:w="6800"/></w:tblGrid>'
                   + ''.join(rows) + '</w:tbl>')
    if lender:
        out.append(_cover_p(_cover_run(lender, size=20, bold=True, color=accent),
                            before=1200, after=0))
        out.append(_cover_p(_cover_run('Credit Risk Group  ·  Strictly confidential',
                                       size=17, color=grey), after=0))
    out.append(_PAGE_BREAK)
    return ''.join(out)


def _split_cover(md: str) -> tuple[list[str] | None, str]:
    """(title-block lines, the rest) when the draft opens with the CAM's title block;
    (None, md) otherwise — any other document renders exactly as before."""
    lines = md.replace('\r\n', '\n').split('\n')
    start = next((n for n, ln in enumerate(lines) if ln.strip()), None)
    if start is None or not _COVER_H1.match(lines[start].strip()):
        return None, md
    end = start + 1
    while end < len(lines) and not lines[end].lstrip().startswith('#'):
        end += 1
    block = [ln for ln in lines[start + 1:end] if ln.strip()]
    if not block:
        return None, md
    # The cover's eyebrow is the document's own title (a CAM, an IRG report).
    title = lines[start].strip().lstrip('#').strip()
    return [f"__eyebrow__:{title}", *block], '\n'.join(lines[end:])


def _render_body(md: str, title: str | None = None, *,
                 letterhead: bool = False, accent: str = _NAVY, cam: bool = False) -> str:
    """Markdown → the <w:body> INNER XML (no sectPr) — shared by the standalone
    package and the render-into-template path. ``letterhead`` switches on the
    sanction-letter visual language: ## headings become full-width navy banner
    bars and tables get the navy header band + navy bold label column. ``cam``
    applies the EVAM CAM spec: navy header rows, zebra body rows, and a page break
    before every major (##) section after the first."""
    body: list[str] = []
    # A blank Markdown line is a BLOCK BREAK. Letter templates set Normal spacing
    # to zero (address blocks must stack tight), so in letterhead mode the break
    # must become a real empty paragraph — otherwise every block butts together.
    gap = False
    sections_seen = 0

    def emit(x: str) -> None:
        nonlocal gap
        if letterhead and gap and body and body[-1] != '<w:p/>':
            body.append('<w:p/>')
        gap = False
        body.append(x)

    cover, md = _split_cover(md) if cam else (None, md)
    if cover is not None:
        # The cover carries the borrower; the export's file title would only repeat it.
        body.append(_cam_cover(cover, _CAM_HEAD))
    elif title:
        emit(_p(title, style="Title"))

    lines = md.replace('\r\n', '\n').split('\n')
    i = 0
    while i < len(lines):
        line = lines[i]

        if line.strip().startswith('```'):                       # fenced code
            i += 1
            while i < len(lines) and not lines[i].strip().startswith('```'):
                emit(_code_p(lines[i]))
                i += 1
            i += 1
            body.append('<w:p/>')
            continue

        if '|' in line and line.strip().startswith('|'):          # table block
            rows: list[list[str]] = []
            header = False
            while i < len(lines) and lines[i].strip().startswith('|'):
                if _is_separator(lines[i]):
                    header = len(rows) == 1
                else:
                    rows.append(_split_row(lines[i]))
                i += 1
            if rows:
                width = max(len(r) for r in rows)
                emit(_table([r + [''] * (width - len(r)) for r in rows], header,
                            letterhead=letterhead, accent=accent, cam=cam))
            continue

        if not line.strip():
            gap = True
            i += 1
            continue
        if _HR.match(line):
            emit('<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" '
                 'w:color="BFBFBF"/></w:pBdr></w:pPr></w:p>')
            i += 1
            continue
        if (m := _HEADING.match(line)):
            level = min(len(m.group(1)), 3)
            text = m.group(2).strip().strip('#').strip()
            if cam and level == 2:
                sections_seen += 1
                if sections_seen > 1:
                    body.append(_PAGE_BREAK)
            if letterhead and level == 2:
                # The letterhead's section bars: full-width accent band, white bold.
                emit(_p(text, bold=True, color='FFFFFF', fill=accent))
            else:
                emit(_p(text, style=f"Heading{level}"))
            i += 1
            continue
        if (m := _BULLET.match(line)):
            depth = len(m.group(1)) // 2
            emit(_p(m.group(2), indent=360 + depth * 360, bullet=True))
            i += 1
            continue
        if (m := _NUMBERED.match(line)):
            depth = len(m.group(1)) // 2
            emit(_p(m.group(3), indent=360 + depth * 360,
                    number=f"{m.group(2)}."))
            i += 1
            continue
        if line.lstrip().startswith('>'):
            emit(_p(line.lstrip()[1:].strip(), indent=360))
            i += 1
            continue
        if cam and line.strip().startswith('*Source:'):
            # The one source line under a table: small and grey, tight to the table.
            emit(_p(line.strip(), size=16, color='595959', tight=True))
            i += 1
            continue

        emit(_p(line.strip()))
        i += 1

    return ''.join(body)


def _notice_p(text: str) -> str:
    """A DRAFT notice the reader cannot miss and the analyst deletes at the end:
    amber box, bordered, italic — visibly not part of the letter itself."""
    border = ''.join(f'<w:{side} w:val="single" w:sz="6" w:color="B8860B"/>'
                     for side in ('top', 'left', 'bottom', 'right'))
    return ('<w:p><w:pPr>'
            f'<w:pBdr>{border}</w:pBdr>'
            '<w:shd w:val="clear" w:fill="FFF3CD"/>'
            '<w:spacing w:before="120" w:after="240"/>'
            '</w:pPr><w:r><w:rPr><w:i/><w:color w:val="7A5C00"/></w:rPr>'
            f'<w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>')


def markdown_to_docx(md: str, title: str | None = None, *,
                     letterhead: bool = False, cam: bool = False) -> bytes:
    """Render workbench Markdown into a complete standalone .docx."""
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document {_W}><w:body>' + _render_body(md, title, letterhead=letterhead, cam=cam)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
          '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134"/>'
          '</w:sectPr></w:body></w:document>')

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', _CONTENT_TYPES)
        z.writestr('_rels/.rels', _ROOT_RELS)
        z.writestr('word/_rels/document.xml.rels', _DOC_RELS)
        z.writestr('word/styles.xml', _STYLES)
        z.writestr('word/document.xml', document)
    return buf.getvalue()


# ---- render INTO an existing template ------------------------------------- #
_PARA = re.compile(r'<w:p(?: [^>]*)?/>|<w:p(?: [^>]*)?>.*?</w:p>', re.S)
_TAGS = re.compile(r'<[^>]+>')


_RUN = re.compile(r'<w:r(?: [^>]*)?>.*?</w:r>', re.S)


def _art_only(para: str) -> str:
    """Strip the TEXT runs out of a letterhead paragraph, keeping the artwork.
    A template's top paragraph often holds the logo AND the company name in one
    line — the letter body reproduces the name (in the template's own style), so
    keeping the text here would print it twice."""
    return _RUN.sub(
        lambda m: '' if ('<w:t' in m.group(0)
                         and '<w:drawing' not in m.group(0)
                         and '<w:pict' not in m.group(0)) else m.group(0),
        para)


def _letterhead_prefix(body_xml: str, cap: int = 10) -> str:
    """The template's LEADING paragraphs that are letterhead, not letter: logos
    (drawings/pictures) and blank spacers, up to the first paragraph with real
    text. Art paragraphs keep only their art — any caption text beside the logo
    is the letter's to re-state, once. Word cannot nest w:p in w:p, so the
    non-greedy paragraph match is exact for this leading scan (a leading table
    ends the scan anyway)."""
    kept: list[str] = []
    pos = 0
    for _ in range(cap):
        m = _PARA.match(body_xml, pos)
        if m is None:
            break
        para = m.group(0)
        has_art = '<w:drawing' in para or '<w:pict' in para
        has_text = bool(_TAGS.sub('', para).strip())
        if has_text and not has_art:
            break
        kept.append(_art_only(para) if has_art and has_text else para)
        pos = m.end()
    return ''.join(kept)


def markdown_into_template(md: str, template_blob: bytes,
                           title: str | None = None, *,
                           letterhead: bool = False,
                           notice: str | None = None, cam: bool = False) -> bytes:
    """Render Markdown INSIDE the template's own package: its styles, theme,
    fonts, numbering, images and section setup all survive, so the output looks
    like the credit team's letterhead — only the letter text is replaced. Heading
    styles resolve against the TEMPLATE's Heading1/2/3 (colors included). Falls
    back to the standalone package when the template is not a readable .docx."""
    try:
        with zipfile.ZipFile(io.BytesIO(template_blob)) as z:
            parts = {n: z.read(n) for n in z.namelist()}
        doc = parts['word/document.xml'].decode('utf-8', 'ignore')
        m = re.search(r'(<w:body(?: [^>]*)?>)(.*)(</w:body>)', doc, re.S)
        if m is None:
            return markdown_to_docx(md, title, letterhead=letterhead, cam=cam)
    except (zipfile.BadZipFile, KeyError, OSError):
        return markdown_to_docx(md, title, letterhead=letterhead, cam=cam)
    inner = m.group(2)
    sect = re.search(r'<w:sectPr(?: [^>]*)?>[\s\S]*?</w:sectPr>|<w:sectPr(?: [^>]*)?/>',
                     inner)
    sect_xml = sect.group(0) if sect else \
        ('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
         '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134"/></w:sectPr>')
    accent = _template_accent(
        doc, parts.get('word/styles.xml', b'').decode('utf-8', 'ignore')) \
        if letterhead else _NAVY
    new_inner = (_letterhead_prefix(inner)
                 + (_notice_p(notice) if notice else '')
                 + _render_body(md, title, letterhead=letterhead, accent=accent, cam=cam)
                 + sect_xml)
    parts['word/document.xml'] = (
        doc[:m.start(2)] + new_inner + doc[m.end(2):]).encode('utf-8')

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, blob in parts.items():
            z.writestr(name, blob)
    return buf.getvalue()
