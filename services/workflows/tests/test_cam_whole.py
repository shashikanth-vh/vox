"""The CAM read as a whole: the faults the credit team found by reading a finished memo end
to end, each with the check or the step that now catches it. Every firm, person and figure
is made up."""

from __future__ import annotations

import json
import re

import pytest
from test_cam_harness import FIG, _docs, _HarnessFake
from test_cam_staged import MASTER

from app import cam_facts, cam_findings
from app import cam_whole as cw
from app.cam_pipeline import DigestCache, SourceDoc, draft_staged, keep_tokens, parse_master_prompt
from app.docx_out import _cover_fact, _cover_pieces, _runs

SIZED = {"period": "FY26", "wc_margin": 0.25, "ca": 800.0, "other_cl": 350.0, "mpbf": 250.0,
         "gap": 50.0, "limits": {"north bank": 200.0}, "facility": 100.0, "stock": 400.0,
         "debtors": 80.0, "stock_haircut": 0.5, "debtor_haircut": 0.25, "cover_value": 260.0,
         "cover_owed": 300.0, "cover": 260 / 300, "covenant": 1.0, "facility_rate": 15.0,
         "dscr_cash": 100.0, "service_before": 60.0}


# ---------------------------------------------------------------- exact checks
def test_a_loan_taken_inside_the_year_cannot_come_after_its_end():
    bad = "The gap is the February-2026 term loans, taken after year-end."
    assert len(cw.year_end_faults(bad, "FY26")) == 1
    assert cw.year_end_faults("The May 2026 loan was taken after year-end.", "FY26") == []
    assert cw.year_end_faults(bad, "FY25") == []              # after March 2025: true there
    assert cw.year_end_faults("The March 2026 balance excludes loans taken after year-end.",
                              "FY26") == []


def test_a_count_in_words_is_held_to_its_own_list():
    four = "Three concerns carry the weight. First, a. Second, b. Third, c. Fourth, d."
    assert cw.count_faults(four) == ["says 'Three concerns' and then lists 4"]
    assert cw.count_faults(four.replace("Three", "Four")) == []
    assert cw.count_faults("Three concerns carry the weight.\n\nFirst, a. Second, b.") == []


def test_a_pan_of_nine_characters_is_named_with_the_one_on_file():
    said = cw.pan_faults("PAN ABCDE123F (as printed)", "her PAN ABCDE1234F")
    assert len(said) == 1 and "9 characters" in said[0] and "ABCDE1234F" in said[0]
    assert cw.pan_faults("PAN ABCDE1234F", "ABCDE1234F") == []


def test_a_pan_in_one_document_against_its_twin_in_most_is_named():
    # One card scan's text layer reads O for D; the bureau report, the form and the
    # ITRs print the D. The CAM took the O. Made-up numbers.
    sources = ("card text layer: ABOPK1234Q\n" + "bureau: ABDPK1234Q\n" * 3
               + "another person: ZZZPK9999Z")
    said = cw.pan_faults("Promoter PAN ABOPK1234Q.", sources)
    assert len(said) == 1 and "use ABDPK1234Q" in said[0] and "1 time(s)" in said[0]
    # The majority's form is fine, and an unrelated PAN is never a twin.
    assert cw.pan_faults("Promoter PAN ABDPK1234Q.", sources) == []
    assert cw.pan_faults("PAN ZZZPK9999Z", sources) == []


def test_a_certificate_cannot_say_nothing_is_open_while_checks_are():
    text = "I certify that no conclusion above rests on a check still outstanding."
    assert len(cw.open_check_faults(text, True)) == 1
    assert cw.open_check_faults(text, False) == []


def test_the_base_case_is_the_latest_sales_grown_at_the_stated_rate():
    text = "Analyst base case, growth capped at 15%\n| FY27 Analyst Base Case | 1,165.0 | 80.4 |"
    said = cw.base_case_faults(text, 1000.0)
    assert len(said) == 1 and "1,150.0" in said[0]
    assert cw.base_case_faults(text.replace("1,165.0", "1,150.0"), 1000.0) == []
    assert cw.base_case_faults("| Base case | 1,165.0 |", 1000.0) == []     # no rate stated


