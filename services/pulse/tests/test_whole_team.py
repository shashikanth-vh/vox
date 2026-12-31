"""Release 439: the whole desk connected at once. Every colleague's mailbox holds its own
copy of a customer's conversation (sent to one, copied to the rest, one copied in
later), every colleague's Drive shows the same shared customer folders, and Gemini
sends each attendee their own notes of a meeting. Read at the same moment, each
conversation is filed once, each file is one document, each meeting one entry — and
notes of an internal meeting appear under the companies they name."""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from typing import Any

import pytest

from app.drive import reader as driver
from app.mail import reader as mailr
from app.mail.extract import Extractor, stub_note
from app.mail.match import Firm
from app.mail.store import MailStore
from tests.test_document_readers import PDF, DriveGoogle, FakeDrive, FakeIngest, _att_msg, _tree
from tests.test_mailbox import ACME, BETA, D0, INTERNAL, LABELS, FakeGoogle, FakeRegister, _msg, _thread
from tests.test_zip_meetings_sarvam import _notes_msg

TEAM = [f"{n}@evamfinance.com" for n in ("madhu", "divya", "ravi", "sneha", "kiran", "asha")]
GAMMA = Firm(id="e-gamma", name="Gamma Steel", legal_name="Gamma Steel Limited")


class TeamGoogle(FakeGoogle):
    """Every colleague's mailbox behind one Google: the access token says whose it is."""

    def __init__(self, boxes: dict[str, dict[str, dict[str, Any]]]) -> None:
        super().__init__("", {})
        self.boxes = boxes
        self.fetched: list[str] = []

    async def access_token(self, refresh_token: str) -> str:
        return "acc:" + refresh_token.removeprefix("r:")

    async def history(self, access, start_history_id, *, page_token=None):
        return set(self.boxes[access.removeprefix("acc:")]), "200", None

    async def thread(self, access, thread_id):
        await asyncio.sleep(0)
        return self.boxes[access.removeprefix("acc:")][thread_id]

    async def attachment(self, access: str, message_id: str, attachment_id: str) -> bytes:
        self.fetched.append(attachment_id)
        await asyncio.sleep(0.01)
        return PDF


class SlowExtractor(Extractor):
    """A model that takes its time, as the real one does: every other mailbox gets its
    turn while one conversation's note is being written."""

    def __init__(self) -> None:
        super().__init__("stub")
        self.asked: list[tuple[str, str | None, str]] = []

    async def note(self, t, company=None, *, meeting=False, only=""):
        self.asked.append((t.key, company, only))
        await asyncio.sleep(0.03)
        return stub_note(t)


def _desk(tmp_path, google, reg, ingest=None, **cfg) -> mailr.MailReader:
    store = MailStore(str(tmp_path / "mail.json"))
    reader = mailr.MailReader(store, google, SlowExtractor(), reg.firms_fn, reg.subject_fn,
                              reg.file_fn, reg.intel_fn,
                              mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS, **cfg),
                              ["EVAM"], add_domain=reg.add_domain, ingest=ingest)
    for email in google.boxes:
        store.put_mailbox("EVAM", email, {
            "email": email, "token": store.seal("r:" + email), "connected_at": time.time(),
            "since": None, "history_id": "100", "backfill": {"done": True}, "status": "connected",
            "error": None, "last_run": None, "last_ok": None,
            "counts": {"seen": 0, "filed": 0, "queued": 0, "skipped": {}, "errors": 0}})
    return reader


async def _everyone_reads(reader: mailr.MailReader, boxes) -> list[dict[str, Any]]:
    return list(await asyncio.gather(*[reader.run_mailbox("EVAM", e) for e in boxes]))


