"""Release 381: a shorter review queue — service providers left out, a sender's domain
that looks like the company's name, the company's distinctive first word in the
subject, "ignore everything from this domain", and the queue re-read once."""

from __future__ import annotations

from typing import Any

import pytest

from app.mail import reader as mailr
from app.mail.match import Firm, match_thread
from app.mail.store import MailStore
from app.mail.threads import parse_thread
from tests.test_mailbox import D0, INTERNAL, LABELS, FakeGoogle, FakeRegister, _connected, _msg, _thread

INFRAMAT = Firm(id="e-inf", name="Inframat Alloys Private Limited",
                legal_name="Inframat Alloys Private Limited")
LITHINA = Firm(id="e-lit", name="Lithina Energy Solutions Private Limited",
               legal_name="Lithina Energy Solutions Private Limited")
ULTRA = Firm(id="e-ult", name="Ultravibrant Solar Energy Private Limited",
             legal_name="Ultravibrant Solar Energy Private Limited")
SRI1 = Firm(id="e-s1", name="Srichakra Polyplast (India) Pvt. Ltd.",
            legal_name="Srichakra Polyplast (India) Pvt Ltd")
SRI2 = Firm(id="e-s2", name="Srichakra Reclamations Private Limited",
            legal_name="Srichakra Reclamations Pvt Ltd")
GREEN = Firm(id="e-g", name="Green Valley Power", legal_name="Green Valley Power Pvt Ltd")
FIRMS = [INFRAMAT, LITHINA, ULTRA, SRI1, SRI2, GREEN]


def _t(sender: str, subject: str, text: str = "Please see below.") -> Any:
    return parse_thread(_thread("t", _msg("m", sender, "prateek@evamfinance.com", D0, subject, text)))


def test_a_domain_that_looks_like_one_companys_name_places_the_mail():
    m = match_thread(_t("Accounts <accounts@inframat.in>", "Stock Statement"), FIRMS, INTERNAL)
    assert m.firm.id == "e-inf" and m.confidence == 0.85 and m.how.endswith("inframat.in")
    m = match_thread(_t("Ops <ops@vibrantsolar.in>", "Plant details"), FIRMS, INTERNAL)
    assert m.firm.id == "e-ult", "a long label inside the name counts"
    # two Srichakras: the domain does not say which
    assert match_thread(_t("x <x@srichakra.in>", "GST Verification Link"), FIRMS, INTERNAL) is None
    # a service provider's domain is never read as a company
    m = match_thread(_t("a <a@inframat.in>", "Hello"), FIRMS, INTERNAL, skip_domains={"inframat.in"})
    assert m is None


def test_the_companys_distinctive_first_word_in_the_subject_files_it():
    m = match_thread(_t("Ravi <ravi@lender.co.in>", "Draft Head of Terms - Lithina"), FIRMS, INTERNAL)
    assert m.firm.id == "e-lit" and m.confidence == 0.65
    # a shared first word (two Srichakras) or a common one (Green) is not enough
    assert match_thread(_t("r <r@lender.co.in>", "Srichakra pending documents"), FIRMS, INTERNAL) is None
    assert match_thread(_t("r <r@lender.co.in>", "Green shoots in the market"), FIRMS, INTERNAL) is None
    # two companies' first words: a guess for a person, below the filing bar
    m = match_thread(_t("r <r@lender.co.in>", "Documents requirement - Lithina and Ultravibrant"),
                     FIRMS, INTERNAL)
    assert m is not None and m.confidence < 0.6


def _reader(tmp_path, threads: dict[str, Any], firms=FIRMS) -> tuple[mailr.MailReader, FakeRegister]:
    google = FakeGoogle("prateek@evamfinance.com", threads)
    reg = FakeRegister(firms)
    store = MailStore(str(tmp_path / "mail.json"))
    cfg = mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS,
                           service_domains={"questoffices.com", "zaggle.info"})
    reader = mailr.MailReader(store, google, mailr.Extractor("stub"), reg.firms_fn, reg.subject_fn,
                              reg.file_fn, reg.intel_fn, cfg, ["EVAM"], add_domain=reg.add_domain)
    _connected(reader, "prateek@evamfinance.com")
    return reader, reg


@pytest.mark.asyncio
async def test_service_providers_otps_and_vendor_feeds_never_reach_the_queue(tmp_path):
    threads = {
        "a": _thread("a", _msg("a1", "Quest <hello.blr@questoffices.com>", "prateek@evamfinance.com", D0,
                               "Tea Wednesdays", "Join us for tea in the lounge today at 4pm, all welcome.")),
        "b": _thread("b", _msg("b1", "TU CIBIL <cibil@tucibil.in>", "prateek@evamfinance.com", D0,
                               "Your TU CIBIL One Time Password",
                               "Your one time password is 123456 for login.")),
        "c": _thread("c", _msg("c1", "PC <recap@pcnews.in>", "prateek@evamfinance.com", D0,
                               "MCA Daily Highlights",
                               "Today's filings across companies in the MCA database.")),
        "d": _thread("d", _msg("d1", "Quest <hello.blr@questoffices.com>", "prateek@evamfinance.com", D0,
                               "Cabin booking for Inframat Alloys meeting",
                               "Room booked for your meeting at 3pm today.")),
    }
    reader, reg = _reader(tmp_path, threads)
    reader.google.added = list(threads)
    stats = await reader.run_mailbox("EVAM", "prateek@evamfinance.com")
    assert stats["queued"] == 0, stats
    assert stats["skipped"].get("service provider") == 1
    assert stats["skipped"].get("service or marketing mail") == 2
    # a service provider's mail that NAMES a company is still filed
    assert stats["filed"] == 1 and reg.filed[0][1]["meta"]["subject"].startswith("Cabin booking")


