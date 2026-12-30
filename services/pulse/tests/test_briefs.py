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
