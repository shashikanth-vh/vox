"""Release 378: zips are opened and each document filed on its own; Gemini's meeting
notes are filed as meetings; the mail engine is Sarvam."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from app.docs.archive import ingest_file, unpack
from app.mail import reader as mailr
from app.mail.extract import EngineUnavailableError, ExtractError, Extractor, resolve_engine
from app.mail.store import MailStore
from app.mail.threads import parse_thread
from tests.test_document_readers import ACME, BETA, AttGoogle, FakeIngest
from tests.test_mailbox import INTERNAL, LABELS, FakeRegister, _b64, _connected, _msg, _thread

D0 = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)


def _zip(files: dict[str, bytes], *, encrypt_flag: bool = False) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    raw = buf.getvalue()
    if encrypt_flag:      # mark the first entry as encrypted (flag bit 0), as a locked zip does
        z = bytearray(raw)
        i = z.find(b"PK\x01\x02")
        z[i + 8] |= 0x1
        raw = bytes(z)
    return raw


INNER_BANK = _zip({"HDFC statement Apr-Sep.pdf": b"%PDF bank " + b"x" * 100})
PARCEL = _zip({
    "KYC/PAN card.pdf": b"%PDF pan " + b"p" * 100,
    "FY25 audited.xlsx": b"xlsx-bytes " + b"f" * 100,
    "scan_0012.pdf": b"%PDF scan " + b"s" * 100,
    "__MACOSX/._scan_0012.pdf": b"junk",
    ".DS_Store": b"junk",
    "logo.png": b"\x89PNG small",
    "bank/more.zip": INNER_BANK,
})


# --------------------------------------------------------------------------- #
# Zips
# --------------------------------------------------------------------------- #
def test_a_zip_is_opened_and_junk_and_logos_are_left_out():
    inner, left_out = unpack(PARCEL)
    names = sorted(x.name for x in inner)
    assert names == ["FY25 audited.xlsx", "HDFC statement Apr-Sep.pdf", "PAN card.pdf", "scan_0012.pdf"]
    assert left_out == 1, "the small logo"
    bank = next(x for x in inner if x.name.startswith("HDFC"))
    assert bank.path == "bank/more.zip/HDFC statement Apr-Sep.pdf" and bank.dirs == ["bank", "more"]


@pytest.mark.asyncio
async def test_each_document_in_a_zip_is_filed_in_its_own_folder():
    ingest = FakeIngest()
    answers, left = await ingest_file(ingest, "EVAM", "e-acme", PARCEL, "KYC documents.zip",
                                      "application/zip", {"kind": "email", "source_ref": "email:abc:def",
                                                          "section": None, "meta": {"subject": "Docs"}})
    assert len(answers) == 4 and left == 1
    by_name = {c["filename"]: c for c in ingest.calls}
    assert by_name["PAN card.pdf"]["section"] == "kyc"
    assert by_name["FY25 audited.xlsx"]["section"] == "fin"
    assert by_name["HDFC statement Apr-Sep.pdf"]["section"] == "bank"
    # a file whose own name says nothing takes the zip's name as the folder hint
    assert by_name["scan_0012.pdf"]["section"] == "kyc"
    assert all(c["source_ref"].startswith("email:abc:def#") for c in ingest.calls)
    assert len({c["source_ref"] for c in ingest.calls}) == 4
    assert by_name["PAN card.pdf"]["meta"]["from_zip"] == "KYC documents.zip"
    assert by_name["PAN card.pdf"]["mime"] == "application/pdf"
    # handed over again (a retry): every inner file is recognised
    again, _ = await ingest_file(ingest, "EVAM", "e-acme", PARCEL, "KYC documents.zip",
                                 "application/zip", {"kind": "email", "source_ref": "email:abc:def"})
    assert {a["outcome"] for a in again} == {"seen"}


@pytest.mark.asyncio
async def test_a_locked_or_damaged_zip_is_kept_as_one_file():
    for raw in (_zip({"a.pdf": b"%PDF a" * 50}, encrypt_flag=True), b"PK\x03\x04 not really a zip"):
        ingest = FakeIngest()
        answers, _ = await ingest_file(ingest, "EVAM", "e-acme", raw, "locked.zip", "application/zip",
                                       {"kind": "email", "source_ref": "email:z:1"})
        [call] = ingest.calls
        assert len(answers) == 1 and call["filename"] == "locked.zip"
        assert call["source_ref"] == "email:z:1" and call["meta"]["kept_as_zip"]


@pytest.mark.asyncio
async def test_a_drive_zips_inner_files_keep_their_own_revision_key():
    ingest = FakeIngest()
    await ingest_file(ingest, "EVAM", "e-acme", PARCEL, "docs.zip", "application/zip",
                      {"kind": "drive", "source_ref": "drive:F1:v1", "item_key": "drive:F1"},
                      folders=["02 Financials"])
    keys = {c["item_key"] for c in ingest.calls}
    assert len(keys) == 4 and all(k.startswith("drive:F1#") for k in keys)
    # the Drive folder speaks first
    assert {c["section"] for c in ingest.calls if c["filename"] == "scan_0012.pdf"} == {"fin"}


class ZipGoogle(AttGoogle):
    async def attachment(self, access: str, message_id: str, attachment_id: str) -> bytes:
        self.fetched.append(attachment_id)
        return PARCEL


def _zip_msg(mid: str) -> dict[str, Any]:
    m = _msg(mid, "Ravi Shah <ravi@acmesolar.in>", "madhu@evamfinance.com", D0,
             "KYC documents", "Hi Madhu, PFA the KYC set as a zip.")
    m["payload"]["mimeType"] = "multipart/mixed"
    m["payload"]["parts"].append({"mimeType": "application/zip", "filename": "KYC set.zip",
                                  "headers": [{"name": "Content-Disposition", "value": "attachment"}],
                                  "body": {"attachmentId": "Z1", "size": len(PARCEL)}})
    return m


@pytest.mark.asyncio
async def test_a_zip_attachment_files_each_document_inside(tmp_path):
    google = ZipGoogle("madhu@evamfinance.com", {"tz": _thread("tz", _zip_msg("mz"))})
    google.added = ["tz"]
    reg, ingest = FakeRegister([ACME, BETA]), FakeIngest()
    store = MailStore(str(tmp_path / "mail.json"))
    reader = mailr.MailReader(store, google, Extractor("stub"), reg.firms_fn, reg.subject_fn,
                              reg.file_fn, reg.intel_fn,
                              mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS),
                              ["EVAM"], ingest=ingest)
    _connected(reader, "madhu@evamfinance.com")
    stats = await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert stats["filed"] == 1
    assert stats["documents"] == {"new": 4, "left out": 1}
    assert sorted(c["filename"] for c in ingest.calls) == [
        "FY25 audited.xlsx", "HDFC statement Apr-Sep.pdf", "PAN card.pdf", "scan_0012.pdf"]
    assert all(c["entity_id"] == "e-acme" for c in ingest.calls)


# --------------------------------------------------------------------------- #
# Gemini's meeting notes
# --------------------------------------------------------------------------- #
NOTES = ("Meeting records Transcript Recording\n\nInvited Ravi Shah ravi@acmesolar.in "
         "Madhu Goud madhu@evamfinance.com\n\nSummary\nThe team discussed a Rs 25 crore term "
         "loan for the Jodhpur plant. Ravi will share the audited financials by Friday.\n\n"
         "Thanks,\nSuggested next steps\nMadhu to send indicative terms.")


def _notes_msg(mid: str, to: str, subject: str, text: str = NOTES, when: datetime = D0) -> dict[str, Any]:
    m = _msg(mid, "Gemini <gemini-notes@google.com>", to, when, subject, text)
    m["payload"]["parts"].append({"mimeType": "text/html", "body": {"data": _b64(
        '<a href="https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz012345/edit">Notes</a>')}})
    return m


def _meeting_reader(tmp_path, google, reg) -> mailr.MailReader:
    store = MailStore(str(tmp_path / "mail.json"))
    return mailr.MailReader(store, google, Extractor("stub"), reg.firms_fn, reg.subject_fn,
                            reg.file_fn, reg.intel_fn,
                            mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS),
                            ["EVAM"], ingest=FakeIngest())


def test_gemini_notes_are_a_meeting_with_its_title_and_no_links():
    t = parse_thread(_thread("tn", _notes_msg("n1", "madhu@evamfinance.com",
                                              "Notes: “Acme Solar <> Evam” Dec 3, 2026")))
    assert t.is_meeting_notes and t.meeting_title == "Acme Solar <> Evam"
    assert t.first.links == [], "the notes document is Evam's, never filed"
    assert "Thanks," in t.first.text, "notes are read whole, not cut at a 'signature'"


@pytest.mark.asyncio
async def test_meeting_notes_are_filed_once_as_a_meeting(tmp_path):
    subject = "Notes: “Acme Solar <> Evam” Dec 3, 2026"
    google = AttGoogle("madhu@evamfinance.com", {"tn": _thread("tn", _notes_msg("n1", "madhu@evamfinance.com",
                                                                                 subject))})
    google.added = ["tn"]
    reg = FakeRegister([ACME, BETA])
    reader = _meeting_reader(tmp_path, google, reg)
    _connected(reader, "madhu@evamfinance.com")
    stats = await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert stats["filed"] == 1 and stats["meetings"] == 1, stats
    [(_, row)] = reg.filed
    assert row["interaction_type"] == "Virtual Meeting / Video Call"
    assert row["direction"] == "Outbound"
    assert row["meta"]["kind"] == "meeting notes" and row["meta"]["subject"] == "Acme Solar <> Evam"
    assert {"name": "", "email": "ravi@acmesolar.in"} in row["attendees"]
    assert not any(a["email"] == "gemini-notes@google.com" for a in row["attendees"])
    assert "Gemini's meeting notes" in row["notes"]
    assert reader._ingest.calls == [], "the notes document link is not fetched"

    # Divya was in the meeting too: Gemini sends her her own copy (another Message-ID)
    g2 = AttGoogle("divya@evamfinance.com", {"td": _thread("td", _notes_msg("n2", "divya@evamfinance.com",
                                                                            subject))})
    g2.added = ["td"]
    reader.google = g2
    _connected(reader, "divya@evamfinance.com")
    s2 = await reader.run_mailbox("EVAM", "divya@evamfinance.com")
    assert s2["skipped"] == {"meeting already filed": 1} and len(reg.filed) == 1


@pytest.mark.asyncio
async def test_internal_meeting_notes_are_left_out_and_outside_invitees_place_a_meeting(tmp_path):
    # naming no company (one that names companies appears under them: test_whole_team)
    internal = ("Summary\nLeave plan for December and the office move.\n"
                "Invited Madhu Goud madhu@evamfinance.com")
    generic = NOTES.replace("ravi@acmesolar.in", "ravi@acmesolar.in")
    google = AttGoogle("madhu@evamfinance.com", {
        "ti": _thread("ti", _notes_msg("n3", "madhu@evamfinance.com", "Notes: Weekly team sync",
                                       internal)),
        "tg": _thread("tg", _notes_msg("n4", "madhu@evamfinance.com", "Notes: Monday call",
                                       generic, when=D0 + timedelta(days=1)))})
    google.added = ["ti", "tg"]
    reg = FakeRegister([ACME, BETA])
    reader = _meeting_reader(tmp_path, google, reg)
    _connected(reader, "madhu@evamfinance.com")
    stats = await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert stats["skipped"] == {"internal meeting notes": 1}
    assert stats["filed"] == 1 and stats["queued"] == 0
    [(_, row)] = reg.filed
    assert row["meta"]["matched_on"] == "domain acmesolar.in"


# --------------------------------------------------------------------------- #
# Sarvam
# --------------------------------------------------------------------------- #
NOTE_JSON = {"summary": "Acme wants a Rs 25 crore term loan.", "discussed": ["term loan"],
             "decisions": [], "asks": [], "amounts": ["Rs 25 crore"], "next_step": None,
             "next_step_date": None, "signal": "NONE", "signal_reason": None,
             "counterparty_name": "Ravi Shah", "evidence_quote": "term loan of Rs 25 crore"}


def test_auto_picks_sarvam_and_never_claude():
    assert resolve_engine("auto", "sk-ant", "sv-key") == "sarvam:sarvam-105b-conversations"
    assert resolve_engine("auto", "sk-ant", "") == "stub"
    assert resolve_engine("sarvam", "", "k") == "sarvam:sarvam-105b-conversations"


def _sarvam(handler) -> Extractor:
    return Extractor("sarvam:sarvam-105b-conversations", sarvam_key="sv-key",
                     http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


@pytest.mark.asyncio
async def test_sarvam_reads_a_conversation_with_one_header_and_no_reasoning_field():
    seen: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append({"headers": dict(req.headers), "body": body})
        if "api-subscription-key" in req.headers:
            return httpx.Response(401, json={"error": {"message": "use bearer"}})
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "content": "<think>reading</think>```json\n" + json.dumps(NOTE_JSON) + "\n```"}}],
            "usage": {"prompt_tokens": 900, "completion_tokens": 120}})

    t = parse_thread(_thread("t", _msg("m", "Ravi <ravi@acmesolar.in>", "madhu@evamfinance.com", D0,
                                       "Term loan", "We need Rs 25 crore.")))
    note = await _sarvam(handler).note(t, "Acme Solar")
    assert note["summary"].startswith("Acme wants")
    assert len(seen) == 2
    assert "authorization" not in seen[0]["headers"] and "api-subscription-key" not in seen[1]["headers"]
    assert "reasoning_effort" not in seen[0]["body"]
    assert seen[0]["body"]["model"] == "sarvam-105b-conversations"


@pytest.mark.asyncio
async def test_sarvam_reasoning_past_the_budget_gets_a_bigger_one_and_the_answer_is_salvaged():
    budgets: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        budgets.append(body["max_tokens"])
        if len(budgets) == 1:
            return httpx.Response(200, json={"choices": [{"finish_reason": "length",
                                                          "message": {"content": None}}]})
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "content": "", "reasoning_content": "Let me think {\"x\": 1} " + json.dumps(NOTE_JSON)}}]})

    t = parse_thread(_thread("t", _msg("m", "Ravi <ravi@acmesolar.in>", "madhu@evamfinance.com", D0,
                                       "Term loan", "We need Rs 25 crore.")))
    note = await _sarvam(handler).note(t)
    assert budgets == [4096, 8192] and note["counterparty_name"] == "Ravi Shah"


def _cut_then_whole(budgets: list[int], whole_from: int):
    """Sarvam as it answered for a long company's brief in production (2 Jan 2027): the
    answer stops at the budget, half way through a string."""
    whole = json.dumps({"brief": "Sample Alloys sought Rs 30 crore from six lenders. " * 40,
                        "parties": [{"party": "Sample Bank", "status": "Sanctioned."}]})

    def handler(req: httpx.Request) -> httpx.Response:
        budgets.append(json.loads(req.content)["max_tokens"])
        if budgets[-1] >= whole_from:
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                                          "message": {"content": whole}}]})
        return httpx.Response(200, json={"choices": [{"finish_reason": "length",
                                                      "message": {"content": whole[:900]}}]})
    return handler


@pytest.mark.asyncio
async def test_a_sarvam_answer_cut_off_at_the_budget_is_asked_again_with_more_room():
    budgets: list[int] = []
    ans = await _sarvam(_cut_then_whole(budgets, 16384)).ask_json("Write the brief.", "the log",
                                                                  key="brief", max_tokens=4096)
    assert budgets == [4096, 8192, 16384]
    assert ans["brief"].startswith("Sample Alloys") and ans["parties"][0]["party"] == "Sample Bank"


@pytest.mark.asyncio
async def test_an_answer_still_cut_off_at_the_most_room_says_so_in_plain_words():
    budgets: list[int] = []
    with pytest.raises(ExtractError) as err:
        await _sarvam(_cut_then_whole(budgets, 10 ** 9)).ask_json("Write the brief.", "the log",
                                                                  key="brief", max_tokens=8192)
    assert budgets == [8192, 16384], "asked again once, then no more"
    assert "cut off" in str(err.value) and "Unterminated" not in str(err.value)
    assert not isinstance(err.value, EngineUnavailableError), "one long answer does not pause the desk"


@pytest.mark.asyncio
@pytest.mark.parametrize("after", [
    "\n{WHOLE}",                                        # the same answer, written twice
    "\n\nNote: the parties list {6 lenders} is complete.",  # a remark with braces in it
    "\n{\"brief\": \"Sample Alloys sought",              # a second copy, cut off
])
async def test_an_answer_followed_by_more_is_read_and_the_rest_is_left(after):
    """As Sarvam answered for a 50-interaction brief in production (2 Jan 2027): "Extra
    data: line 2 column 1". The answer itself was whole."""
    whole = json.dumps({"brief": "Sample Alloys sought Rs 30 crore from six lenders.",
                        "parties": [{"party": "Sample Bank", "status": "Sanctioned."}],
                        "open": [{"who": "Evam Finance", "what": "Send the signed KFS."}]})
    calls: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "content": whole + after.replace("{WHOLE}", whole)}}]})

    ans = await _sarvam(handler).ask_json("Write the brief.", "the log", key="brief")
    assert len(calls) == 1
    assert ans["brief"].startswith("Sample Alloys") and ans["open"][0]["who"] == "Evam Finance"


