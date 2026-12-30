"""Release 383: the review list holds only what needs a person. Lenders' mail naming no
client and one-line notes wait under "Probably not needed"; what was left out is listed
for 30 days and can be sent back; what was filed is listed for spot-checks; the team's
own Drive filings do not wait for review; nothing is doubled when more people connect;
the firm-wide reading schedule."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

import pytest

from app import reading_schedule as rs
from app.drive import reader as driver
from app.mail import reader as mailr
from app.mail.match import Firm
from app.mail.store import MailStore
from tests.test_document_readers import ACME, FakeIngest, _tree
from tests.test_mailbox import D0, INTERNAL, LABELS, FakeGoogle, FakeRegister, _connected, _msg, _thread

INFRAMAT = Firm(id="e-inf", name="Inframat Alloys Private Limited",
                legal_name="Inframat Alloys Private Limited")


def _reader(tmp_path, threads: dict[str, Any], *, store=None, mailbox="prateek@evamfinance.com"):
    google = FakeGoogle(mailbox, threads)
    reg = FakeRegister([INFRAMAT, ACME])
    store = store or MailStore(str(tmp_path / "mail.json"))
    cfg = mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS,
                           service_domains={"questoffices.com"}, lender_domains={"orixindia.com"})
    reader = mailr.MailReader(store, google, mailr.Extractor("stub"), reg.firms_fn, reg.subject_fn,
                              reg.file_fn, reg.intel_fn, cfg, ["EVAM"], add_domain=reg.add_domain)
    _connected(reader, mailbox)
    return reader, reg


LONG = ("We reviewed the proposal and would like to discuss the structure, the security package "
        "and the timelines for the working capital line. Please share the latest audited numbers, "
        "the stock statements for the last six months and the projections, so our credit team "
        "can complete the assessment before the committee meets next week.")

THREADS = {
    "lend": _thread("lend", _msg("l1", "Vivin <vivin@orixindia.com>", "prateek@evamfinance.com", D0,
                                 "Credit queries", LONG)),
    "short": _thread("short", _msg("s1", "Zed <z@zedcorp.in>", "prateek@evamfinance.com", D0,
                                   "Quick one", "Can we speak tomorrow at 11?")),
    "real": _thread("real", _msg("r1", "Ravi <ravi@newclient.in>", "prateek@evamfinance.com", D0,
                                 "Working capital proposal", LONG)),
    "svc": _thread("svc", _msg("v1", "Quest <events.blr@questoffices.com>", "prateek@evamfinance.com", D0,
                               "Tea Wednesdays", "Join us for tea in the lounge at 4pm today.")),
    "otp": _thread("otp", _msg("o1", "TU <cibil@tucibil.in>", "prateek@evamfinance.com", D0,
                               "Your One Time Password", "Your one time password is 123456.")),
    "inf": _thread("inf", _msg("i1", "Accounts <accounts@inframat.in>", "prateek@evamfinance.com", D0,
                               "Stock Statement", LONG)),
}


@pytest.mark.asyncio
async def test_only_genuine_mail_is_needs_you_and_the_rest_is_listed(tmp_path):
    reader, reg = _reader(tmp_path, THREADS)
    reader.google.added = list(THREADS)
    stats = await reader.run_mailbox("EVAM", "prateek@evamfinance.com")
    q = {e["subject"]: e for e in reader.queue("EVAM")}
    assert q["Working capital proposal"]["priority"] == "normal"
    assert q["Credit queries"]["priority"] == "low" and "lender" in q["Credit queries"]["why_low"]
    assert q["Quick one"]["priority"] == "low"
    assert stats["filed"] == 1
    # left out: listed with reason, subject and sender — once
    lo = {e["subject"]: e for e in reader.left_out_list("EVAM")}
    assert lo["Tea Wednesdays"]["reason"] == "service provider"
    assert lo["Your One Time Password"]["reason"] == "service or marketing mail"
    assert "text" not in lo["Tea Wednesdays"]
    assert lo["Tea Wednesdays"]["mailboxes"] == ["prateek@evamfinance.com"]
    # filed by PRISM: listed for a spot-check, with why
    [f] = reader.filed_list("EVAM")
    assert f["entity_name"].startswith("Inframat") and f["subject"] == "Stock Statement"
    assert f["matched_on"].startswith("domain looks like")


@pytest.mark.asyncio
async def test_a_left_out_conversation_that_matters_goes_to_needs_you(tmp_path):
    reader, _ = _reader(tmp_path, THREADS)
    reader.google.added = ["svc"]
    await reader.run_mailbox("EVAM", "prateek@evamfinance.com")
    [lo] = reader.left_out_list("EVAM")
    q = await reader.rescue("EVAM", lo["key"], by="prateek@evamfinance.com")
    assert q["priority"] == "normal" and q["rescued_by"] == "prateek@evamfinance.com"
    assert reader.left_out_list("EVAM") == [] and len(reader.queue("EVAM")) == 1
    # read again later: it stays in the queue, not back in Left out
    reader.store.mailbox("EVAM", "prateek@evamfinance.com")["retry"] = {"svc": 0}
    await reader.run_mailbox("EVAM", "prateek@evamfinance.com")
    assert reader.left_out_list("EVAM") == []


@pytest.mark.asyncio
async def test_marking_a_lender_moves_its_waiting_mail_to_probably_not_needed(tmp_path):
    threads = {"x": _thread("x", _msg("x1", "A <a@ckersfinance.in>", "prateek@evamfinance.com", D0,
                                      "Syndication cases", LONG))}
    reader, _ = _reader(tmp_path, threads)
    reader.google.added = ["x"]
    await reader.run_mailbox("EVAM", "prateek@evamfinance.com")
    assert reader.queue("EVAM")[0]["priority"] == "normal"
    assert reader.mark_lender("EVAM", "@CKersFinance.in", by="prateek@evamfinance.com") == 1
    assert reader.queue("EVAM")[0]["priority"] == "low"


@pytest.mark.asyncio
async def test_nothing_is_doubled_when_a_second_person_connects(tmp_path):
    """The same conversations in Prateek's and Divya's mailboxes: one queue entry, one
    Left out row (naming both mailboxes), one filing, one Filed row."""
    store = MailStore(str(tmp_path / "mail.json"))
    r1, reg1 = _reader(tmp_path, THREADS, store=store)
    r1.google.added = list(THREADS)
    await r1.run_mailbox("EVAM", "prateek@evamfinance.com")
    before_q, before_lo = len(r1.queue("EVAM")), len(r1.left_out_list("EVAM"))
    # Divya's copies: other Gmail ids, the same Message-IDs
    copies = {f"d-{k}": {**t, "id": f"d-{k}",
                         "messages": [{**m, "id": "d-" + m["id"]} for m in t["messages"]]}
              for k, t in THREADS.items()}
    r2, reg2 = _reader(tmp_path, copies, store=store, mailbox="divya@evamfinance.com")
    r2.google.added = list(copies)
    stats = await r2.run_mailbox("EVAM", "divya@evamfinance.com")
    assert stats["filed"] == 0 and stats["queued"] == 0
    assert len(r2.queue("EVAM")) == before_q and len(r2.left_out_list("EVAM")) == before_lo
    assert reg2.filed == [] and len(reg1.filed) == 1
    assert len(r2.filed_list("EVAM")) == 1
    assert {"prateek@evamfinance.com", "divya@evamfinance.com"} <= set(
        next(e for e in r2.left_out_list("EVAM") if e["subject"] == "Tea Wednesdays")["mailboxes"])


@pytest.mark.asyncio
async def test_the_teams_drive_filings_are_marked_on_file_without_review(tmp_path):
    drive, ingest = _tree("ravi@evamfinance.com"), FakeIngest()
    store = MailStore(str(tmp_path / "mail.json"))
    reg = FakeRegister([ACME])
    from tests.test_document_readers import DriveGoogle
    dr = driver.DriveReader(store, DriveGoogle(drive.owner, {}), drive, reg.firms_fn, ingest,
                            driver.DriveConfig(), ["EVAM"])
    await dr.connect("EVAM", drive.owner, "c", "https://drive.google.com/drive/folders/ROOT1234567")
    await dr.run_drive("EVAM", drive.owner)
    assert ingest.calls and all(c["meta"]["team_folder"] is True for c in ingest.calls)
    # release 425: whether one of the team's FOLDERS said where the file belongs (it then
    # stands over a place PRISM worked out from a copy that came by mail first)
    from app.docs.classify import folders_say
    for c in ingest.calls:
        under = [s for s in str(c["meta"]["path"]).split("/")[2:] if s]
        assert c["meta"]["folder_placed"] is folders_say(under), c["meta"]["path"]
    # a second person whose Drive holds the same shared folder: nothing new is filed
    dr2 = driver.DriveReader(store, DriveGoogle("divya@evamfinance.com", {}), drive, reg.firms_fn, ingest,
                             driver.DriveConfig(), ["EVAM"])
    drive.owner = "divya@evamfinance.com"
    await dr2.connect("EVAM", "divya@evamfinance.com", "c2", "https://drive.google.com/drive/folders/ROOT1234567")
    n = len(ingest.calls)
    waiting = len(store.tenant("EVAM").get("drive_queue", {}))
    s2 = await dr2.run_drive("EVAM", "divya@evamfinance.com")
    assert len(ingest.calls) == n and s2["documents"].get("seen", 0) >= 1
    assert len(store.tenant("EVAM").get("drive_queue", {})) == waiting, \
        "a waiting folder is one item, not one per person"


# --------------------------------------------------------------------------- #
# The firm-wide reading schedule
# --------------------------------------------------------------------------- #
IST = 5.5 * 3600


def _at(y, mo, d, h, mi) -> float:
    return datetime(y, mo, d, h, mi, tzinfo=UTC).timestamp() - IST


def test_every_n_hours_and_daily_at_set_times():
    done = {"backfill": {"done": True}}
    s4 = rs.clean({"mode": "every", "hours": 4})
    now = time.time()
    assert not rs.is_due({**done, "last_run": now - 3 * 3600}, now, s4, 3600)
    assert rs.is_due({**done, "last_run": now - 4 * 3600}, now, s4, 3600)
    daily = rs.clean({"mode": "daily", "times": ["9:00", "18:30"]})
    assert daily == {"mode": "daily", "times": ["09:00", "18:30"], "tz": "Asia/Kolkata"}
    last = _at(2026, 12, 4, 9, 5)            # read at 09:05 IST
    assert not rs.is_due({**done, "last_run": last}, _at(2026, 12, 4, 18, 0), daily, 3600)
    assert rs.is_due({**done, "last_run": last}, _at(2026, 12, 4, 18, 31), daily, 3600)
    assert rs.next_run({"last_run": last}, _at(2026, 12, 4, 12, 0), daily, 3600) == _at(2026, 12, 4, 18, 30)
    assert rs.describe(daily) == "daily at 09:00, 18:30 (IST)" and rs.describe(s4) == "every 4 hours"
    with pytest.raises(rs.ScheduleError):
        rs.clean({"mode": "every", "hours": 3})
    with pytest.raises(rs.ScheduleError):
        rs.clean({"mode": "daily", "times": ["25:00"]})


def test_a_mailbox_still_catching_up_is_read_hourly_whatever_the_schedule():
    daily = rs.clean({"mode": "daily", "times": ["09:00"]})
    last = _at(2026, 12, 4, 9, 5)
    rec = {"backfill": {"done": False}, "last_run": last}
    assert rs.is_due(rec, last + 3600, daily, 3600)
    assert rs.is_due({"backfill": {"done": True}, "retry": {"t": 0}, "last_run": last},
                     last + 3600, daily, 3600)


@pytest.mark.asyncio
async def test_only_admin_sets_the_schedule_for_everyone(pulse):
    plain = {"X-User-Email": "rm@evamfinance.com", "X-User-Roles": "BD RM"}
    admin = {"X-User-Email": "admin@evamfinance.com", "X-User-Roles": "Admin"}
    assert (await pulse.post("/v1/workspace/schedule", headers=plain,
                             json={"mode": "every", "hours": 4})).status_code == 403
    r = await pulse.post("/v1/workspace/schedule", headers=admin, json={"mode": "daily", "times": ["09:00"]})
    assert r.status_code == 200 and r.json()["schedule_text"] == "daily at 09:00 (IST)"
    assert (await pulse.get("/v1/workspace", headers=admin)).json()["schedule"]["times"] == ["09:00"]
    bad = await pulse.post("/v1/workspace/schedule", headers=admin, json={"mode": "every", "hours": 5})
    assert bad.status_code == 422
    assert (await pulse.post("/v1/workspace/schedule", headers=admin, json={"mode": "default"})).json()[
        "schedule_text"] == "every hour"