@pytest.mark.asyncio
async def test_a_lookalike_domain_files_the_mail_and_teaches_the_company_its_domain(tmp_path):
    threads = {"a": _thread("a", _msg("a1", "Accounts <accounts@inframat.in>", "prateek@evamfinance.com", D0,
                                      "Stock Statement",
                                      "Attached the stock statement for September as asked."))}
    reader, reg = _reader(tmp_path, threads)
    reader.google.added = ["a"]
    stats = await reader.run_mailbox("EVAM", "prateek@evamfinance.com")
    assert stats["filed"] == 1 and reg.domains == [("e-inf", "inframat.in")]


@pytest.mark.asyncio
async def test_ignoring_a_domain_clears_its_queue_and_keeps_it_out(tmp_path):
    threads = {
        "a": _thread("a", _msg("a1", "Ops <ops@scoremeish.in>", "prateek@evamfinance.com", D0,
                               "Issue in merging banking statements",
                               "The merge failed for the uploaded statements.")),
        "b": _thread("b", _msg("b1", "Ops <ops@scoremeish.in>", "prateek@evamfinance.com", D0,
                               "Scorme Id Creation", "Your ID has been created; log in to continue.")),
        "c": _thread("c", _msg("c1", "Ravi <ravi@unknownclient.in>", "prateek@evamfinance.com", D0,
                               "Proposal", "Sharing our proposal for working capital of Rs 10 crore.")),
    }
    reader, _ = _reader(tmp_path, threads)
    reader.google.added = list(threads)
    assert (await reader.run_mailbox("EVAM", "prateek@evamfinance.com"))["queued"] == 3
    assert reader.ignore_domain("EVAM", "@ScoreMeish.in", by="prateek@evamfinance.com") == 2
    assert [e["subject"] for e in reader.store.queue("EVAM").values()] == ["Proposal"]
    with pytest.raises(mailr.MailError):
        reader.ignore_domain("EVAM", "gmail.com")
    assert reader.unignore_domain("EVAM", "scoremeish.in")


@pytest.mark.asyncio
async def test_the_queue_is_read_again_once_under_the_new_rules(tmp_path):
    threads = {"a": _thread("a", _msg("a1", "Accounts <accounts@inframat.in>", "prateek@evamfinance.com", D0,
                                      "Stock Statement",
                                      "Attached the stock statement for September as asked.")),
               "z": _thread("z", _msg("z1", "Zed <z@zedcorp.in>", "prateek@evamfinance.com", D0,
                                      "Hello", "A note about something unrelated to any client."))}
    # queued under the old rules (no company knew inframat.in then)
    reader, reg = _reader(tmp_path, threads, firms=[])
    reader.google.added = ["a", "z"]
    assert (await reader.run_mailbox("EVAM", "prateek@evamfinance.com"))["queued"] == 2
    rec = reader.store.mailbox("EVAM", "prateek@evamfinance.com")
    rec["queue_sweep"] = 0                       # as every mailbox is before release 381
    reg.firms = FIRMS
    reader.google.added = []
    stats = await reader.run_mailbox("EVAM", "prateek@evamfinance.com")
    # release 409: what still cannot be placed stays where it is (not taken off and re-queued)
    assert stats["filed"] == 1 and stats["queued"] == 0
    assert [e["subject"] for e in reader.store.queue("EVAM").values()] == ["Hello"]
    assert rec["queue_sweep"] == mailr.QUEUE_SWEEP
    again = await reader.run_mailbox("EVAM", "prateek@evamfinance.com")
    assert again["seen"] == 0, "the sweep happens once"


@pytest.mark.parametrize("name,folders,want", [
    ("Stock_AsOf_20251231.xlsx", ["Stock Statement"], "monitor"),
    ("0927_Aadhya_LOA.pdf", ["LOA"], "ops"),
    ("scan1.pdf", ["Work Orders"], "ops"),
    ("TDS paid.xlsx", ["TDS Paid"], "fin"),
    ("PAS3_receipt.pdf", ["Pas Filing"], "kyc"),
    ("Bhunaksha Kh-379.pdf", ["Land", "Property paper"], "proj"),
    ("drawing.pdf", ["SLD"], "proj"),
    ("Networth Certificate_Self.pdf", [], "prom"),
    ("Computation AY 24-25.pdf", [], "fin"),
])
def test_more_of_the_teams_folder_names_choose_the_data_register_folder(name, folders, want):
    from app.docs.classify import section_for
    assert section_for(name, folders) == want


def test_untitled_and_new_folders_are_not_customers():
    from app.drive.reader import SKIP_RX
    assert SKIP_RX.search("Untitled folder") and SKIP_RX.search("New folder (2)")
    assert not SKIP_RX.search("Newgen Solar")


@pytest.mark.asyncio
async def test_placing_a_lenders_conversation_never_teaches_its_domain(tmp_path):
    """A lender writes about many clients: filing one of its conversations on a company
    must not make the lender's domain that company's (the next mail would mis-file)."""
    threads = {"a": _thread("a", _msg("a1", "Ravi <ravi@jiocredit.in>", "prateek@evamfinance.com", D0,
                                      "Indicative term sheet",
                                      "Sharing the indicative terms for the proposal."))}
    reader, reg = _reader(tmp_path, threads)
    reader.google.added = ["a"]
    await reader.run_mailbox("EVAM", "prateek@evamfinance.com")
    reader.mark_lender("EVAM", "jiocredit.in", by="prateek@evamfinance.com")
    key = next(iter(reader.store.queue("EVAM")))
    await reader.attach("EVAM", key, "e-s1", by="prateek@evamfinance.com", add_domain=True)
    assert reg.filed and reg.domains == [], "the lender's domain is not learnt"
