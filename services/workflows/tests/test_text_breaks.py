"""A break in the paper is not a break in the meaning: lines, pages, columns and cells, as PDF
readers, OCR and spreadsheets leave them. Every firm and figure is made up."""

from __future__ import annotations

import json

import pytest

from app import cam_evidence as ce
from app import text_breaks as tb
from app.cam_pipeline import split_pages

LINES = ["\n", "\r\n", "\r", "\f", "\v", "\x85", "\u2028", "\u2029", "<br>", "<br/>", " \n  ", "_x000D_"]


@pytest.mark.parametrize("br", LINES)
def test_a_figure_or_a_word_cut_by_any_break_is_whole_again(br):
    assert "2,73,60,000" in tb.mend(f"closing 2,73,{br}60,000 Dr")
    assert "2,73,60,000" in tb.mend(f"closing 2,73{br},60,000 Dr")
    assert "1,45,00,000.50" in tb.mend(f"1,45,00,000.{br}50")
    assert "hypothecation" in tb.mend(f"hypothe-{br}cation of stock")
    assert tb.flat("pari passu charge over stock") in tb.flat(f"a pari{br}passu charge{br}over stock")


@pytest.mark.parametrize("text", ["in FY2025,\n100 units", "items 1, 2,\n30 and 4", "in 2025.\n12 items",
                                  "12\n50", "1,050\n2,060", "| 12 | 50 |",
                                  # a numbered list, one item a line (DocRAG, a .docx's paragraphs)
                                  "Processing fee of Rs. 1,25,000.\n3. Security",
                                  "Loan of Rs. 2,50,00,000.\n12 monthly instalments",
                                  "Sales 3,080.\n7 customers", "in FY25,\n100 units",
                                  "readings 120, 135,\n150 and 180"])
def test_two_figures_are_never_made_into_one(text):
    assert tb.mend(text) == text
    assert tb.rejoined(text) == (text, 0)
    assert "1250" not in tb.flat("12 50") and "12 50" in tb.flat("12\n50")


def test_a_figure_made_whole_is_counted():
    assert tb.rejoined("Limit Rs 2,50,\n00,000 and Rs2,73,\n60,000\n| 1,45,00,000.<br>50 Dr |") == (
        "Limit Rs 2,50,00,000 and Rs2,73,60,000\n| 1,45,00,000.50 Dr |", 3)


def test_a_document_enters_whole_and_its_table_rows_stay_rows():
    raw = ("Limit 2,50,\r\n00,000\n| A | 2,73,<br>60,000 | note\u2028two |\n| B | x<br>y | z |")
    out = tb.rejoin(raw)
    assert "Limit 2,50,00,000" in out and "| A | 2,73,60,000 | note two |" in out
    assert "| B | x<br>y | z |" in out and len(out.splitlines()) == 3
    same = "[page 1]\nPari-\npassu charge\u2013first\n| 1 | 2,50,00,000 |"
    assert tb.rejoin(same) == same                       # nothing broken, nothing touched


def test_the_term_sheet_s_cover_is_read_across_its_lines():
    from app.cam_facts import security_cover
    assert security_cover("Security Cover | Minimum\n1.25x security\ncover") == 1.25


def test_unseen_characters_and_ligatures_do_not_hide_a_word():
    assert tb.flat("con\u00adfirmed\u200b \ufb01nancial\u00a0state\u00adments") == "confirmed financial statements"


def test_a_long_page_is_never_cut_inside_a_figure():
    page = "\n".join(f"| 01-04-2025 | row {i} | 2,73,60,{i:03d} |" for i in range(900))
    for size in (1000, 1001, 1013, 4999):
        parts = split_pages(page, size)
        assert "".join(parts) == page and all(len(p) <= size for p in parts)
        assert all(ln.count("|") == 4 for p in parts for ln in p.splitlines())
    assert tb.cut("word " * 100, 52) == 50                 # no line to cut at: between words


HEAD = "North Bank Ltd - Statement of account"
BOOK = [("Statement.pdf", "\n".join(
    f"[page {n}]\n{HEAD}\n{body}\nPage {n} of 4" for n, body in enumerate(
        ["The borrower shall maintain a security cover of not less than",
         "1.25 times throughout the tenor.\n\n| Date | Narration | Balance |\n| --- | --- | --- |\n"
         "| 30-04-2025 | Closing | 1,95,00,000 |",
         "| 31-05-2025 | Closing | 2,41,00,000 |\nThe sanctioned limit is Rs 2,50,",
         "00,000 only."], 1)))]


def _found(words: str) -> list[str]:
    return [p.where for p in ce.passages(BOOK) if tb.flat(words) in tb.flat(p.text)]


def test_what_runs_over_a_page_is_whole_without_the_header_between():
    assert _found("security cover of not less than 1.25 times throughout") == ["Statement.pdf, pp. 1-2"]
    assert _found("The sanctioned limit is Rs 2,50,00,000 only") == ["Statement.pdf, pp. 3-4"]


def test_a_table_overleaf_keeps_its_column_names():
    page3 = next(p for p in ce.passages(BOOK) if p.where == "Statement.pdf, p. 3")
    assert page3.text.startswith("| Date | Narration | Balance |")
    rows = "\n".join(f"| {i} | Closing | {i}.50 |" for i in range(1, 600))
    cut = ce.passages([("Sheet.xlsx", f"| Day | Narration | Balance |\n| --- | --- | --- |\n{rows}")])
    assert len(cut) > 3 and all("| Day | Narration | Balance |" in p.text for p in cut)
    assert all(any(f"| {i} | Closing | {i}.50 |" in p.text for p in cut) for i in range(1, 600))


def test_a_proof_across_a_page_break_counts_and_names_both_pages():
    shown = ce.Index(BOOK).search("sanctioned limit of 250.0 lakh")
    n = next(i for i, p in enumerate(shown, 1) if p.to == 4)
    raw = json.dumps({"verdict": "settled", "answer": "The sanctioned limit is Rs. 250.0 lakh.",
                      "evidence": [{"page": n, "words": "The sanctioned limit is Rs 2,50,00,000 only."}]})
    got = ce.verify(raw, shown)
    assert got.settled and "pp. 3-4" in got.shown[0]


def test_a_new_table_overleaf_is_not_given_the_old_one_s_names():
    new = "| Lender | Facility | Amount |\n| --- | --- | --- |\n| A | CC | 10 |"
    assert not tb.carries_on(new, "| Date | Narration | Balance |")
    assert not tb.carries_on("| a | b |", "| Date | Narration | Balance |")
