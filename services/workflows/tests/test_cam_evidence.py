"""Open points settled from the documents: an answer counts only with words found on the
page it names. Every firm and figure is made up."""

from __future__ import annotations

import json

import pytest

from app import cam_evidence as ce
from app import cam_whole as cw

DOCS = [("North Bank statement.pdf",
         "[page 1]\nAccount 12 cash credit limit 2,50,00,000\n[page 2]\n| Date | Balance |\n"
         "| 01-04-2025 | Opening balance 1,80,30,000 Dr |\n| 30-06-2025 | 2,41,00,000 Dr |"),
        ("Debtors ageing.xlsx", "[page 1]\nSundry debtors list: 98 parties, total 105.0 lakh"),
        ("Canteen menu.pdf", "[page 1]\nLunch is served at noon.")]
POINT = "The row gives 180.3 drawn at opening and also says over the limit throughout."


def _say(verdict: str, answer: str, *evidence: tuple[int, str]) -> str:
    return json.dumps({"verdict": verdict, "answer": answer,
                       "evidence": [{"page": p, "words": w} for p, w in evidence]})


def test_the_page_that_prints_the_figure_in_rupees_is_found_first():
    got = ce.Index(DOCS).search(POINT)
    assert got[0].document == "North Bank statement.pdf" and "1,80,30,000" in got[0].text
    assert not any("Canteen" in p.document for p in got)


def test_an_answer_needs_its_words_on_the_page_and_its_figures_in_them():
    shown = ce.Index(DOCS).search(POINT)
    row = "01-04-2025 | Opening balance 1,80,30,000 Dr"
    ok = ce.verify(_say("settled", "Rs. 180.3 lakh was drawn at opening.", (1, row)), shown)
    assert ok.settled and "p. 2" in ok.shown[0]
    for raw in (_say("settled", "Rs. 180.3 lakh was drawn.", (1, "Opening balance 1,90,00,000 Dr")),
                _say("settled", "Rs. 250.0 lakh was drawn.", (1, row)),       # not in its proof
                _say("settled", "It was drawn.", (99, row)), _say("settled", "It was drawn."),
                _say("conflict", "Two figures.", (1, row)), "no json", ""):
        assert not ce.verify(raw, shown).settled, raw


def test_an_answer_wider_than_its_proof_is_not_taken():
    shown = ce.Index(DOCS).search(POINT)
    row = "01-04-2025 | Opening balance 1,80,30,000 Dr"
    assert not ce.verify(_say("settled", "Rs. 180.3 lakh at opening, overdrawn throughout.",
                              (1, row)), shown).settled


def test_a_figure_cut_by_a_page_is_proved_by_its_two_pieces():
    docs = [("Sanction letter.pdf", "[page 1]\nThe sanctioned limit is Rs 2,73,\n[page 2]\n"
             "60,000 only, renewed yearly.\nThe margin is 25 per cent.")]
    shown = ce.Index(docs).search("What is the sanctioned limit, renewed yearly?")
    first, second = "The sanctioned limit is Rs 2,73,", "60,000 only, renewed yearly."

    def settled(*words: str) -> bool:
        at = [(next(n for n, p in enumerate(shown, 1) if ce.flat(w) in ce.flat(p.text)), w)
              for w in words]
        return ce.verify(_say("settled", "The limit is Rs 2,73,60,000.", *at), shown).settled

    assert settled(first, second)
    assert not settled(first, "The margin is 25 per cent.")      # does not follow it on the page
    assert not settled(second)


def test_a_long_page_is_cut_so_that_no_row_is_lost():
    rows = "\n".join(f"| row {i} | value {i} |" for i in range(2000))
    cut = ce.passages([("Ledger.xlsx", rows)])
    assert len(cut) > 5 and all(any(f"| row {i} | value {i} |" in p.text for p in cut)
                                for i in (0, 137, 999, 1999))


PART = ["## SECTION 7\n\n### Utilisation\n\nThe account was over its limit throughout the quarter. "
        "Orders 20.4."]


