"""Release 442: a desk of thirty-two, all connected. Evam has about twenty people and is
growing; every one of them connects a mailbox and the shared Drive. Whatever number of
mailboxes hold a conversation and whatever number of Drives show a folder: each
conversation is filed once, each file is one document, each thing that needs a person
waits once — and one person's broken connection never stops the others being read."""

from __future__ import annotations

import asyncio
import random
import time
from datetime import timedelta
from typing import Any

import pytest

from app.drive import reader as driver
from app.mail.google import GoogleError, TokenDeadError
from app.mail.match import Firm
from app.mail.store import MailStore
from tests.test_document_readers import FOLDER, PDF, DriveGoogle, FakeIngest, _att_msg
from tests.test_mailbox import ACME, BETA, D0, FakeRegister, _msg, _thread
from tests.test_whole_team import TeamDrive, TeamGoogle, _desk, _everyone_reads

PEOPLE = [f"person{n:02d}@evamfinance.com" for n in range(32)]


class BusyGoogle(TeamGoogle):
    """Each conversation's attachment is its own file (its bytes say which)."""

    now = most = 0

    async def attachment(self, access: str, message_id: str, attachment_id: str) -> bytes:
        self.fetched.append(attachment_id)
        self.now += 1
        self.most = max(self.most, self.now)
        await asyncio.sleep(0.005)
        self.now -= 1
        return PDF + attachment_id.split("-")[1].encode()


class CountingDrive(TeamDrive):
    now = most = 0

    async def content(self, access, item):
        self.now += 1
        self.most = max(self.most, self.now)
        try:
            return await super().content(access, item)
        finally:
            self.now -= 1


def _a_busy_week(rng: random.Random) -> tuple[dict[str, dict[str, dict[str, Any]]], dict[str, int]]:
    """Ten customer conversations (four with a paper attached) and three from companies
    PRISM does not know, each held by a different handful of the thirty-two."""
    boxes: dict[str, dict[str, dict[str, Any]]] = {e: {} for e in PEOPLE}
    said = {"customer": 0, "with_paper": 0, "unknown": 0}
    sizes = [32, 20, 11, 8, 6, 5, 4, 3, 2, 1]
    for c, size in enumerate(sizes):
        holders = rng.sample(PEOPLE, size)
        sender = "Ravi Shah <ravi@acmesolar.in>" if c % 2 == 0 else "Meera Iyer <meera@betapower.in>"
        when = D0 + timedelta(hours=c)
        said["customer"] += 1
        for i, e in enumerate(holders):
            if c < 4:                                   # a paper attached
                m = {**_att_msg(f"a{c}", f"<paper{c}@acmesolar.in>", when), "id": f"a{c}-{i}"}
            else:
                m = _msg(f"c{c}-{i}", sender, holders[0], when, f"Facility discussion {c}",
                         f"Point {c}: we would like to take the term loan discussion forward.",
                         rfc=f"<conv{c}@customer.in>", cc=", ".join(holders[1:]))
            boxes[e][f"t-c{c}-{i}"] = _thread(f"t-c{c}-{i}", m)
        said["with_paper"] += 1 if c < 4 else 0
    for u in range(3):
        holders = rng.sample(PEOPLE, 5)
        said["unknown"] += 1
        for i, e in enumerate(holders):
            m = _msg(f"u{u}-{i}", f"Anil Verma <anil@zenithforge{u}.in>", holders[0],
                     D0 + timedelta(days=1, hours=u), f"Working capital requirement {u}",
                     "We need a working capital line of Rs 12 crore.",
                     rfc=f"<unknown{u}@zenithforge{u}.in>", cc=", ".join(holders[1:]))
            boxes[e][f"t-u{u}-{i}"] = _thread(f"t-u{u}-{i}", m)
    return boxes, said


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_thirty_two_mailboxes_read_together_file_each_thing_once(tmp_path, seed):
    boxes, said = _a_busy_week(random.Random(seed))  # noqa: S311 - a repeatable shuffle
    beta = Firm(id=BETA.id, name=BETA.name, legal_name=BETA.legal_name, aliases=BETA.aliases,
                domains=["betapower.in"])
    reg, ingest = FakeRegister([ACME, beta]), FakeIngest()
    reader = _desk(tmp_path, BusyGoogle(boxes), reg, ingest)
    stats = await _everyone_reads(reader, boxes)
    assert sum(s["errors"] for s in stats) == 0, [s for s in stats if s["errors"]]
    assert len(reg.filed) == said["customer"], "each customer conversation is one entry"
    assert len(ingest.bytes) == said["with_paper"], "each attached paper is one document"
    assert len(ingest.calls) == said["with_paper"], "nobody else's copy is handed in"
    waiting = reader.queue("EVAM")
    assert len(waiting) == said["unknown"], "a conversation nobody can place waits ONCE"
    assert len({w["mailbox"] for w in waiting}) <= said["unknown"]
    # the next round, in another order: nothing is filed or queued again
    order = list(boxes)
    random.Random(seed + 100).shuffle(order)  # noqa: S311
    again = await _everyone_reads(reader, order)
    assert sum(s["filed"] + s["queued"] + s["errors"] for s in again) == 0
    assert len(reg.filed) == said["customer"] and len(ingest.calls) == said["with_paper"]
    assert len(reader.queue("EVAM")) == said["unknown"]


