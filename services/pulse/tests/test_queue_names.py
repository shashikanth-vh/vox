"""Release 409: less mail waiting for a person.

* a company the subject writes out that PRISM does not have is told to the queue, and a
  name found only in the text is not offered as a guess for such a conversation — nor for
  one whose text names several of PRISM's companies;
* a lender's mail whose subject names a company is not "Probably not needed";
* when a company is added, the conversations waiting for it are filed by themselves;
* mail from machines (a temporary password, a privacy notice, a support ticket's survey,
  a bare meeting invitation) never reaches the queue, and what waits there leaves it.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.mail import reader as mailr
from app.mail.match import Firm, hints, match_thread, written_names
from app.mail.threads import parse_thread, skip_reason
from tests.test_mailbox import D0, INTERNAL, LABELS, _msg, _thread
from tests.test_queue_reduction import _reader

ARCEDO = Firm(id="e-arc", name="Arcedo Systems Private Limited", legal_name="Arcedo Systems Private Limited")
TRANSCIL = Firm(id="e-tr", name="Transcil Sustainable Services Private Limited",
                legal_name="Transcil Sustainable Services Private Limited")
KVGGN = Firm(id="e-kv", name="KVGGN Synrgy pvt Ltd", legal_name="KVGGN Synrgy pvt Ltd")
SRI = Firm(id="e-sri", name="Srichakra Polyplast (India) Pvt. Ltd.",
           legal_name="Srichakra Polyplast (India) Pvt Ltd")
FIRMS = [ARCEDO, TRANSCIL, KVGGN, SRI]
DEXLER = Firm(id="e-dex", name="Dexler Energy Private Limited", legal_name="Dexler Energy Private Limited")
ME = "prateek@evamfinance.com"


def _t(sender: str, subject: str, text: str = "Please see below.") -> Any:
    return parse_thread(_thread("t", _msg("m", sender, ME, D0, subject, text)))


@pytest.mark.parametrize("subject,want", [
    ("Funding Proposal | Dexler Energy Private Limited | 10 Cr Working Capital Facility",
     ["Dexler Energy Private Limited"]),
    ("New Transaction Opportunity - Dexler Energy Private limited || Working Capital - 10Cr",
     ["Dexler Energy Private limited"]),
    ("Documents Required : Cathode Power Pvt ltd & Cathode Green Pvt Ltd",
     ["Cathode Power Pvt ltd", "Cathode Green Pvt Ltd"]),
    ("Request for Pending Documents – Enernew One Private Limited", ["Enernew One Private Limited"]),
    ("URGENT CASE || New Transaction Opportunity – Srichakra Polyplast (India) Pvt Limited || WC",
     ["Srichakra Polyplast (India) Pvt Limited"]),
    ("Tekinverse Private Limited – Documents for 1st Tranche Assessment", ["Tekinverse Private Limited"]),
    ("Docs required for Lithina working capital", []),
    ("Audit reports", []),
])
def test_a_company_written_out_in_a_subject_is_read(subject, want):
    assert written_names(subject) == want


def test_what_the_queue_is_told_about_a_subject():
    h = hints(_t("Dinesh <chandra.dinesh@ltfs.com>",
                 "Funding Proposal | Dexler Energy Private Limited | 10 Cr"), FIRMS, INTERNAL)
    assert h.named == ["Dexler Energy Private Limited"] and not h.several
    # a company PRISM has — even a typing slip away — is not "missing"
    for subject in ("Documents Required – Arcedo Systems Private Limited",
                    "Terms – KVGGN Synergy Private Limited"):
        assert not hints(_t("a <a@lender.co.in>", subject), FIRMS, INTERNAL).named, subject
    # the firm itself is never a company to add
    assert not hints(_t("a <a@akgroup.co.in>", "Evam Finance Private Limited_Data Deck"),
                     FIRMS, INTERNAL).named


def test_a_name_in_the_text_is_no_guess_when_the_subject_names_someone_else():
    body = ("Forwarding the documents. "
            "Earlier we had discussed Transcil Sustainable Services Private Limited as well.")
    # nothing in the subject: the name in the text is still offered as a guess
    m = match_thread(_t("Rahul <rahul@finnup.in>", "Documents required", body), FIRMS, INTERNAL)
    assert m is not None and m.firm.id == "e-tr" and m.confidence == 0.55
    # the subject writes out a company PRISM does not have: no guess
    t = _t("Rahul <rahul@finnup.in>", "Documents Required – Calon Industries Limited", body)
    assert match_thread(t, FIRMS, INTERNAL) is None
    assert hints(t, FIRMS, INTERNAL).named == ["Calon Industries Limited"]
    # the subject names the company itself: filed as before
    m = match_thread(_t("Rahul <rahul@finnup.in>",
                        "Documents – Transcil Sustainable Services Private Limited", body),
                     FIRMS, INTERNAL)
    assert m is not None and m.confidence == 0.70


def test_a_text_that_names_several_companies_is_no_guess():
    body = ("Kindly provide an update on the cases: 1. Arcedo Systems Private Limited - tentative terms. "
            "2. Transcil Sustainable Services Private Limited - pending documents.")
    t = _t("Rahul <rahul.dubey@ratnaafin.com>", "Update Required on Cases", body)
    assert match_thread(t, FIRMS, INTERNAL) is None
    assert hints(t, FIRMS, INTERNAL).several == [ARCEDO.name, TRANSCIL.name]


@pytest.mark.asyncio
async def test_a_lenders_mail_naming_a_missing_company_waits_and_files_itself_once_it_is_added(tmp_path):
    threads = {
        "d": _thread("d", _msg(
            "d1", "Dinesh <chandra.dinesh@ltfs.com>", ME, D0,
            "Funding Proposal | Dexler Energy Private Limited | 10 Cr Working Capital Facility",
            "Dear Prashant, the documents for the captioned client are still awaited. "
            "Kindly expedite the submission and share the audited financials for the last "
            "three years, the sanction letters and the stock statement for the quarter.")),
        "z": _thread("z", _msg(
            "z1", "Zed <z@zedcorp.in>", ME, D0, "Hello",
            "A note about something unrelated to any client we have on the books today."))}
    reader, reg = _reader(tmp_path, threads, firms=list(FIRMS))
    reader.config.lender_domains = {"ltfs.com"}
    reader.google.added = ["d", "z"]
    assert (await reader.run_mailbox("EVAM", ME))["queued"] == 2
    q = {e["subject"][:7]: e for e in reader.store.queue("EVAM").values()}
    # not "a lender's mail that names no client": the subject names one
    assert q["Funding"]["named"] == ["Dexler Energy Private Limited"] and q["Funding"]["priority"] == "normal"
    assert q["Hello"]["named"] == []
    # nothing changed in the book: the queue is not read again
    reader.google.added = []
    assert (await reader.run_mailbox("EVAM", ME))["seen"] == 0
    # the company is added (under Clients, or from the queue): the next pass files what waited for it
    reg.firms = [*FIRMS, DEXLER]
    stats = await reader.run_mailbox("EVAM", ME)
    assert stats["filed"] == 1 and stats["queued"] == 0
    assert [e["subject"] for e in reader.store.queue("EVAM").values()] == ["Hello"]
    assert reader.store.conversation("EVAM", parse_thread(threads["d"]).key)["entity_id"] == "e-dex"
    assert (await reader.run_mailbox("EVAM", ME))["seen"] == 0


@pytest.mark.asyncio
async def test_a_waiting_conversation_gmail_cannot_give_back_keeps_waiting(tmp_path):
    threads = {"z": _thread("z", _msg(
        "z1", "Zed <z@zedcorp.in>", ME, D0, "Hello",
        "A note about something unrelated to any client we have on the books today."))}
    reader, reg = _reader(tmp_path, threads, firms=list(FIRMS))
    reader.google.added = ["z"]
    assert (await reader.run_mailbox("EVAM", ME))["queued"] == 1
    reader.google.added = []
    reader.google.threads = {}                    # Gmail no longer returns the thread
    reg.firms = [*FIRMS, DEXLER]                  # the book changed: the queue is read again
    for _ in range(mailr.RETRY_PASSES + 1):
        await reader.run_mailbox("EVAM", ME)
    assert len(reader.store.queue("EVAM")) == 1, "it used to be taken off the queue before it was read again"


@pytest.mark.parametrize("sender,subject,text,why", [
    ("no-reply@verificationemail.com", "Your temporary password",
     "Your temporary password is Xy12ab. Sign in and change it.",
     "automated sender"),
    ("Anthropic Team <notice@email.anthropic.com>", "We're updating our Privacy Policy",
     "We're writing to inform you about some updates to our Privacy Policy that take effect next month.",
     "automated sender"),
    ("Dikshita Mali <dikshita.mali@akgroup.co.in>", "Evam <<>> AK Capital",
     "________________ Microsoft Teams meeting Join: https://teams.microsoft.com/meet/4771234?p=abc "
     "Meeting ID: 477 694 631 340 12 Passcode: xv6GN9zf ________________ Need help?", "meeting invitation"),
])
def test_mail_from_machines_and_bare_invitations_is_left_out(sender, subject, text, why):
    assert skip_reason(_t(sender, subject, text), INTERNAL, LABELS) == why


def test_colleagues_answering_a_machine_are_not_a_customer_conversation():
    t = parse_thread(_thread("t", _msg("m1", "no-reply@verificationemail.com", ME, D0,
                                       "Your temporary password",
                                       "Your temporary password is Xy12ab."),
                             _msg("m2", f"Prateek <{ME}>", "no-reply@verificationemail.com", D0,
                                  "Re: Your temporary password",
                                  "Team, the portal login has been reset; use the new one from today.")))
    assert skip_reason(t, INTERNAL, LABELS) == "automated sender"
    # a real person at the other end: read as before
    t = _t("Leena <leena.nair@poonawallafincorp.com>", "IMs",
           "Please find the IMs attached for the three proposals we discussed.")
    assert skip_reason(t, INTERNAL, LABELS) is None
    # an invitation that says what the call is about is a conversation
    t = _t("Ravi <ravi@acmesolar.in>", "Call on Friday",
           "Join with Google Meet: https://meet.google.com/abc-defg-hij . "
           "Agenda: we will walk through the revised cash "
           "flows for the Jodhpur plant, the DSRA position after the March repayment "
           "and the security package the bank "
           "has asked for before the sanction committee meets next week.")
    assert skip_reason(t, INTERNAL, LABELS) is None


@pytest.mark.asyncio
async def test_support_tickets_and_portal_notices_never_reach_the_queue_and_leave_it(tmp_path):
    threads = {
        "a": _thread("a", _msg(
            "a1", "Dikshant <care@zaggle.in>", ME, D0,
            "[#20230390476]...Evam Finance...user wants to cancel biometric kyc appointment",
            "Hello Prateek, seems like you missed our customer satisfaction survey. It takes a minute.")),
        "b": _thread("b", _msg(
            "b1", "Priyanka <priyanka.boricha@transunion.com>", ME, D0,
            "Evam Finance Pvt Ltd (NB89450001) - Error while login to Portal",
            "Dear Team, we are looking into the error on the portal for the admin user and will confirm.")),
        "c": _thread("c", _msg(
            "c1", "Dinesh <chandra.dinesh@ltfs.com>", ME, D0,
            "Funding Proposal | Dexler Energy Private Limited",
            "Dear Prashant, the documents for the captioned client are still awaited, kindly expedite.")),
    }
    reader, _ = _reader(tmp_path, threads, firms=list(FIRMS))
    # "a" waits in the queue from before this release; a person sent "b" there themselves
    for tid, extra in (("a", {}), ("b", {"rescued_by": ME})):
        t = parse_thread(threads[tid])
        reader.store.enqueue("EVAM", t.key, {**reader._queue_entry(t, ME, None, tenant="EVAM"), **extra})
    reader.google.added = ["a", "b", "c"]
    stats = await reader.run_mailbox("EVAM", ME)
    assert stats["skipped"].get("service or marketing mail") == 2 and stats["queued"] == 1
    waiting = sorted(e["subject"][:12] for e in reader.store.queue("EVAM").values())
    assert waiting == ["Evam Finance", "Funding Prop"], (
        "the survey left the queue; what a person sent there stays")
    assert any("biometric kyc" in e["subject"] for e in reader.left_out_list("EVAM"))