def _copies() -> dict[str, dict[str, dict[str, Any]]]:
    """One conversation as six mailboxes hold it: sent to Madhu, the others copied; Asha
    was copied in on the reply only, so her copy starts at the second message."""
    cc = ", ".join(TEAM[1:5])
    first = _msg("m1", "Ravi Shah <ravi@acmesolar.in>", TEAM[0], D0, "Term loan for the Jodhpur plant",
                 "We are looking at a term loan of Rs 25 crore for the Jodhpur plant.",
                 rfc="<first@acmesolar.in>", cc=cc)
    reply = _msg("m2", f"Madhu Goud <{TEAM[0]}>", "ravi@acmesolar.in", D0 + timedelta(hours=3),
                 "Re: Term loan for the Jodhpur plant", "Indicative terms by Friday.",
                 rfc="<reply@evamfinance.com>", cc=cc + ", " + TEAM[5],
                 extra_headers={"References": "<first@acmesolar.in>", "In-Reply-To": "<first@acmesolar.in>"})
    boxes = {e: {f"t-{i}": _thread(f"t-{i}", first, reply)} for i, e in enumerate(TEAM[:5])}
    boxes[TEAM[5]] = {"t-late": _thread("t-late", reply)}
    return boxes


@pytest.mark.asyncio
async def test_a_conversation_every_colleague_holds_is_filed_once_when_all_read_together(tmp_path):
    boxes, reg = _copies(), FakeRegister([ACME, BETA])
    reader = _desk(tmp_path, TeamGoogle(boxes), reg)
    stats = await _everyone_reads(reader, boxes)
    assert len(reg.filed) == 1, [k for k, _ in reg.filed]
    assert sum(s["filed"] for s in stats) == 1 and sum(s["errors"] for s in stats) == 0
    assert sum(s["skipped"].get("already filed", 0) for s in stats) == 5
    # and nothing more on the next pass, whoever reads first
    again = await _everyone_reads(reader, list(reversed(list(boxes))))
    assert len(reg.filed) == 1 and sum(s["filed"] for s in again) == 0


@pytest.mark.asyncio
async def test_an_attachment_every_colleague_received_is_one_document(tmp_path):
    sent = _att_msg("a1", "<fy25@acmesolar.in>", D0)
    boxes = {e: {f"t-{i}": _thread(f"t-{i}", {**sent, "id": f"a1-{i}"})} for i, e in enumerate(TEAM)}
    reg, ingest = FakeRegister([ACME]), FakeIngest()
    reader = _desk(tmp_path, TeamGoogle(boxes), reg, ingest)
    await _everyone_reads(reader, boxes)
    assert len(reg.filed) == 1
    assert len(ingest.bytes) == 1, "one document, whoever's copy it came from"
    assert len(ingest.calls) == 1, "the other five copies are not downloaded or handed in"
    await _everyone_reads(reader, boxes)
    assert len(ingest.calls) == 1 and len(reg.filed) == 1


@pytest.mark.asyncio
async def test_gemini_notes_sent_to_every_attendee_are_one_meeting(tmp_path):
    subject = "Notes: “Acme Solar <> Evam” Dec 3, 2026"
    boxes = {e: {f"n-{i}": _thread(f"n-{i}", _notes_msg(f"n{i}", e, subject))} for i, e in enumerate(TEAM)}
    reg = FakeRegister([ACME, BETA])
    reader = _desk(tmp_path, TeamGoogle(boxes), reg, FakeIngest())
    stats = await _everyone_reads(reader, boxes)
    assert len(reg.filed) == 1 and sum(int(s.get("meetings") or 0) for s in stats) == 1
    assert sum(s["skipped"].get("meeting already filed", 0) for s in stats) == 5


# --------------------------------------------------------------------------- #
# The gist of an internal meeting: it appears under the companies it names
# --------------------------------------------------------------------------- #
ONE = ("Invited Madhu Goud madhu@evamfinance.com Divya Rao divya@evamfinance.com\n\nSummary\n"
       "The team went over the Acme Solar term loan: the sanction letter is expected next week "
       "and the audited financials are still awaited.\n\nSuggested next steps\nMadhu to chase.")