class FlakyGoogle(BusyGoogle):
    """Two of the thirty-two are in trouble: one's permission was withdrawn, the other's
    Gmail answers with an error."""

    async def access_token(self, refresh_token: str) -> str:
        if refresh_token == "r:" + PEOPLE[3]:
            raise TokenDeadError("invalid_grant")
        return await super().access_token(refresh_token)

    async def history(self, access, start_history_id, *, page_token=None):
        if access == "acc:" + PEOPLE[7]:
            raise GoogleError("backend error")
        return await super().history(access, start_history_id, page_token=page_token)


@pytest.mark.asyncio
async def test_one_persons_broken_connection_never_stops_the_hourly_round(tmp_path):
    boxes = {e: {} for e in PEOPLE}
    for i, e in enumerate(PEOPLE):                     # everyone has one conversation of their own
        boxes[e][f"t-own-{i}"] = _thread(f"t-own-{i}", _msg(
            f"o{i}", "Ravi Shah <ravi@acmesolar.in>", e, D0 + timedelta(minutes=i), f"Query {i}",
            f"Query number {i} on the facility documents.", rfc=f"<own{i}@acmesolar.in>"))
    reg = FakeRegister([ACME])
    reader = _desk(tmp_path, FlakyGoogle(boxes), reg)
    loop = asyncio.create_task(reader.loop(tick_seconds=0.01))
    for _ in range(400):                               # the round goes one mailbox at a time
        await asyncio.sleep(0.02)
        if len(reg.filed) >= len(PEOPLE) - 2:
            break
    loop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await loop
    assert len(reg.filed) == len(PEOPLE) - 2, "everyone but the two in trouble was read"
    boxes_now = reader.store.mailboxes("EVAM")
    assert boxes_now[PEOPLE[3]]["status"] == "reconnect"
    assert "reconnect" in (boxes_now[PEOPLE[3]]["error"] or "").lower()
    assert boxes_now[PEOPLE[7]]["error"], "the other one says what went wrong"
    assert all(not boxes_now[e].get("error") for e in PEOPLE if e not in (PEOPLE[3], PEOPLE[7]))


def _shared_drive(companies: int, files: int) -> CountingDrive:
    d = CountingDrive("shared")
    d.add(None, "ROOT1234567", "Progressed Deals", FOLDER)
    for c in range(companies):
        d.add("ROOT1234567", f"F-{c}", f"Company{c:02d} Industries", FOLDER)
        d.add(f"F-{c}", f"F-{c}-fin", "Financials", FOLDER)
        for f in range(files):
            d.add(f"F-{c}-fin" if f % 2 else f"F-{c}", f"x-{c}-{f}", f"Paper {f}.pdf",
                  data=f"%PDF company {c} paper {f}".encode())
    d.add("ROOT1234567", "F-unknown", "Zenith Forge", FOLDER)
    d.add("F-unknown", "x-unknown", "Sanction.pdf", data=b"%PDF zenith")
    return d