@pytest.mark.asyncio
async def test_a_small_object_before_the_answer_does_not_stand_in_for_it():
    whole = json.dumps({"brief": "Sample Alloys sought Rs 30 crore from six lenders.", "parties": []})

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "content": 'First {"plan": 1} then the answer:\n' + whole + "\nDone {ok}."}}]})

    ans = await _sarvam(handler).ask_json("Write the brief.", "the log", key="brief")
    assert ans["brief"].startswith("Sample Alloys")


@pytest.mark.asyncio
async def test_an_answer_the_model_finished_but_got_wrong_is_not_asked_again():
    calls: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                                      "message": {"content": '{"brief": "oops}'}}]})

    with pytest.raises(ExtractError):
        await _sarvam(handler).ask_json("Write the brief.", "the log", key="brief")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_no_sarvam_key_or_credit_pauses_reading_instead_of_dropping_mail():
    t = parse_thread(_thread("t", _msg("m", "Ravi <ravi@acmesolar.in>", "madhu@evamfinance.com", D0,
                                       "Term loan", "We need Rs 25 crore.")))
    with pytest.raises(EngineUnavailableError):
        await Extractor("sarvam:sarvam-105b-conversations").note(t)

    def broke(req: httpx.Request) -> httpx.Response:
        return httpx.Response(402, json={"error": {"message": "insufficient credits"}})

    with pytest.raises(EngineUnavailableError):
        await _sarvam(broke).note(t)


@pytest.mark.asyncio
async def test_a_meeting_is_described_to_the_model_as_a_meeting():
    sent: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content)["messages"][1]["content"])
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(NOTE_JSON)}}]})

    t = parse_thread(_thread("tn", _notes_msg("n1", "madhu@evamfinance.com",
                                              "Notes: “Acme Solar <> Evam” Dec 3, 2026")))
    await _sarvam(handler).note(t, "Acme Solar", meeting=True)
    assert "notes (Google Gemini) of a MEETING" in sent[0] and "Meeting: Acme Solar <> Evam" in sent[0]