SEVERAL = ("Invited Madhu Goud madhu@evamfinance.com\n\nSummary\nPipeline review. Acme Solar: "
           "sanction expected next week. Beta Power: refinancing on hold until March.\n")
NONE = "Invited Madhu Goud madhu@evamfinance.com\n\nSummary\nLeave plan and the office move.\n"


def _notes_box(mid: str, title: str, text: str) -> dict[str, dict[str, dict[str, Any]]]:
    return {e: {f"{mid}-{i}": _thread(f"{mid}-{i}", _notes_msg(f"{mid}{i}", e, f"Notes: {title}", text))}
            for i, e in enumerate(TEAM[:3])}


@pytest.mark.asyncio
async def test_notes_of_an_internal_meeting_appear_under_the_company_they_name(tmp_path):
    boxes, reg = _notes_box("one", "Monday catch-up", ONE), FakeRegister([ACME, BETA])
    reader = _desk(tmp_path, TeamGoogle(boxes), reg, FakeIngest())
    stats = await _everyone_reads(reader, boxes)
    [(_, row)] = reg.filed
    assert row["subject_id"] == "e-acme" and row["direction"] == "Internal"
    assert row["interaction_type"] == "Virtual Meeting / Video Call"
    assert row["meta"]["matched_on"] == "named in the meeting's notes: acme solar"
    assert row["meta"]["subject"] == "Monday catch-up"
    assert sum(s["filed"] for s in stats) == 1 and sum(s["queued"] for s in stats) == 0
    assert reader.extractor.asked[0][1:] == ("Acme Solar", "acme solar"), "the note keeps to the company"
    await _everyone_reads(reader, boxes)
    assert len(reg.filed) == 1


@pytest.mark.asyncio
async def test_a_pipeline_review_appears_under_each_company_it_names_once(tmp_path):
    boxes, reg = _notes_box("many", "Weekly pipeline review", SEVERAL), FakeRegister([ACME, BETA, GAMMA])
    reader = _desk(tmp_path, TeamGoogle(boxes), reg, FakeIngest())
    stats = await _everyone_reads(reader, boxes)
    assert sorted(row["subject_id"] for _, row in reg.filed) == ["e-acme", "e-beta"]
    assert len({k for k, _ in reg.filed}) == 2, "one entry per company, each with its own identity"
    assert all(row["direction"] == "Internal" for _, row in reg.filed)
    assert sum(int(s.get("meetings") or 0) for s in stats) == 1
    assert sum(s["skipped"].get("meeting already filed", 0) for s in stats) == 2
    await _everyone_reads(reader, boxes)
    assert len(reg.filed) == 2


@pytest.mark.asyncio
async def test_an_internal_meeting_that_names_no_company_is_still_left_out(tmp_path):
    boxes, reg = _notes_box("none", "Team sync", NONE), FakeRegister([ACME, BETA])
    reader = _desk(tmp_path, TeamGoogle(boxes), reg, FakeIngest())
    stats = await _everyone_reads(reader, boxes)
    assert reg.filed == [] and sum(s["queued"] for s in stats) == 0
    assert sum(s["skipped"].get("internal meeting notes", 0) for s in stats) == 3


@pytest.mark.asyncio
async def test_a_company_named_deep_in_long_notes_is_still_found(tmp_path):
    long = NONE + ("The office move was discussed at length. " * 400) + "\nAcme Solar: term sheet signed.\n" \
        + ("More about the office move. " * 400)
    boxes, reg = _notes_box("long", "Team sync", long), FakeRegister([ACME, BETA])
    reader = _desk(tmp_path, TeamGoogle(boxes), reg, FakeIngest())
    await _everyone_reads(reader, boxes)
    assert [row["subject_id"] for _, row in reg.filed] == ["e-acme"]