@pytest.mark.asyncio
async def test_thirty_two_drives_showing_the_same_shared_folders_file_each_file_once(tmp_path):
    companies, files = 12, 6
    drive, ingest = _shared_drive(companies, files), FakeIngest()
    store = MailStore(str(tmp_path / "mail.json"))
    reg = FakeRegister([Firm(id=f"e-{c}", name=f"Company{c:02d} Industries") for c in range(companies)])
    dr = driver.DriveReader(store, DriveGoogle("", {}), drive, reg.firms_fn, ingest,
                            driver.DriveConfig(), ["EVAM"])
    for e in PEOPLE:
        dr.google.code_profile = drive.owner = e
        await dr.connect("EVAM", e, "code-" + e, "https://drive.google.com/drive/folders/ROOT1234567")
    started = time.monotonic()
    stats = await asyncio.gather(*[dr.run_drive("EVAM", e) for e in PEOPLE])
    assert sum(s["errors"] for s in stats) == 0
    assert len(ingest.bytes) == companies * files, "each file is one document"
    assert len(ingest.calls) == companies * files, "no copy is handed in twice"
    assert len(drive.downloads) == companies * files, "no file is downloaded twice"
    assert drive.most == 1, "everyone waits their turn for the same file: one at a time"
    folders = [e for e in dr.queue("EVAM") if e["kind"] == "folder"]
    assert [e["name"] for e in folders] == ["Zenith Forge"], "the unknown folder waits once"
    for e in (PEOPLE[0], PEOPLE[15], PEOPLE[31]):
        assert [x["name"] for x in dr.queue("EVAM", owner=e) if x["kind"] == "folder"] == ["Zenith Forge"]
    again = await asyncio.gather(*[dr.run_drive("EVAM", e) for e in reversed(PEOPLE)])
    assert sum(s["files"] for s in again) == 0 and len(ingest.calls) == companies * files
    assert time.monotonic() - started < 60


@pytest.mark.asyncio
async def test_a_desk_full_of_attachments_is_fetched_a_few_at_a_time(tmp_path):
    """Thirty-two people, each with a paper of their own from the customer: all are
    filed, a few at a time — never thirty-two files in memory together."""
    boxes = {e: {f"t-{i}": _thread(f"t-{i}", {
        **_att_msg(f"p{i}", f"<own-paper{i}@acmesolar.in>", D0 + timedelta(minutes=i)), "id": f"p{i}-0"})}
        for i, e in enumerate(PEOPLE)}
    reg, ingest, google = FakeRegister([ACME]), FakeIngest(), BusyGoogle(boxes)
    reader = _desk(tmp_path, google, reg, ingest)
    stats = await _everyone_reads(reader, boxes)
    assert sum(s["errors"] for s in stats) == 0
    assert len(ingest.bytes) == len(PEOPLE) and len(reg.filed) == len(PEOPLE)
    assert 1 <= google.most <= 4, f"at most four attachments in hand at once, not {google.most}"