async def _review(answer: ce.Answer, text: str):  # noqa: ANN202
    async def reviewer(prompt: str) -> str:
        first = "over its limit throughout" in prompt and "WRONG AGAINST ITSELF" in prompt
        return json.dumps({"issues": [{"quote": "The account was over its limit throughout",
                                       "problem": POINT, "fix": "decide", "settled_by": "nothing"}]
                           if first else []})

    async def rewrite(_p, _old, task):  # noqa: ANN001, ANN202
        assert answer.answer in task
        return text

    async def look_up(_point: str, _words: str) -> ce.Answer:
        return answer
    return await cw.review(PART, figures="", reviewer=reviewer, rewrite=rewrite,
                           faults=lambda t: [], tables={}, look_up=look_up)


async def test_a_point_the_documents_prove_is_corrected_and_its_proof_kept():
    proof = ce.Answer(True, "Rs. 180.3 lakh was drawn at opening.", ["'row' (Bank, p. 2)"])
    out, rep = await _review(proof, "The account opened with 180.3 drawn. Orders 20.4 and the rest.")
    assert "opened with 180.3" in out[0] and not rep.ask
    assert len(rep.proved) == 1 and "Bank, p. 2" in rep.proved[0]


@pytest.mark.parametrize(("shown", "said"), [(["'98 parties' (Ageing, p. 1)"], "Ageing, p. 1"),
                                             ([], "no page of the documents speaks of it")])
async def test_a_point_they_do_not_prove_stays_the_analyst_s(shown, said):
    out, rep = await _review(ce.Answer(False, "", shown), "never used")
    assert out == PART and len(rep.ask) == 1 and said in rep.ask[0]


QUOTE = ("Sanction terms: limit 250 lakh for 12 months at 11 per cent; DSCR not below 1. "
         "Registered office, Pin 560001.")


@pytest.mark.parametrize("answer", ["The limit is 250.4 lakh.", "The limit is 249.6 lakh.",
                                    "Interest is 11.4 per cent.", "Interest is 12.5 per cent.",
                                    "DSCR is 1.4.", "The limit is 5.6 lakh.",
                                    "The limit is Rs.250.4 lakh."])
def test_a_figure_is_proved_only_at_its_own_precision_and_unit(answer):
    shown = ce.Index([("Term sheet.pdf", f"[page 1]\n{QUOTE}")]).search("limit interest DSCR")
    assert not ce.verify(_say("settled", answer, (1, QUOTE)), shown).settled


@pytest.mark.parametrize("answer", ["The limit is 250 lakh for 12 months at 11 per cent.",
                                    "The limit is 250.0 lakh.", "DSCR not below 1.00."])
def test_a_figure_the_page_prints_is_still_proved(answer):
    shown = ce.Index([("Term sheet.pdf", f"[page 1]\n{QUOTE}")]).search("limit interest DSCR")
    assert ce.verify(_say("settled", answer, (1, QUOTE)), shown).settled


def test_rupees_in_lakh_and_rounding_of_the_page_figure():
    row = "Opening balance Rs.1,80,34,000 Dr; margin 12.46 per cent"
    shown = ce.Index([("Bank.pdf", f"[page 1]\n{row}")]).search("opening balance margin")
    assert ce.verify(_say("settled", "Rs. 180.3 lakh at 12.5 per cent.", (1, row)), shown).settled
    assert not ce.verify(_say("settled", "Rs. 180.4 lakh.", (1, row)), shown).settled


async def test_a_look_up_that_was_not_heard_is_a_failure_not_nothing_found():
    index = ce.Index(DOCS)

    async def down(_q: str) -> str:
        raise RuntimeError("Sarvam returned 503")

    async def garbled(_q: str) -> str:
        return "Sure! The answer is {verdict: settled"

    for ask, why in ((down, "the look-up failed (Sarvam returned 503)"),
                     (garbled, "its answer was not readable")):
        got = await ce.settle(index, POINT, "drawn at opening", ask)
        assert not got.settled and got.why == why and got.searched >= 1


@pytest.mark.parametrize(("answer", "said"), [
    (ce.Answer(False, "", [], why="the look-up failed (503)", searched=4),
     "could not be looked up: the look-up failed (503)"),
    (ce.Answer(False, "", [], searched=4), "not found on the 4 passages searched")])
async def test_a_point_not_looked_up_is_named_as_such(answer, said):
    _out, rep = await _review(answer, "never used")
    assert len(rep.ask) == 1 and said in rep.ask[0]
    assert ("look-up failed" in " ".join(rep.failed)) == bool(answer.why)