@pytest.mark.asyncio
async def test_the_desk_can_keep_internal_meetings_out_and_a_long_list_waits_for_a_person(tmp_path):
    boxes, reg = _notes_box("off", "Monday catch-up", ONE), FakeRegister([ACME, BETA])
    reader = _desk(tmp_path, TeamGoogle(boxes), reg, FakeIngest(), internal_meetings=False)
    stats = await _everyone_reads(reader, boxes)
    assert reg.filed == [] and sum(s["skipped"].get("internal meeting notes", 0) for s in stats) == 3

    firms = [Firm(id=f"e-{i}", name=f"Client{i:02d} Energy", legal_name=f"Client{i:02d} Energy Limited")
             for i in range(9)]
    roll = "Invited Madhu Goud madhu@evamfinance.com\n\nSummary\n" + " ".join(
        f"{f.name}: no change." for f in firms)
    boxes, reg = _notes_box("roll", "Client roll call", roll), FakeRegister(firms)
    reader = _desk(tmp_path / "b", TeamGoogle(boxes), reg, FakeIngest())
    stats = await _everyone_reads(reader, boxes)
    assert reg.filed == [], "a list of every client is not nine meetings"
    assert len(reader.store.queue("EVAM")) == 1 and sum(s["queued"] for s in stats) == 1


# --------------------------------------------------------------------------- #
# Drive: the same shared customer folders in every colleague's Drive
# --------------------------------------------------------------------------- #
class TeamDrive(FakeDrive):
    async def content(self, access, item):
        await asyncio.sleep(0.01)
        return await super().content(access, item)


@pytest.mark.asyncio
async def test_a_shared_folder_everyone_connected_is_filed_once_when_all_read_together(tmp_path):
    drive, ingest = TeamDrive("shared"), FakeIngest()
    drive.items, drive.kids, drive.bytes = (lambda d: (d.items, d.kids, d.bytes))(_tree("shared"))
    store = MailStore(str(tmp_path / "mail.json"))
    reg = FakeRegister([Firm(id="e-acme", name="Acme Solar"), GAMMA])
    readers = driver.DriveReader(store, DriveGoogle("", {}), drive, reg.firms_fn, ingest,
                                 driver.DriveConfig(), ["EVAM"])
    for e in TEAM:
        readers.google.code_profile = drive.owner = e
        await readers.connect("EVAM", e, "code-" + e, "https://drive.google.com/drive/folders/ROOT1234567")
    stats = await asyncio.gather(*[readers.run_drive("EVAM", e) for e in TEAM])
    assert sum(s["errors"] for s in stats) == 0
    assert len(ingest.bytes) == 3, "Acme's two files and Gamma's one, each one document"
    assert len(ingest.calls) == 3, "nobody else's copy is downloaded or handed in"
    assert sorted(drive.downloads) == ["x-fy25", "x-g1", "x-note"]
    again = await asyncio.gather(*[readers.run_drive("EVAM", e) for e in TEAM])
    assert len(ingest.calls) == 3 and sum(s["files"] for s in again) == 0