@pytest.mark.parametrize("text", [
    "Management projects FY27 revenue of 3,635.2 (18% growth); the analyst base case, growth "
    "capped at 15%, gives 3,542.8",
    "The analyst base case, growth capped at 15%, gives 3,542.8. The CMA projects 3,635.2.",
    "Base case growth capped at 15% gives 3,542.8 | Management projection: 3,635.2",
    "| FY27 CMA projection (base case of management) | 3,635.2 |\n| Analyst base case, growth "
    "capped at 15% | 3,542.8 |"])
def test_only_the_base_case_s_own_figure_is_tested(text):
    assert cw.base_case_faults(text, 3080.7) == []
    assert cw.base_case_rates(text) == [15.0]
    stress = "The stress base case, growth capped at 15%, gives 3,635.2"   # not the analyst's
    assert cw.base_case_faults(stress, 3080.7) == [] and cw.base_case_rates(stress) == []


def test_a_wrong_base_case_figure_beside_the_cma_s_is_still_named():
    text = ("Management projects FY27 revenue of 3,635.2 (18% growth); the analyst base case, "
            "growth capped at 15%, gives 3,592.8")
    said = cw.base_case_faults(text, 3080.7)
    assert len(said) == 1 and "3,592.8" in said[0] and "3,542.8" in said[0]
    assert "3,635.2" not in said[0]


def test_markup_and_empty_form_columns_do_not_reach_the_reader():
    md = ("<em>The margin holds.</em>\n\n| Quarter | Balance | Finding set |\n| --- | --- | --- |\n"
          "| Q1 | 10.0 | No finding set |\n| Q2 | 12.0 | No finding set |")
    out = cw.clean(md)
    assert out.startswith("*The margin holds.*") and "inding set" not in out
    assert "| Q1 | 10.0 |" in out
    keep = md.replace("| Q2 | 12.0 | No finding set |", "| Q2 | 12.0 | Over the limit |")
    assert "Finding set" in cw.clean(keep)


# ------------------------------------------------------------- sizing on one amount
def test_the_term_sheet_s_cover_sets_the_most_that_can_be_lent():
    assert cam_facts.security_cover("Security Cover | Minimum 1.25x security cover to be kept") == 1.25
    assert cam_facts.security_cover("a security cover of at least 1.5 times") == 1.5
    assert cam_facts.security_cover("Security: hypothecation of stock") is None
    assert cam_findings.most_covered(SIZED) == 60.0
    assert cam_findings.shortfall(SIZED, 60.0) == ""
    assert "0.95x" in cam_findings.shortfall(SIZED, 75.0)
    block = cam_findings.sizing_block(SIZED, 75.0)
    # Cover, interest and DSCR at the amount recommended, not at the amount asked for.
    assert "| 75.0 | recommended | 275.0 | 0.95x | 11.3 | 1.40x |" in block
    assert "met up to Rs. 60.0 lakh" in block
    table = cam_findings.limit_table(SIZED, 75.0)
    assert "at the amount recommended** | **0.95x**" in table and "| 60.0 |" in table


def test_adjusted_net_worth_shows_what_was_taken_off():
    from app.cam_ratios import Figures, Period, ratios_markdown
    fig = Figures([Period("FY26", "provisional", {"tnw": 181.0, "related_party_advances": 5.6,
                                                  "term_debt": 10.0})])
    assert "FY26: TNW 181.0 less related party advances 5.6 = 175.4" in ratios_markdown(fig)


def test_the_debt_table_reads_clean_and_owns_up_to_an_odd_balance():
    led = cam_facts.Ledger()
    led.debts["Debt Profile_Format_June 2026.xlsx"] = [
        cam_facts.DebtRow("CITY NBFC", "Vehicle Loan", 8.8, 9.6, 0.3, "13%", "Unseured", "dp")]
    t = cam_facts.debt_table(led)
    assert "| Unsecured |" in t and "*As per Debt Profile June 2026.*" in t
    assert "City Nbfc vehicle loan: 9.6 outstanding on 8.8 sanctioned" in t