@pytest.mark.asyncio
@pytest.mark.parametrize("at_once", [4, 2])
async def test_drives_with_folders_of_their_own_are_read_a_few_files_at_a_time(tmp_path, at_once):
    """Each of the thirty-two chose a folder of their own customers (nothing shared, so
    nobody waits for anybody's turn): every file is filed, and no more than the set
    number are downloaded and handed in at the same moment."""
    drive, ingest = CountingDrive("shared"), FakeIngest()
    for i in range(len(PEOPLE)):
        drive.add(None, f"ROOT{i:07d}", f"Clients of person {i}", FOLDER)
        drive.add(f"ROOT{i:07d}", f"F-{i}", f"Company{i:02d} Industries", FOLDER)
        for f in range(3):
            drive.add(f"F-{i}", f"x-{i}-{f}", f"Paper {f}.pdf", data=f"%PDF company {i} paper {f}".encode())
    reg = FakeRegister([Firm(id=f"e-{i}", name=f"Company{i:02d} Industries") for i in range(len(PEOPLE))])
    dr = driver.DriveReader(MailStore(str(tmp_path / "mail.json")), DriveGoogle("", {}), drive,
                            reg.firms_fn, ingest, driver.DriveConfig(files_at_once=at_once), ["EVAM"])
    for i, e in enumerate(PEOPLE):
        dr.google.code_profile = drive.owner = e
        await dr.connect("EVAM", e, "code-" + e, f"https://drive.google.com/drive/folders/ROOT{i:07d}")
    stats = await asyncio.gather(*[dr.run_drive("EVAM", e) for e in PEOPLE])
    assert sum(s["errors"] for s in stats) == 0
    assert len(ingest.bytes) == 3 * len(PEOPLE)
    assert drive.most == at_once, f"{drive.most} files in hand at once, not {at_once}"


# --------------------------------------------------------------------------- #
# Reviews: a conversation nobody could place waits for EVERYONE who holds it
# --------------------------------------------------------------------------- #
def _an_unplaced_conversation(holders: list[str]) -> dict[str, dict[str, dict[str, Any]]]:
    boxes: dict[str, dict[str, dict[str, Any]]] = {e: {} for e in PEOPLE}
    for i, e in enumerate(holders):
        boxes[e][f"t-{i}"] = _thread(f"t-{i}", _msg(
            f"z-{i}", "Anil Verma <anil@zenithforge.in>", holders[0], D0, "Working capital requirement",
            "We need a working capital line of Rs 12 crore for Zenith Forge.",
            rfc="<wc@zenithforge.in>", cc=", ".join(holders[1:])))
    return boxes


@pytest.mark.asyncio
async def test_a_waiting_conversation_is_in_the_queue_of_everyone_who_holds_it(tmp_path):
    five = PEOPLE[10:15]
    boxes, reg = _an_unplaced_conversation(five), FakeRegister([ACME])
    reader = _desk(tmp_path, TeamGoogle(boxes), reg)
    await _everyone_reads(reader, boxes)
    assert len(reader.queue("EVAM")) == 1, "it waits once"
    for e in five:
        assert [q["subject"] for q in reader.queue("EVAM", mailbox=e)] == ["Working capital requirement"]
    assert reader.queue("EVAM", mailbox=PEOPLE[0]) == [], "not shown to someone who never got it"
    shown = reader.queue("EVAM")[0]
    assert shown["holders"] == sorted(five) and "text" not in shown


@pytest.mark.asyncio
async def test_it_can_still_be_placed_after_the_colleague_whose_pass_queued_it_has_left(tmp_path):
    five = PEOPLE[10:15]
    boxes, reg = _an_unplaced_conversation(five), FakeRegister([ACME])
    reader = _desk(tmp_path, TeamGoogle(boxes), reg)
    await _everyone_reads(reader, boxes)
    entry = reader.queue("EVAM")[0]
    first = entry["mailbox"]
    reader.disconnect("EVAM", first)                     # they left the firm
    rest = [e for e in five if e != first]
    assert all(len(reader.queue("EVAM", mailbox=e)) == 1 for e in rest), "it still waits for the others"
    zenith = Firm(id="e-zenith", name="Zenith Forge")
    reg.firms.append(zenith)
    await reader.attach("EVAM", entry["key"], "e-zenith", by=rest[2])
    assert len(reg.filed) == 1 and reader.queue("EVAM") == []
    # nobody's next pass files or queues it again
    again = await _everyone_reads(reader, {e: boxes[e] for e in PEOPLE if e != first})
    assert len(reg.filed) == 1 and sum(s["filed"] + s["queued"] for s in again) == 0