# --------------------------------------------------------------------------- #
# End to end, with the real Register
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_an_internal_meeting_lands_once_on_each_named_companys_timeline(pulse, register_direct):
    """Four colleagues were in the desk's own review; Gemini sent each their notes. All
    four mailboxes are read at the same moment, then again: each company the notes name
    has the meeting on its timeline once."""
    import uuid

    code = uuid.uuid4().hex[:6].upper()
    names = [f"Zenmeet{code} Alloys", f"Quormeet{code} Polymers"]
    ents = [(await register_direct.post("/v1/entities", json={
        "code": f"MT{i}{code}", "legal_name": f"{n} Private Limited", "display_name": n})).json()
        for i, n in enumerate(names)]
    text = (f"Invited Madhu Goud madhu@evamfinance.com\n\nSummary\n{names[0]}: the sanction is "
            f"expected next week.\n{names[1]}: on hold until the audited financials arrive.\n")
    people = TEAM[:4]
    boxes = {e: {f"rv-{i}": _thread(f"rv-{i}", _notes_msg(
        f"rv{code}{i}", e, f"Notes: Desk review {code} Dec 3, 2026", text))} for i, e in enumerate(people)}
    reader: mailr.MailReader = pulse._transport.app.state.mail_reader  # noqa: SLF001 - the app's own reader
    was = reader.google
    reader.google = TeamGoogle(boxes)
    try:
        for e in people:
            reader.store.put_mailbox("EVAM", e, {
                "email": e, "token": reader.store.seal("r:" + e), "connected_at": time.time(),
                "since": None, "history_id": "100", "backfill": {"done": True}, "status": "connected",
                "error": None, "last_run": None, "last_ok": None,
                "counts": {"seen": 0, "filed": 0, "queued": 0, "skipped": {}, "errors": 0}})
        for _ in range(2):
            stats = await asyncio.gather(*[reader.run_mailbox("EVAM", e) for e in people])
            assert sum(s["errors"] for s in stats) == 0, stats
        for ent in ents:
            rows = (await register_direct.get("/v1/interactions", params={"entity_id": ent["id"]})).json()
            items = rows.get("items") if isinstance(rows, dict) else rows
            assert len(items) == 1, [i["summary"] for i in items]
            assert items[0]["interaction_type"] == "Virtual Meeting / Video Call"
            assert items[0]["direction"] == "Internal" and items[0]["source"] == "Email"
            assert items[0]["occurred_at"].startswith("2026-12-03"), "the meeting's own day"
    finally:
        for e in people:
            reader.disconnect("EVAM", e)
        reader.google = was


@pytest.mark.asyncio
async def test_a_shared_folder_nobody_can_name_waits_for_everyone_who_shows_it(tmp_path):
    drive, ingest = TeamDrive("shared"), FakeIngest()
    drive.items, drive.kids, drive.bytes = (lambda d: (d.items, d.kids, d.bytes))(_tree("shared"))
    store = MailStore(str(tmp_path / "mail.json"))
    reg = FakeRegister([Firm(id="e-acme", name="Acme Solar")])      # Gamma Steel is not in PRISM
    dr = driver.DriveReader(store, DriveGoogle("", {}), drive, reg.firms_fn, ingest,
                            driver.DriveConfig(), ["EVAM"])
    three = TEAM[:3]
    for e in three:
        dr.google.code_profile = drive.owner = e
        await dr.connect("EVAM", e, "code-" + e, "https://drive.google.com/drive/folders/ROOT1234567")
    await asyncio.gather(*[dr.run_drive("EVAM", e) for e in three])

    def waiting(owner: str | None = None) -> list[dict[str, Any]]:
        return [e for e in dr.queue("EVAM", owner=owner) if e["kind"] == "folder"]

    assert [e["name"] for e in waiting()] == ["Gamma Steel"], "one waiting folder, not one per person"
    for e in three:
        assert [x["name"] for x in waiting(e)] == ["Gamma Steel"]
        assert dr.status("EVAM", e)["waiting"] == len(dr.queue("EVAM", owner=e))
    # whoever connected first leaves: the folder still waits, for the other two
    first = waiting()[0]["owner"]
    dr.disconnect("EVAM", first)
    rest = [e for e in three if e != first]
    assert [len(waiting(e)) for e in rest] == [1, 1] and waiting(first) == []
    assert waiting()[0]["owner"] in rest
    # one of them says whose it is: it is mapped for everyone, and filed once
    reg.firms.append(GAMMA)
    await dr.map_folder("EVAM", "F-gamma", "e-gamma", by=rest[1])
    await asyncio.gather(*[dr.run_drive("EVAM", e) for e in rest])
    assert waiting() == [] and len(ingest.bytes) == 3 and len(ingest.calls) == 3