# ------------------------------------------------------------------- the Word cover
def test_a_cover_date_with_a_semicolon_in_it_stays_one_fact():
    line = "Financial data as of: FY26 (provisional; audited through FY25)"
    assert [_cover_fact(p) for p in _cover_pieces(line)] == [
        ("Financial data as of", "FY26 (provisional; audited through FY25)")]
    two = _cover_pieces("Banking data as of Jul-2026; Debt data as of 16-Jul-2026")
    assert [_cover_fact(p)[0] for p in two] == ["Banking data as of", "Debt data as of"]
    assert len(_cover_pieces("Debtor data run to Jun-2026 (stock); ageing list undated")) == 1


def test_an_underscore_inside_a_name_is_not_italics():
    assert "<w:i/>" not in _runs("the Debt Profile_Format_June 2026 file")
    assert "<w:i/>" in _runs("an _emphasised_ word")


# ------------------------------------------------------------------ the whole read
PARTS = ["## SECTION 1\n\n### Summary\n\nThe plant holds 12.5 tonnes of stock at each count. "
         "Sales were 100.5 and margin 4.2.\n\n### Other\n\nUntouched 55.5.",
         "## SECTION 2\n\n### Anchors\n\nThe plant holds 21.5 tonnes of stock at each count. Orders 20.4.",
         "## APPENDIX\n\nThe terms, word for word as they stand."]


async def _review(issues, rewrite, faults=lambda t: []):  # noqa: ANN001, ANN202
    async def reviewer(prompt: str) -> str:
        return json.dumps({"issues": issues if "WRONG AGAINST ITSELF" in prompt else []})
    return await cw.review(PARTS, figures="", reviewer=reviewer, rewrite=rewrite, faults=faults,
                           tables={}, frozen={2})


ISSUE = {"quote": "The plant holds 21.5 tonnes of stock at each count", "problem": "Section 1 says 12.5",
         "fix": "12.5 tonnes", "settled_by": "figures"}


async def test_only_the_sub_section_that_is_wrong_is_rewritten():
    async def rewrite(_p, _old, task):  # noqa: ANN001, ANN202
        return "### Anchors\n\nThe plant holds 12.5 tonnes of stock at each count. Orders 20.4."
    out, rep = await _review([ISSUE], rewrite)
    assert out[0] == PARTS[0] and out[2] == PARTS[2]
    assert "at each count. Orders 20.4." in out[1] and out[1].count("### Anchors") == 1
    assert len(rep.fixed) == 1 and not rep.left


@pytest.mark.parametrize("bad", ["Short.", "The plant holds 12.5 tonnes, and all is well here "
                                           "and the rest was dropped from it."])
async def test_a_rewrite_that_loses_the_rest_is_refused_and_named(bad):
    parts = list(PARTS)
    async def rewrite(_p, _old, _task):  # noqa: ANN001, ANN202
        return bad
    PARTS[1] = ("## SECTION 2\n\n### Anchors\n\nThe plant holds 21.5 tonnes of stock at each count. "
                "Orders 20.4, 30.5, 41.7.")
    try:
        out, rep = await _review([ISSUE], rewrite)
        assert out[1] == PARTS[1]
        assert len(rep.left) == 1 and not rep.fixed
    finally:
        PARTS[:] = parts


async def test_a_rewrite_that_adds_a_fault_is_refused():
    async def rewrite(_p, _old, _task):  # noqa: ANN001, ANN202
        return "The plant holds 12.5 tonnes of stock at each count. Orders 20.4 under Rule 9."
    out, rep = await _review([ISSUE], rewrite,
                             faults=lambda t: ["rule talk"] if "Rule 9" in t else [])
    assert out[1] == PARTS[1] and len(rep.left) == 1