@pytest.mark.asyncio
async def test_an_overseer_places_it_through_any_mailbox_that_can_still_be_opened(tmp_path):
    five = PEOPLE[10:15]
    boxes, reg = _an_unplaced_conversation(five), FakeRegister([ACME])

    class OneGone(TeamGoogle):
        gone = ""

        async def access_token(self, refresh_token: str) -> str:
            if refresh_token == "r:" + self.gone:
                raise TokenDeadError("invalid_grant")
            return await super().access_token(refresh_token)

    google = OneGone(boxes)
    reader = _desk(tmp_path, google, reg)
    await _everyone_reads(reader, boxes)
    entry = reader.queue("EVAM")[0]
    google.gone = entry["mailbox"]                       # their permission was withdrawn since
    reg.firms.append(Firm(id="e-zenith", name="Zenith Forge"))
    await reader.attach("EVAM", entry["key"], "e-zenith", by="head@evamfinance.com")
    assert len(reg.filed) == 1 and reader.queue("EVAM") == []


@pytest.mark.asyncio
async def test_a_conversation_queued_before_this_release_still_works_as_it_did(tmp_path):
    """An entry from 441 names one mailbox and no holders: its owner sees it and places
    it; a colleague who holds a copy joins it on their next pass."""
    two = PEOPLE[10:12]
    boxes, reg = _an_unplaced_conversation(two), FakeRegister([ACME])
    reader = _desk(tmp_path, TeamGoogle(boxes), reg)
    await reader.run_mailbox("EVAM", two[0])
    reader.store.queue("EVAM")[reader.queue("EVAM")[0]["key"]].pop("holders")     # as 441 stored it
    assert len(reader.queue("EVAM", mailbox=two[0])) == 1 and reader.queue("EVAM", mailbox=two[1]) == []
    await reader.run_mailbox("EVAM", two[1])
    assert len(reader.queue("EVAM", mailbox=two[1])) == 1 and len(reader.queue("EVAM")) == 1
    reg.firms.append(Firm(id="e-zenith", name="Zenith Forge"))
    await reader.attach("EVAM", reader.queue("EVAM")[0]["key"], "e-zenith", by=two[0])
    assert len(reg.filed) == 1


@pytest.mark.asyncio
async def test_the_review_routes_let_any_holder_act_and_nobody_else(pulse):
    five = PEOPLE[10:15]
    boxes = _an_unplaced_conversation(five)
    reader = pulse._transport.app.state.mail_reader  # noqa: SLF001 - the app the fixture built
    reader.google = TeamGoogle(boxes)
    for e in five:
        reader.store.put_mailbox("EVAM", e, {
            "email": e, "token": reader.store.seal("r:" + e), "connected_at": time.time(),
            "since": None, "history_id": "100", "backfill": {"done": True}, "status": "connected",
            "error": None, "last_run": None, "last_ok": None,
            "counts": {"seen": 0, "filed": 0, "queued": 0, "skipped": {}, "errors": 0}})
    await asyncio.gather(*[reader.run_mailbox("EVAM", e) for e in five])
    try:
        hdr = {"X-Tenant": "EVAM"}
        got = await pulse.get("/v1/mail/queue", headers={**hdr, "X-User-Email": five[3]})
        mine = [q for q in got.json()["items"] if q["subject"] == "Working capital requirement"]
        assert len(mine) == 1, "a colleague who was only copied sees it too"
        key = mine[0]["key"]
        r = await pulse.post("/v1/mail/queue/ignore", json={"key": key},
                             headers={**hdr, "X-User-Email": PEOPLE[0]})
        assert r.status_code == 403, "someone who never received it cannot drop it"
        r = await pulse.post("/v1/mail/queue/ignore", json={"key": key},
                             headers={**hdr, "X-User-Email": five[3]})
        assert r.status_code == 200 and r.json()["ignored"] is True
    finally:
        for e in five:
            reader.store.drop_mailbox("EVAM", e)
        reader.store.queue("EVAM").clear()
