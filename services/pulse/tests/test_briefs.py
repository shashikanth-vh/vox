"""Release 427: the brief of a company's interactions, written with Sarvam."""

from __future__ import annotations

from typing import Any

import pytest

from app import briefs
from app.mail.extract import EngineUnavailableError, ExtractError


class FakeSarvam:
    engine = "sarvam:sarvam-105b-conversations"

    def __init__(self, fail: Exception | None = None, empty: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail, self.empty = fail, empty

    async def ask_json(self, system: str, content: str, *, key: str,
                       max_tokens: int = 1024) -> dict[str, Any]:
        self.calls.append((key, content))
        if self.fail:
            raise self.fail
        if key == "minutes":
            body = content.split(":\n", 1)[1]
            return {"minutes": [ln[:60] for ln in body.splitlines() if ln.strip()]}
        if self.empty:
            return {"brief": "  "}
        return {"brief": "IndusInd has sanctioned ₹30 Cr; documents are being signed.",
                "parties": [{"party": "IndusInd Bank", "status": "Revised sanction issued, 14 Dec"}],
                "open": ["Inframat to send AU details on letterhead"], "watch": ["CEO's past defaults"]}


def _entry(i: int, summary: str = "", **more: Any) -> dict[str, Any]:
    return {"at": f"2026-{1 + i % 12:02d}-{1 + i % 28:02d}", "kind": "E-mail", "direction": "Inbound",
            "with": "Praveen Moses", "by": "prateek@evamfinance.com",
            "summary": summary or f"Entry number {i} about the sanction", **more}


def test_an_entry_reads_on_one_line_with_what_was_decided():
    line = briefs.entry_text(_entry(0, "IndusInd sent the  revised sanction", decisions=["Margin stays 25%"],
                                    amounts=["₹30.00 Cr"], signal="AMBER: guarantee not released",
                                    next="Send AU details"))
    assert line == ("2026-01-01 | E-mail, inbound | with Praveen Moses | logged by prateek@evamfinance.com | "
                    "IndusInd sent the revised sanction | decided: Margin stays 25% | amounts: ₹30.00 Cr | "
                    "flag AMBER: guarantee not released | next: Send AU details")
    assert briefs.entry_text({}) == "undated | Entry | (no summary)"


def test_a_log_is_split_on_whole_entries():
    parts = briefs.split([f"line {i} " + "x" * 40 for i in range(10)], 120)
    assert all(len(p) <= 120 for p in parts) and len(parts) == 5
    assert "\n".join(parts).count("line ") == 10
    assert briefs.split(["y" * 500], 100) == ["y" * 100]


def test_the_brief_is_always_written_with_sarvam():
    assert briefs.brief_engine("sarvam:sarvam-m") == "sarvam:sarvam-m"
    assert briefs.brief_engine("anthropic:claude") == "sarvam:sarvam-105b-conversations"
    assert briefs.brief_engine("stub") == "sarvam:sarvam-105b-conversations"


async def test_a_short_log_is_read_in_one_request():
    sarvam = FakeSarvam()
    out = await briefs.write(sarvam, "Inframat Alloys", [_entry(i) for i in range(5)])  # type: ignore[arg-type]
    assert [k for k, _ in sarvam.calls] == ["brief"]
    content = sarvam.calls[0][1]
    assert content.startswith("Company: Inframat Alloys\nIts log has 5 entries, 2026-01-01 to 2026-05-05.")
    assert all(f"Entry number {i} " in content for i in range(5))
    assert out["parties"][0]["party"] == "IndusInd Bank" and out["watch"] == ["CEO's past defaults"]


async def test_a_long_log_is_read_in_parts_and_every_entry_is_read():
    sarvam = FakeSarvam()
    entries = [_entry(i, f"Entry number {i} " + "about the sanction terms " * 8) for i in range(120)]
    out = await briefs.write(sarvam, "Inframat Alloys", entries, left_out=7)  # type: ignore[arg-type]
    keys = [k for k, _ in sarvam.calls]
    assert keys[-1] == "brief" and keys.count("brief") == 1 and keys.count("minutes") >= 3
    read = "\n".join(c for k, c in sarvam.calls if k == "minutes")
    assert all(f"Entry number {i} " in read for i in range(120)), "no entry is skipped"
    final = sarvam.calls[-1][1]
    assert "(7 older entries are not included)" in final and "Minutes of every entry" in final
    assert len(final) < briefs.BUDGET_CHARS + 400
    assert out["brief"].startswith("IndusInd")


def test_the_brief_is_tidied_where_the_model_does_not_follow_the_prompt():
    """From the briefs on staging: dates came as 2026-12-29, the desk as "EVM Finance", and
    the company itself stood in the list of parties it is dealing with."""
    got = briefs.tidy({
        "brief": "On 2026-12-29 Inframat asked EVM Finance for signatures; a call is set for 2026-12-03.",
        "parties": [{"party": "IndusInd Bank", "status": "As of 2026-12-14 it awaits the accepted letter."},
                    {"party": "Inframat Alloys Private Limited", "status": "Paid stamp duty."},
                    {"party": "Evam Finance", "status": "Chasing."},
                    {"party": "Inframat Industries Pvt Ltd", "status": "Sister company; a guarantor."}],
        "open": ["EVM Finance to send the KFS by 2027-01-05."], "watch": []}, "Inframat Alloys Pvt. Ltd.")
    assert got["brief"] == ("On 29 Dec 2026 Inframat asked Evam Finance for signatures; a call is set for "
                            "3 Dec 2026.")
    assert [p["party"] for p in got["parties"]] == ["IndusInd Bank", "Inframat Industries Pvt Ltd"]
    assert got["parties"][0]["status"] == "As of 14 Dec 2026 it awaits the accepted letter."
    assert got["open"] == ["Evam Finance to send the KFS by 5 Jan 2027."]
    # 430: a stage the screen knows is kept in its own spelling; any other is left out
    got = briefs.tidy({"brief": "x", "parties": [{"party": "A Bank", "stage": "term sheet", "status": "s"},
                                                  {"party": "B Bank", "stage": "Nearly done", "status": "s"}],
                       "open": [{"who": "EVM Finance", "what": "Send the KFS", "by": "2027-01-05"}]}, "Acme")
    assert got["parties"] == [{"party": "A Bank", "status": "s", "stage": "Term sheet"},
                              {"party": "B Bank", "status": "s"}]
    assert got["open"] == [{"who": "Evam Finance", "what": "Send the KFS", "by": "5 Jan 2027"}]
    # a figure that only looks like a date is left alone
    assert briefs.tidy({"brief": "Ref 2026-13-40 and A/c 12026-12-291.", "parties": []}, "X")["brief"] == (
        "Ref 2026-13-40 and A/c 12026-12-291.")


async def test_an_empty_answer_is_a_failure_not_a_blank_brief():
    with pytest.raises(ExtractError):
        await briefs.write(FakeSarvam(empty=True), "Acme", [_entry(1)])  # type: ignore[arg-type]


async def test_what_is_owed_is_written_and_a_failure_goes_back_with_its_reason():
    owed = {"items": [{"entity_id": "e-1", "company": "Inframat Alloys", "fingerprint": "5:x", "total": 5,
                       "entries": [_entry(i) for i in range(5)]},
                      {"entity_id": "e-2", "company": "Acme", "fingerprint": "1:y", "entries": [_entry(1)]}]}
    sent: list[dict[str, Any]] = []

    async def get_owed(tenant: str) -> dict[str, Any]:
        return owed

    async def written(tenant: str, entity: str, fingerprint: str, **kw: Any) -> None:
        sent.append({"tenant": tenant, "entity": entity, "fingerprint": fingerprint, **kw})

    stats = await briefs.serve("evam", get_owed, written, FakeSarvam())  # type: ignore[arg-type]
    assert stats == {"written": 2, "failed": 0}
    assert [(s["entity"], s["fingerprint"], s["covers"]) for s in sent] == [
        ("e-1", "5:x", 5), ("e-2", "1:y", 1)]
    assert sent[0]["brief"]["open"] and sent[0]["error"] is None and sent[0]["engine"].startswith("sarvam:")

    sent.clear()
    down = FakeSarvam(fail=EngineUnavailableError("SARVAM_API_KEY is not set for the mail engine"))
    stats = await briefs.serve("evam", get_owed, written, down)  # type: ignore[arg-type]
    assert stats == {"written": 0, "failed": 2}
    assert all(s["brief"] is None for s in sent)
    assert sent[0]["error"] == ("Sarvam is not available to PULSE: SARVAM_API_KEY is not set for the "
                                "mail engine")


# ----------------------------------------------------------------- release 435: the whole period

_LENDERS = [   # (organisation as the log spells it, month, how many entries)
    ("Probe42", 2, 1), ("Kotak Mahindra Bank", 3, 2), ("Bajaj Finserv", 3, 2), ("IndusInd Bank", 4, 3),
    ("ICICI Bank", 4, 4), ("Vivriti Capital", 4, 2), ("Northern Arc", 5, 3), ("Standard Chartered", 6, 2),
    ("IndusInd Bank", 7, 4), ("ESAF Small Finance Bank", 7, 2), ("ESAF Bank", 8, 2),
    ("Siemens Financial", 8, 2), ("NorthernArc Capital", 9, 3), ("Siemens", 9, 2), ("Godrej Capital", 9, 2),
    ("ICICI Bank", 9, 1), ("-", 10, 2), ("IndusInd Bank", 10, 4), ("Ms. Namrata Talwar", 12, 1),
    ("Rajender Singh Chauhan", 12, 2), ("HDFC Bank", 12, 2), ("Inframat Alloys Pvt Ltd", 12, 2),
    ("IAPL", 12, 1), ("IndusInd Bank", 12, 8),
]


def _inframat() -> list[dict[str, Any]]:
    """A log shaped like the one the first brief on staging was written from: ten months,
    a dozen lenders, the last fortnight all one bank."""
    out, day = [], 0
    for org, month, n in _LENDERS:
        for i in range(n):
            day += 1
            out.append({"at": f"2026-{month:02d}-{1 + day % 27:02d}", "kind": "E-mail",
                        "direction": "Inbound",
                        "with": "Rajender Singh Chauhan" if day % 3 else "Praveen Moses",
                        "by": "prateek@evamfinance.com",
                        "summary": f"{org}: step {i + 1} of its part in the Rs. 30.00 Cr facility, "
                                   + "with the documents and the terms discussed at length " * 5})
    return sorted(out, key=lambda e: e["at"])


class StagingSarvam(FakeSarvam):
    """Minutes in the form asked for; a brief as Sarvam wrote it on staging — one bank,
    then a guarantor and the company's CFO as "parties", steps with no date."""

    async def ask_json(self, system: str, content: str, *, key: str,
                       max_tokens: int = 1024) -> dict[str, Any]:
        self.calls.append((key, content))
        if key == "minutes":
            facts = []
            for ln in content.split(":\n", 1)[1].splitlines():
                at, said = ln.split(" | ")[0], ln.split(" | ")[4]
                org, _, what = said.partition(": ")
                facts.append(f"{at} | {org} | {what[:90]}")
            return {"minutes": facts}
        return {"brief": "Inframat is seeking Rs. 30.00 Cr; IndusInd Bank has broadly agreed.",
                "parties": [{"party": "IndusInd Bank", "stage": "sanctioned",
                             "status": "Documents being signed."},
                            {"party": "HDFC Bank", "status": "Asked to confirm release of the guarantee."},
                            {"party": "Ms. Namrata Talwar", "status": "Her guarantee is pending."},
                            {"party": "Rajender Singh Chauhan", "status": "Sent the factory approvals."}],
                "others": ["Probe42"],
                "open": [{"who": "IndusInd Bank", "what": "Arrange a meeting", "since": "21 Dec 2026"},
                         {"who": "Evam Finance", "what": "Send the signed KFS back", "since": "2026-12-29"},
                         {"who": "Inframat", "what": "Give AU details", "by": "this week"}],
                "timeline": [{"at": "8 Jul 2026", "what": "IndusInd sent its sanction letter."},
                             {"at": "3 Apr 2026", "what": "The IM went out to lenders."},
                             {"at": "2026-09-10", "what": "Northern Arc dropped the case."},
                             {"at": "soon", "what": ""}],
                "watch": ["Interest rates are still open."]}


async def test_a_long_log_keeps_every_lender_from_the_first_month_to_the_last():
    sarvam, entries = StagingSarvam(), _inframat()
    out = await briefs.write(sarvam, "Inframat Alloys Private Limited", entries)  # type: ignore[arg-type]
    keys = [k for k, _ in sarvam.calls]
    assert keys.count("brief") == 1 and keys.count("minutes") >= 3
    final = sarvam.calls[-1][1]
    # the writer is handed every organisation, however early, and the newest entries word for word
    for name in ("Kotak Mahindra Bank", "Bajaj Finserv", "Vivriti Capital", "Standard Chartered",
                 "Godrej Capital", "ICICI Bank", "HDFC Bank", "IndusInd Bank", "Probe42"):
        assert f"## {name} — " in final, name
    assert briefs.entry_text(entries[-1]) in final and "Minutes of every entry" not in final
    assert len(final) <= briefs.BUDGET_CHARS, "it fits one request without a second condensing"

    names = [p["party"] for p in out["parties"]]
    # one bank under its two spellings is one party; people, the company and its initials are none
    assert sorted(names) == sorted([
        "IndusInd Bank", "HDFC Bank", "Godrej Capital", "ICICI Bank", "NorthernArc Capital",
        "Siemens Financial", "ESAF Small Finance Bank", "Standard Chartered", "Vivriti Capital",
        "Kotak Mahindra Bank", "Bajaj Finserv"])
    assert names[:2] == ["IndusInd Bank", "HDFC Bank"]
    assert names[-1] in ("Kotak Mahindra Bank", "Bajaj Finserv")
    by = {p["party"]: p for p in out["parties"]}
    indus, kotak, arc = by["IndusInd Bank"], by["Kotak Mahindra Bank"], by["NorthernArc Capital"]
    assert indus["stage"] == "Sanctioned" and indus["status"] == "Documents being signed."
    assert indus["since"].startswith("2026-04-") and indus["as_of"].startswith("2026-12-")
    # a lender the writer left out is answered for from the ledger: its last fact, its dates, no stage
    assert "step 2 of its part" in kotak["status"] and "stage" not in kotak
    assert kotak["since"].startswith("2026-03-") and kotak["as_of"].startswith("2026-03-")
    assert arc["since"].startswith("2026-05-") and arc["as_of"].startswith("2026-09-")
    # open steps: the newest first, by the entry each comes from; the timeline in order of date
    assert [(s["who"], s.get("since")) for s in out["open"]] == [
        ("Evam Finance", "2026-12-29"), ("IndusInd Bank", "2026-12-21"), ("Inframat", None)]
    assert [e["at"] for e in out["timeline"]] == ["2026-04-03", "2026-07-08", "2026-09-10"]
    assert "others" not in out


async def test_minutes_that_name_no_organisation_fall_back_to_the_minutes_cut_in_the_middle():
    sarvam = FakeSarvam()
    entries = [_entry(i, f"Entry number {i} " + "about the sanction terms " * 30) for i in range(400)]
    await briefs.write(sarvam, "Inframat Alloys", entries,  # type: ignore[arg-type]
                       budget=4000, chunk=3000)
    final = sarvam.calls[-1][1]
    assert "Minutes of every entry" in final and len(final) < 4400
    if "the middle of the log is left out here" in final:
        # the first months are kept
        assert final.index("2026-01-01") < final.index("the middle of the log")


def test_dates_names_and_people_are_read_as_the_ledger_needs():
    assert briefs.iso_date("29 Dec 2026") == "2026-12-29" == briefs.iso_date("2026-12-29")
    assert briefs.iso_date("on 3rd September, 2026 they met") == "2026-09-03"
    assert briefs.iso_date("Dec 2026") == "" == briefs.iso_date("this week") == briefs.iso_date(None)
    same = lambda a, b: briefs._same(briefs._org_key(a), briefs._org_key(b))  # noqa: E731
    assert same("ESAF Bank", "ESAF Small Finance Bank") and same("Northern Arc", "NorthernArc Capital")
    assert same("Kotak", "Kotak Mahindra Bank") and same("IndusInd", "Indusind Bank")
    assert same("Siemens", "Siemens Financial")
    assert not same("ICICI Bank", "IndusInd Bank") and not same("SBI", "SBI Capital Markets Securities Trust")
    people = briefs.people_of([{"with": "Rajender Singh Chauhan"}, {"with": "Prabhat, Bipul"},
                               {"with": "Anshuman S | NorthernArc"}, {"with": "Kotak Mahindra Bank"}, {}])
    assert people == {"rajendersinghchauhan", "prabhat", "bipul"}
    company = "Inframat Alloys Private Limited"
    for name in ("Rajender Singh Chauhan", "Ms. Namrata Talwar", "Mr. A. Shah", company, "Inframat",
                 "IAPL", "Evam Finance", "EVAM", "-", "", "the company"):
        assert briefs.not_a_party(name, company, people), name
    for name in ("IndusInd Bank", "Inframat Industries Pvt Ltd", "Kotak Mahindra Bank", "Probe42"):
        assert not briefs.not_a_party(name, company, people), name
    assert not briefs.not_a_party("Tata Capital", "Tata Steel Ltd", people)


def test_the_digest_of_a_very_long_ledger_still_names_every_organisation():
    notes = [f"{1 + i % 27} Mar 2026 | Lender {n:02d} Bank | fact {i} " + "with detail " * 20
             for n in range(40) for i in range(30)]
    orgs, general, formed = briefs.ledger(notes + ["a note in no form"], "Acme Ltd", set())
    assert len(orgs) == 40 and formed == 1200 and general == ["a note in no form"]
    text = briefs.digest(orgs, general, ["2026-03-28 | E-mail | the newest entry"], 14000)
    assert len(text) <= 14000 and all(f"## Lender {n:02d} Bank — 30 facts" in text for n in range(40))
    assert text.rstrip().endswith("2026-03-28 | E-mail | the newest entry")