async def test_words_the_memo_does_not_hold_and_the_terms_are_never_acted_on():
    async def rewrite(*_a):  # noqa: ANN002, ANN202
        raise AssertionError("nothing to rewrite")
    out, rep = await _review([{**ISSUE, "quote": "words nobody wrote in this memo"},
                              {**ISSUE, "quote": "The terms, word for word as they stand"}], rewrite)
    assert out == PARTS and rep.unplaced == 2


async def test_a_review_that_cannot_be_read_is_said_not_passed_over():
    async def reviewer(_p: str) -> str:
        return "I think it is fine."
    async def rewrite(*_a):  # noqa: ANN002, ANN202
        return ""
    out, rep = await cw.review(PARTS, figures="", reviewer=reviewer, rewrite=rewrite,
                               faults=lambda t: [], tables={})
    assert out == PARTS and len(rep.failed) == 2


async def test_what_nothing_settles_goes_to_the_analyst_not_to_a_rewrite():
    async def rewrite(*_a):  # noqa: ANN002, ANN202
        raise AssertionError("never guess which of two passages is right")
    for basis in ("nothing", "", "my judgment"):
        out, rep = await _review([{**ISSUE, "settled_by": basis}], rewrite)
        assert out == PARTS and len(rep.ask) == 1 and not rep.fixed


def test_a_rewrite_never_turns_an_open_check_into_a_done_one():
    open_ = "| Buyer A | Rating check not performed, to be completed by the analyst |"
    assert cw.closes_a_check(open_, "| Buyer A | Search run, no rating found |")
    assert cw.closes_a_check("Buyer A trades.", "Buyer A is verified and trades.")
    assert not cw.closes_a_check(open_, open_.replace("Buyer A", "Buyer A Ltd"))
    assert not cw.closes_a_check("Orders: 20.4", "Confirmed orders: 20.4")


def test_words_quoted_across_the_memo_s_own_line_breaks_are_found():
    issue = cw.Issue("the first-ranking pari passu charge on stock", "p", "f")
    assert cw.locate(issue, [["### S\n\nIt holds the first-ranking pari\npassu charge\u00a0on\nstock."]],
                     set())


async def test_a_closed_check_or_an_editor_s_note_is_refused_in_the_review():
    for text in ("The plant holds 12.5 tonnes of stock at each count, verified. Orders 20.4.",
                 "The plant holds 12.5 tonnes; the two statements disagree here. Orders 20.4."):
        async def rewrite(_p, _old, _task, text=text):  # noqa: ANN001, ANN202
            return text
        out, rep = await _review([ISSUE], rewrite)
        assert out == PARTS and len(rep.left) == 1, text


async def test_the_corrected_memo_is_read_again_and_what_is_still_wrong_is_named():
    seen: list[str] = []

    async def reviewer(prompt: str) -> str:
        if "You are the editor" in prompt:
            return '{"issues": []}'
        seen.append(prompt)
        return json.dumps({"issues": [ISSUE if len(seen) == 1 else
                                      {**ISSUE, "quote": "holds 12.5 tonnes of stock at each count",
                                       "problem": "still off"}]})

    async def rewrite(_p, _old, _t):  # noqa: ANN001, ANN202
        return "The plant holds 12.5 tonnes of stock at each count. Orders 20.4."
    _out, rep = await cw.review(PARTS, figures="", reviewer=reviewer, rewrite=rewrite,
                                faults=lambda t: [], tables={})
    assert len(seen) == 2 and "21.5 tonnes" not in seen[1]
    assert len(rep.fixed) == 1 and len(rep.ask) == 1 and "still off" in rep.ask[0]


def test_one_unreadable_issue_does_not_lose_the_rest():
    good = json.dumps(ISSUE)
    raw = '{"issues": [' + good + ', {"quote": "a "bad" one", "problem": "p", "fix": "f"}]}'
    got = cw.parse_found(raw)
    assert len(got) == 1 and got[0].problem == ISSUE["problem"]
    assert cw.lost_issues(raw, len(got)) == 1 and cw.lost_issues(good, 1) == 0


async def test_an_unreadable_answer_is_asked_for_again():
    asked: list[str] = []

    async def reviewer(prompt: str) -> str:
        if "You are the editor" in prompt:
            return '{"issues": []}'
        asked.append(prompt)
        return "no json" if len(asked) == 1 else json.dumps({"issues": [ISSUE] if len(asked) == 2
                                                             else []})

    async def rewrite(_p, _old, _t):  # noqa: ANN001, ANN202
        return "The plant holds 12.5 tonnes of stock at each count. Orders 20.4."
    _out, rep = await cw.review(PARTS, figures="", reviewer=reviewer, rewrite=rewrite,
                                faults=lambda t: [], tables={})
    assert len(rep.fixed) == 1 and not rep.failed and len(asked) == 3


def test_saying_the_cause_is_not_known_is_no_fault():
    assert cw.year_end_faults("The February 2026 report does not establish how much of it is "
                              "post-year-end drawdown.", "FY26") == []


def test_debt_said_to_come_after_year_end_needs_its_date():
    assert len(cw.year_end_faults("The debt stack was added after year-end.", "FY26")) == 1


# --------------------------------------------------------------------- the pipeline
async def _draft(fake, **kw):  # noqa: ANN001, ANN003, ANN202
    async def critic(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        return '{"issues": []}'
    return await draft_staged(generate=fake, system="S", prompt=parse_master_prompt(MASTER),
                              docs=_docs(), analyst_notes="", cache=DigestCache(), model_id="m",
                              progress=lambda *a: None, harness="v2", critic=critic, **kw)


async def test_the_finished_memo_is_read_whole_and_corrected_when_asked():
    class _Fake(_HarnessFake):
        async def __call__(self, system, turns, **kw):  # noqa: ANN001, ANN003
            user = turns[0]["content"]
            if "WRONG AGAINST ITSELF" in user:
                self.calls.append(user)
                return json.dumps({"issues": [{"quote": "Coverage is comfortable under the revenue",
                                               "problem": "p", "fix": "f",
                                               "settled_by": "wording"}]})
            if "You are the editor" in user:
                return '{"issues": []}'
            if "A reader of the whole memo found" in user:
                self.calls.append(user)
                return "Coverage holds under the revenue stress test."
            return await super().__call__(system, turns, **kw)

    fake = _Fake()
    res = await _draft(fake, whole_review=True)
    assert "Coverage holds under the revenue stress test." in res.draft_md
    assert len(res.whole["fixed"]) >= 1
    row = next(c for c in res.qa["checks"] if c["check"].startswith("The whole memo read"))
    assert "corrected" in row["detail"]
    assert f"corrected: {'; '.join(res.whole['fixed'])}" in row["detail"]   # what changed is named
    memo = next(u for u in fake.calls if "WRONG AGAINST ITSELF" in u)
    assert "## SECTION 1" in memo and "## SECTION 3" in memo and "PRISM FINDINGS" in memo
    off = _Fake()
    assert (await _draft(off)).whole == {}
    assert not any("WRONG AGAINST ITSELF" in u for u in off.calls)


async def test_a_repair_is_checked_and_sent_back_once_with_more():
    """A repair was taken on its length alone. One that still carries the fault goes back
    with the sub-section's full sheets; one that is worse never replaces the draft."""
    class _Fake(_HarnessFake):
        tries = 0

        async def __call__(self, system, turns, **kw):  # noqa: ANN001, ANN003
            user = turns[0]["content"]
            if "Your sub-section below was reviewed" in user and "sub-section '### Leverage'" in user:
                self.calls.append(user)
                self.tries += 1
                return ("### Leverage\n\nUnder the A3.6 stress and Rule 12, leverage holds."
                        if self.tries % 2 else "### Leverage\n\nUnder stress, leverage holds.")
            return await super().__call__(system, turns, **kw)

    note = SourceDoc("cn", "Leverage note.pdf", "Leverage debt. " * 50, "other", 1)
    fake = _Fake()

    async def critic(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        return '{"issues": []}'
    res = await draft_staged(generate=fake, system="S", prompt=parse_master_prompt(MASTER),
                             docs=[*_docs(), note], analyst_notes="", cache=DigestCache(),
                             model_id="m", progress=lambda *a: None, harness="v2", critic=critic)
    assert "Under stress, leverage holds." in res.draft_md and "Rule 12" not in res.draft_md
    asks = [u for u in fake.calls if "reviewed" in u and "'### Leverage'" in u]
    assert any("your last attempt added" in u for u in asks)


def test_a_table_a_repair_left_out_is_put_back():
    assert keep_tokens("### A\n\n{{table:debt}}\n\nText.", "### A\n\nBetter.").endswith("{{table:debt}}")
    assert keep_tokens("x {{table:debt}}", "y {{table:debt}}") == "y {{table:debt}}"


async def test_the_recommendation_is_sized_on_its_own_amount():
    terms = SourceDoc("ts", "Term Sheet.pdf", "Facility Amount | Upto INR 1,00,00,000/-\nInterest "
                      "Rate | Fixed 15.00 % P.A.\nSecurity Cover | Minimum 3.0x security cover",
                      "other", 1)

    fig = FIG.replace("| Interest | 27.9", "| Inventory | 300.0 | 400.0 |\n| Debtors | 60.0 | 80.0 |"
                      "\n| Interest | 27.9")
    fig = re.sub(r'("wc_debt": [\d.]+)', r'\1, "inventory": 400.0, "trade_receivables": 80.0', fig)

    class _Fake(_HarnessFake):
        async def __call__(self, system, turns, **kw):  # noqa: ANN001, ANN003
            user = turns[0]["content"]
            if "PART'S RULES — SECTION 4" in user and "Write ONLY the sub-section" in user:
                self.calls.append(user)
                head = re.search(r"Write ONLY the sub-section '### (.+?)'", user).group(1)
                return f"### {head}\n\nWe recommend a limit of Rs. 75 lakh."
            got = await super().__call__(system, turns, **kw)
            return fig if got == FIG else got.replace("{{table:snapshot}}", "{{table:limits}}")

    async def critic(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        return '{"issues": []}'
    fake = _Fake()
    res = await draft_staged(generate=fake, system="S", prompt=parse_master_prompt(MASTER),
                             docs=[*_docs(), terms], analyst_notes="", cache=DigestCache(),
                             model_id="m", progress=lambda *a: None, harness="v2", critic=critic)
    rec = [u for u in fake.calls if "PART'S RULES — SECTION 4" in u]
    assert rec and "BEFORE SANCTION" in rec[0]
    assert "SIZING AT EACH AMOUNT" in rec[0]
    # 260 of stock and debtors after haircuts beside a 250 limit, at 3.0x: nothing is covered.
    sent_back = [u for u in rec if "under the term sheet's minimum 3.00x" in u]
    assert sent_back and "no amount meets it" in sent_back[0]
    row = next(c for c in res.qa["checks"] if "security cover" in c["check"])
    assert row["status"] == "fail" and "Rs. 75.0 lakh leaves" in row["detail"]
    cover = next(f for f in res.findings if f["id"] == "ca_cover")
    assert "at the Rs. 75.0 lakh recommended, 0.80x" in cover["evidence"]
    # The table was placed in the body before the amount was known: it now shows both.
    assert "at the amount recommended** | **0.80x**" in res.draft_md


# ------------------------------------------------------- what a correction may change
SALES = ("## SECTION 3\n\n### Turnover\n\nSales in FY25 were Rs. 3,080.7 lakh and in FY24 Rs. 2,610.2 "
         "lakh, a rise led by the rooftop orders of Acme Solar Private Limited. DSCR is 1.34x on "
         "the locked figures.")
WORDING = {"quote": "a rise led by the rooftop orders of Acme Solar Private Limited",
           "problem": "the sentence is hard to read", "fix": "say it plainly", "settled_by": "wording"}


async def _review_one(part: str, issue: dict, rewritten: str, figures: str = ""):  # noqa: ANN202
    async def reviewer(prompt: str) -> str:
        return json.dumps({"issues": [issue] if "WRONG AGAINST ITSELF" in prompt else []})

    async def rewrite(_p, _old, _task):  # noqa: ANN001, ANN202
        return rewritten
    return await cw.review([part], figures=figures, reviewer=reviewer, rewrite=rewrite,
                           faults=lambda t: [], tables={})


async def test_a_wording_fix_that_moves_a_figure_is_refused_and_named():
    swapped = ("Sales in FY25 were Rs. 2,610.2 lakh and in FY24 Rs. 3,080.7 lakh, growth that came "
               "from the rooftop orders of Acme Solar Private Limited. DSCR is 1.43x on the locked "
               "figures.")
    for bad in (swapped, swapped.replace("1.43x", "1.34x")):
        out, rep = await _review_one(SALES, WORDING, bad)
        assert out == [SALES] and not rep.fixed and len(rep.left) == 1, bad
    plain = ("In FY24 sales were Rs. 2,610.2 lakh and in FY25 Rs. 3,080.7 lakh; the rooftop orders "
             "of Acme Solar Private Limited drove the rise. DSCR is 1.34x on the locked figures.")
    out, rep = await _review_one(SALES, WORDING, plain)
    assert "drove the rise" in out[0] and len(rep.fixed) == 1


async def test_a_figure_fix_may_bring_only_the_figure_its_fix_names_and_prism_holds():
    issue = {"quote": "DSCR is 1.34x on the locked figures", "problem": "Section 4 gives 1.38x",
             "fix": "DSCR is 1.38x", "settled_by": "figures"}
    right = SALES.split("### Turnover\n\n")[1].replace("1.34x", "1.38x")
    out, rep = await _review_one(SALES, issue, right, figures="DSCR FY25 1.38")
    assert "1.38x" in out[0] and len(rep.fixed) == 1
    for bad, figures in ((right.replace("3,080.7", "3,180.7"), "DSCR FY25 1.38"),  # not spoken of
                         (right, "")):                                # 1.38 stands nowhere
        out, rep = await _review_one(SALES, issue, bad, figures=figures)
        assert out == [SALES] and not rep.fixed and len(rep.left) == 1


async def test_a_point_whose_words_still_stand_is_not_counted_fixed():
    same = SALES.split("### Turnover\n\n")[1].replace("on the locked figures", "on locked figures")
    out, rep = await _review_one(SALES, WORDING, same)
    assert not rep.fixed and len(rep.left) == 1 and "its words still stand" in rep.left[0]


async def test_a_point_on_the_terms_is_named_with_what_it_said():
    async def rewrite(*_a):  # noqa: ANN002, ANN202
        raise AssertionError("the terms are never rewritten")
    _out, rep = await _review([{**ISSUE, "quote": "The terms, word for word as they stand",
                                "problem": "the tenor differs from the sanction letter"}], rewrite)
    assert rep.unplaced == 1
    assert rep.as_dict()["unplaced_said"] == [
        "the tenor differs from the sanction letter ('The terms, word for word as they stand')"]


async def test_what_the_whole_read_did_is_put_on_the_job(monkeypatch):
    from test_cam_staged import _Engine, _job_app, _poll
    from test_cam_workbench import LENDING, _call

    from app import cam as cam_mod
    from app.cam_pipeline import DraftResult
    whole = {"fixed": ["Turnover: the sentence is hard to read"], "left": [], "ask": [],
             "proved": [], "unplaced": 0, "unplaced_said": [], "failed": []}

    async def drafted(**_kw):  # noqa: ANN003, ANN202
        return DraftResult("## SECTION 1\n\nText.", "", whole=whole)
    monkeypatch.setattr(cam_mod, "draft_staged", drafted)
    app, _stub = _job_app(monkeypatch, _Engine())
    start = await _call(app, "POST", f"/v1/cam/{LENDING}/draft", json={
        "prompt_doc_id": "master", "source_doc_ids": ["fin-2"]})
    job = await _poll(app, start.json()["job_id"])
    assert job["status"] == "done" and job["whole"] == whole


# ----------------------------------------------- the checks log, and what went unasked
async def test_the_checks_log_is_shown_as_a_log_with_unavailable_sources_open():
    log = ("## Public information checks\n| Check | Source | Status | Finding |\n"
           "| --- | --- | --- | --- |\n| MCA | MCA21 | Verified | source not available to PRISM |")

    class _Fake(_HarnessFake):
        async def __call__(self, system, turns, **kw):  # noqa: ANN001, ANN003
            user = turns[0]["content"]
            if "WRONG AGAINST ITSELF" in user:
                self.calls.append(user)
                return '{"issues": []}'
            if "Public information checks" in user and "PLAN (do not write)" not in user \
                    and "Write ONLY" not in user:
                return log
            return await super().__call__(system, turns, **kw)

    fake = _Fake()
    await _draft(fake, whole_review=True)
    memo = next(u for u in fake.calls if "WRONG AGAINST ITSELF" in u)
    settled = memo.split("===== PRISM'S FIGURES (settled) =====")[1].split("=====")[0]
    assert "Public information checks" not in settled and "| MCA |" not in settled
    shown = memo.split("===== THE PUBLIC-CHECKS LOG")[1].split("===== THE MEMORANDUM")[0]
    assert "| MCA | MCA21 | NOT PERFORMED" in shown and "| Verified |" not in shown


async def test_a_checks_log_or_a_review_that_was_not_had_is_said():
    class _Fake(_HarnessFake):
        async def __call__(self, system, turns, **kw):  # noqa: ANN001, ANN003
            user = turns[0]["content"]
            if "Public information checks" in user and "PLAN (do not write)" not in user \
                    and "Write ONLY" not in user:
                raise RuntimeError("The drafting engine refused (HTTP 503).")
            return await super().__call__(system, turns, **kw)

    async def critic(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        return "The part reads well; I have no JSON for you."
    res = await draft_staged(generate=_Fake(), system="S", prompt=parse_master_prompt(MASTER),
                             docs=_docs(), analyst_notes="", cache=DigestCache(), model_id="m",
                             progress=lambda *a: None, harness="v2", critic=critic,
                             retry_delay_s=0)
    reasons = {n.get("section"): n.get("reason", "") for n in res.notes}
    assert "HTTP 503" in reasons["public information checks"]
    assert any(k.endswith("— review") and "not readable" in v for k, v in reasons.items())


async def test_the_second_try_at_a_sub_section_fix_runs_at_the_engine_s_effort():
    class _Fake(_HarnessFake):
        def __init__(self) -> None:
            super().__init__()
            self.fix_efforts: list[str | None] = []

        async def __call__(self, system, turns, **kw):  # noqa: ANN001, ANN003
            user = turns[0]["content"]
            if "Your sub-section below was reviewed" in user and "sub-section '### Leverage'" in user:
                self.fix_efforts.append(kw.get("effort"))
                return "### Leverage\n\nUnder the A3.6 stress and Rule 12, leverage holds."
            return await super().__call__(system, turns, **kw)

    async def critic(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        return '{"issues": [{"subsection": "Leverage", "problem": "p", "fix": "f"}]}'

    note = SourceDoc("cn", "Leverage note.pdf", "Leverage debt. " * 50, "other", 1)
    for escalate, second in ((True, None), (False, "low")):
        fake = _Fake()
        await draft_staged(generate=fake, system="S", prompt=parse_master_prompt(MASTER),
                           docs=[*_docs(), note], analyst_notes="", cache=DigestCache(),
                           model_id="m", progress=lambda *a: None, harness="v2", critic=critic,
                           repair_effort="low", escalate=escalate)
        # Each time the sub-section is sent back: first at "low", the retry at ``second``.
        assert fake.fix_efforts and len(fake.fix_efforts) % 2 == 0
        assert fake.fix_efforts[0::2] == ["low"] * (len(fake.fix_efforts) // 2)
        assert fake.fix_efforts[1::2] == [second] * (len(fake.fix_efforts) // 2)
