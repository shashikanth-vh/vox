"""Kannan's brief v2 (28 Nov 2026), as the readers apply it: what is left out, what is
masked, links in mail (opened with the owner's Drive, or put on the Fetch list), and a
Drive laid out as groups and containers of customers."""

from __future__ import annotations

import re
import time
from typing import Any

import pytest

from app.docs.classify import evam_own_reason, section_for
from app.docs.fetch import DriveLinkFetcher
from app.docs.links import classify, doc_links
from app.drive import reader as driver
from app.drive.google import FOLDER
from app.mail import reader as mailr
from app.mail.extract import Extractor
from app.mail.match import Firm
from app.mail.privacy import mask
from app.mail.store import MailStore
from app.mail.threads import parse_thread, skip_reason
from tests.test_document_readers import (
    ACME,
    D0,
    DriveGoogle,
    FakeDrive,
    FakeIngest,
    _att_msg,
    _connected_drive,
    _tree,
)
from tests.test_mailbox import INTERNAL, LABELS, FakeGoogle, FakeRegister, _b64, _connected, _msg, _thread


# --------------------------------------------------------------------------- #
# What is left out
# --------------------------------------------------------------------------- #
def _one(subject: str, text: str = "Please find the details for the Jodhpur project loan below. "
                                   "We need Rs 25 crore over 7 years.") -> Any:
    return parse_thread(_thread("x", _msg("a", "Ravi <ravi@acmesolar.in>", "madhu@evamfinance.com",
                                          D0, subject, text)))


@pytest.mark.parametrize("subject,why", [
    ("Invoice for advisory fees - Q3", "Evam fee record"),
    ("Fee request for the Acme mandate", "Evam fee record"),
    ("Collections MIS - November", "multi-customer tracker"),
    ("Deal tracker update 30 Nov", "multi-customer tracker"),
    ("PRISM daily digest", "PRISM's own mail"),
    ("Invitation: Acme / Evam call @ Tue 3pm", "calendar reply"),
    ("Accepted: Acme credit call", "calendar reply"),
    ("Term loan for the Jodhpur project", None),
])
def test_evams_own_and_many_customer_mail_is_left_out(subject, why):
    assert skip_reason(_one(subject), INTERNAL, LABELS) == why


def test_a_thread_of_chasers_says_nothing_new_but_one_real_message_keeps_it():
    chasers = parse_thread(_thread(
        "c", _msg("a", "Madhu <madhu@evamfinance.com>", "ravi@acmesolar.in", D0, "Financials",
                  "Gentle reminder on the above."),
        _msg("b", "Ravi <ravi@acmesolar.in>", "madhu@evamfinance.com", D0, "Re: Financials",
             "Noted, thanks.")))
    assert skip_reason(chasers, INTERNAL, LABELS) == "no new information"
    real = parse_thread(_thread(
        "c2", _msg("a", "Madhu <madhu@evamfinance.com>", "ravi@acmesolar.in", D0, "Financials",
                   "Gentle reminder on the above."),
        _msg("b", "Ravi <ravi@acmesolar.in>", "madhu@evamfinance.com", D0, "Re: Financials",
             "FY25 revenue was Rs 182 crore, EBITDA 14 percent; audited accounts follow next week.")))
    assert skip_reason(real, INTERNAL, LABELS) is None


def test_an_extra_subject_rule_from_settings_is_applied():
    assert skip_reason(_one("Board meeting minutes"), INTERNAL, LABELS,
                       re.compile(r"board meeting", re.I)) == "excluded subject"


def test_our_fee_invoices_and_prism_draft_cams_are_not_filed_but_the_customers_invoices_are():
    assert evam_own_reason("Evam_Tax_Invoice_123.pdf", from_us=True) == "Evam fee record"
    assert evam_own_reason("Acme CAM draft v2.docx", from_us=True) == "PRISM draft CAM"
    assert evam_own_reason("Acme CAM final approved.pdf", from_us=True) is None
    assert evam_own_reason("Sales invoices Oct.pdf", from_us=False) is None


@pytest.mark.parametrize("name,folders,want", [
    ("scan.pdf", ["04 Financial Statements & Tax"], "fin"),
    ("scan.pdf", ["05 Banking & Existing Borrowings"], "bank"),
    ("Evam sanction letter.pdf", ["10 Sanctions, Agreements & Disbursements"], "sanc_disb"),
    ("Promoter PAN.pdf", ["02 Promoters & Management"], "prom"),
    ("bank statement.pdf", ["12 General Correspondence & Clarifications"], "corr"),
    ("notes.pdf", ["13 Meetings & Meeting Records"], "meet"),
])
def test_kannans_thirteen_folders_map_to_the_data_registers_folders(name, folders, want):
    assert section_for(name, folders) == want


# --------------------------------------------------------------------------- #
# What is masked
# --------------------------------------------------------------------------- #
def test_account_numbers_aadhaar_otps_and_passwords_are_masked_amounts_are_not():
    t = ("Please credit A/c No: 50100234567890 (IFSC HDFC0001234). Aadhaar 1234 5678 9012. "
         "OTP is 482913. Password: Acme@2026. Loan of Rs 25,00,00,000 or 250000000 at 10.5%. "
         "Ref 123456789012345.")
    m = mask(t)
    assert "50100234567890" not in m and "XXXX7890" in m
    assert "1234 5678" not in m and "XXXX XXXX 9012" in m
    assert "482913" not in m and "Acme@2026" not in m
    assert "25,00,00,000" in m and "250000000" in m and "10.5%" in m
    assert "123456789012345" not in m


# --------------------------------------------------------------------------- #
# Links in mail
# --------------------------------------------------------------------------- #
def test_document_links_are_recognised_and_other_links_ignored():
    text = ("Data room: https://drive.google.com/drive/folders/1DataRoomFolder123?usp=sharing "
            "and the CMA https://docs.google.com/spreadsheets/d/1CmaSheet4567890/edit#gid=0. "
            "Old deck on <a href=\"https://acme.sharepoint.com/:b:/s/fin/EaBc\">SharePoint</a>, "
            "our site https://acmesolar.in and a form https://docs.google.com/forms/d/1FormFormForm/viewform")
    links = doc_links(text)
    assert [(x.kind, x.ref) for x in links] == [
        ("folder", "1DataRoomFolder123"), ("file", "1CmaSheet4567890"), ("external", "SharePoint")]
    assert classify("https://otter.ai") is None


def _link_thread(rfc: str) -> dict[str, Any]:
    html = ('<p>Hi Madhu, the audited accounts are in our data room '
            '<a href="https://drive.google.com/drive/folders/1DataRoomFolder123">here</a> and the '
            'older ones on <a href="https://acme.sharepoint.com/:f:/s/fin/Old">SharePoint</a>.</p>')
    m = _msg("ml", "Ravi Shah <ravi@acmesolar.in>", "madhu@evamfinance.com", D0,
             "Audited accounts FY23-FY25", html, html=True, rfc=rfc)
    return {"id": "tl", "messages": [m]}


def _drive_store_with(store: MailStore, owner: str) -> None:
    store.tenant("EVAM").setdefault("drives", {})[owner] = {
        "email": owner, "token": store.seal("refr"), "status": "connected"}


@pytest.mark.asyncio
async def test_a_drive_link_is_opened_with_the_owners_drive_and_sharepoint_goes_on_the_fetch_list(tmp_path):
    google = FakeGoogle("madhu@evamfinance.com", {"tl": _link_thread("<dr1@acmesolar.in>")})
    google.added = ["tl"]
    drive = FakeDrive("madhu@evamfinance.com")
    drive.add(None, "1DataRoomFolder123", "Acme data room", FOLDER)
    drive.add("1DataRoomFolder123", "FY25AUDITED0001", "FY25 audited.pdf", data=b"%PDF fy25")
    drive.add("1DataRoomFolder123", "SUBFOLDER000001", "Bank", FOLDER)
    drive.add("SUBFOLDER000001", "BANKSTMT0000001", "HDFC Apr-Sep.pdf", data=b"%PDF hdfc")
    store = MailStore(str(tmp_path / "mail.json"))
    _drive_store_with(store, "madhu@evamfinance.com")
    reg, ingest = FakeRegister([ACME]), FakeIngest()
    reader = mailr.MailReader(store, google, Extractor("stub"), reg.firms_fn, reg.subject_fn,
                              reg.file_fn, reg.intel_fn,
                              mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS),
                              ["EVAM"], ingest=ingest,
                              links=DriveLinkFetcher(store, DriveGoogle("x", {}), drive))
    _connected(reader, "madhu@evamfinance.com")
    stats = await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert stats["filed"] == 1, stats
    names = sorted(c["filename"] for c in ingest.calls)
    assert names == ["FY25 audited.pdf", "HDFC Apr-Sep.pdf"]
    c = next(c for c in ingest.calls if c["filename"] == "FY25 audited.pdf")
    assert c["kind"] == "drive" and c["item_key"] == "drive:FY25AUDITED0001"
    assert c["meta"]["via"] == "link in an e-mail" and c["meta"]["from"] == "ravi@acmesolar.in"
    [fetch] = store.fetch_list("EVAM")
    assert fetch["service"] == "SharePoint" and fetch["entity_id"] == "e-acme"
    assert fetch["who"] == "ravi@acmesolar.in" and "cannot open" in fetch["reason"]
    assert stats["documents"]["to fetch"] == 1


@pytest.mark.asyncio
async def test_a_drive_link_without_a_drive_connection_waits_and_is_fetched_once_connected(tmp_path):
    google = FakeGoogle("madhu@evamfinance.com", {"tl": _link_thread("<dr2@acmesolar.in>")})
    google.added = ["tl"]
    drive = FakeDrive("madhu@evamfinance.com")
    drive.add(None, "1DataRoomFolder123", "Acme data room", FOLDER)
    drive.add("1DataRoomFolder123", "FY25AUDITED0001", "FY25 audited.pdf", data=b"%PDF fy25")
    store = MailStore(str(tmp_path / "mail.json"))
    reg, ingest = FakeRegister([ACME]), FakeIngest()
    reader = mailr.MailReader(store, google, Extractor("stub"), reg.firms_fn, reg.subject_fn,
                              reg.file_fn, reg.intel_fn,
                              mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS),
                              ["EVAM"], ingest=ingest,
                              links=DriveLinkFetcher(store, DriveGoogle("x", {}), drive))
    _connected(reader, "madhu@evamfinance.com")
    await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    waiting = {e["service"]: e for e in store.fetch_list("EVAM")}
    assert "has not connected Drive" in waiting["Google Drive"]["reason"]
    assert ingest.calls == []

    # Madhu connects Drive; the next pass (after the retry interval) fetches it.
    _drive_store_with(store, "madhu@evamfinance.com")
    for e in store.fetch_list("EVAM"):
        e["last_try"] = time.time() - 7 * 3600
    await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert [c["filename"] for c in ingest.calls] == ["FY25 audited.pdf"]
    assert {e["service"] for e in store.fetch_list("EVAM")} == {"SharePoint"}


@pytest.mark.asyncio
async def test_our_own_fee_invoice_on_a_customer_thread_is_not_filed(tmp_path):
    raw = {"id": "ta", "messages": [_att_msg("ma", "<fee@acmesolar.in>", D0)]}
    out = _att_msg("mb", "<fee2@evam>", D0)
    out["payload"]["headers"][0]["value"] = "Madhu <madhu@evamfinance.com>"
    out["payload"]["headers"][1]["value"] = "ravi@acmesolar.in"
    out["payload"]["parts"][1]["filename"] = "Evam Tax Invoice 0042.pdf"
    raw["messages"].append(out)
    google = FakeGoogle("madhu@evamfinance.com", {"ta": raw})
    google.added = ["ta"]

    async def attachment(access, message_id, attachment_id):
        return b"%PDF-1.4 bytes " + message_id.encode()
    google.attachment = attachment
    store = MailStore(str(tmp_path / "mail.json"))
    reg, ingest = FakeRegister([ACME]), FakeIngest()
    reader = mailr.MailReader(store, google, Extractor("stub"), reg.firms_fn, reg.subject_fn,
                              reg.file_fn, reg.intel_fn,
                              mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS),
                              ["EVAM"], ingest=ingest)
    _connected(reader, "madhu@evamfinance.com")
    await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert [c["filename"] for c in ingest.calls] == ["FY25 Audited.pdf"]


@pytest.mark.asyncio
async def test_what_is_kept_from_a_mail_is_masked(tmp_path):
    raw = _thread("tm", _msg("m1", "Ravi <ravi@acmesolar.in>", "madhu@evamfinance.com", D0,
                             "Disbursement account for Acme",
                             "Please disburse to A/c No 50100234567890, HDFC Jodhpur. OTP 112233."))
    google = FakeGoogle("madhu@evamfinance.com", {"tm": raw})
    google.added = ["tm"]
    store = MailStore(str(tmp_path / "mail.json"))
    reg = FakeRegister([ACME])
    reader = mailr.MailReader(store, google, Extractor("stub"), reg.firms_fn, reg.subject_fn,
                              reg.file_fn, reg.intel_fn,
                              mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS),
                              ["EVAM"])
    _connected(reader, "madhu@evamfinance.com")
    await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    [(_, payload)] = reg.filed
    blob = repr(payload)
    assert "50100234567890" not in blob and "112233" not in blob
    assert "XXXX7890" in blob


# --------------------------------------------------------------------------- #
# A Drive laid out as containers and groups
# --------------------------------------------------------------------------- #
SRI = Firm(id="e-sri", name="Srichakra Polymers", legal_name="Srichakra Polymers Private Limited")


def _kannans_tree(owner: str) -> FakeDrive:
    d = FakeDrive(owner)
    d.add(None, "REGISTERROOT01", "PRISM REGISTER - KANNAN", FOLDER)
    for fid, name in [("F00LOGS", "00 Register & Processing Logs"), ("F01GROUPS", "01 Customer Groups"),
                      ("F02STAND", "02 Standalone Companies"), ("F04PROS", "04 Prospect Lists"),
                      ("F99PEND", "99 Pending Identification & Review")]:
        d.add("REGISTERROOT01", fid, name, FOLDER)
    d.add("F00LOGS", "x-sheet", "PRISM Data Register", "application/vnd.google-apps.spreadsheet",
          data=b"sheet")
    d.add("F04PROS", "x-pros", "BD prospects Nov.xlsx", data=b"prospects")
    d.add("F99PEND", "x-pend", "unknown.pdf", data=b"%PDF ?")
    d.add("F01GROUPS", "GSRICHAKRA", "Srichakra", FOLDER)
    d.add("GSRICHAKRA", "GSRIGROUPDOCS", "00 Group-Level Documents", FOLDER)
    d.add("GSRIGROUPDOCS", "x-gstr", "Group structure.pdf", data=b"%PDF group")
    d.add("GSRICHAKRA", "CSRIPOLY", "Srichakra Polymers", FOLDER)
    d.add("CSRIPOLY", "CSRIFIN", "04 Financial Statements & Tax", FOLDER)
    d.add("CSRIFIN", "x-srifin", "scan_0001.pdf", data=b"%PDF sri fy25")
    d.add("F02STAND", "CACME", "Acme Solar", FOLDER)
    d.add("CACME", "CACMESANC", "10 Sanctions, Agreements & Disbursements", FOLDER)
    d.add("CACMESANC", "x-acmesanc", "Sanction letter.pdf", data=b"%PDF acme sanction")
    return d


@pytest.mark.asyncio
async def test_a_register_laid_out_as_groups_and_containers_is_read_company_by_company(tmp_path):
    drive, ingest = _kannans_tree("kannan@evamfinance.com"), FakeIngest()
    store = MailStore(str(tmp_path / "mail.json"))
    dr = driver.DriveReader(store, DriveGoogle("x", {}), drive, FakeRegister([ACME, SRI]).firms_fn,
                            ingest, driver.DriveConfig(), ["EVAM"])
    await dr.connect("EVAM", "kannan@evamfinance.com", "c",
                     "https://drive.google.com/drive/folders/REGISTERROOT01")
    stats = await dr.run_drive("EVAM", "kannan@evamfinance.com")
    by_name = {c["filename"]: c for c in ingest.calls}
    assert set(by_name) == {"scan_0001.pdf", "Sanction letter.pdf"}, by_name
    assert by_name["scan_0001.pdf"]["entity_id"] == "e-sri"
    assert by_name["scan_0001.pdf"]["section"] == "fin"
    assert by_name["scan_0001.pdf"]["meta"]["path"] == (
        "PRISM REGISTER - KANNAN/01 Customer Groups/Srichakra/Srichakra Polymers/"
        "04 Financial Statements & Tax")
    assert by_name["Sanction letter.pdf"]["section"] == "sanc_disb"
    [waiting] = dr.queue("EVAM")
    assert waiting["name"] == "00 Group-Level Documents"
    assert waiting["path"] == "01 Customer Groups/Srichakra/00 Group-Level Documents"
    assert stats["skipped"].get("not a customer folder") == 3, "logs, prospect lists, pending"


@pytest.mark.asyncio
async def test_a_person_can_read_more_than_one_folder(tmp_path):
    drive, ingest = _tree("ravi@evamfinance.com"), FakeIngest()
    drive.add(None, "SECONDROOT0001", "Shared intake", FOLDER)
    drive.add("SECONDROOT0001", "CBETA", "Acme Solar Pvt Ltd", FOLDER)
    drive.add("CBETA", "x-intake", "GST certificate.pdf", data=b"%PDF gst")
    dr = await _connected_drive(tmp_path, drive, [ACME, SRI], ingest)
    await dr.add_folder("EVAM", "ravi@evamfinance.com", "https://drive.google.com/drive/folders/SECONDROOT0001")
    with pytest.raises(driver.DriveError, match="already being read"):
        await dr.add_folder("EVAM", "ravi@evamfinance.com", "SECONDROOT0001")
    await dr.run_drive("EVAM", "ravi@evamfinance.com")
    assert any(c["filename"] == "GST certificate.pdf" and c["section"] == "kyc" for c in ingest.calls)
    st = dr.remove_folder("EVAM", "ravi@evamfinance.com", "SECONDROOT0001")
    assert [r["id"] for r in st["roots"]] == ["ROOT1234567"]
    with pytest.raises(driver.DriveError, match="at least one"):
        dr.remove_folder("EVAM", "ravi@evamfinance.com", "ROOT1234567")


_ = _b64


# --------------------------------------------------------------------------- #
# Choosing folders in Google's picker
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_drive_connects_first_and_folders_are_chosen_after_several_at_once(tmp_path):
    drive, ingest = _tree("ravi@evamfinance.com"), FakeIngest()
    drive.add(None, "SECONDROOT0001", "Shared intake", FOLDER)
    drive.add("SECONDROOT0001", "CINTAKE", "Acme Solar Pvt Ltd", FOLDER)
    drive.add("CINTAKE", "x-intake", "GST certificate.pdf", data=b"%PDF gst")
    store = MailStore(str(tmp_path / "mail.json"))
    dr = driver.DriveReader(store, DriveGoogle("x", {}), drive, FakeRegister([ACME]).firms_fn, ingest,
                            driver.DriveConfig(), ["EVAM"])
    st = await dr.connect("EVAM", "ravi@evamfinance.com", "c")
    assert st["connected"] and st["roots"] == []
    idle = await dr.run_drive("EVAM", "ravi@evamfinance.com")
    assert "No folder chosen" in idle["note"] and ingest.calls == []
    assert await dr.picker_token("EVAM", "ravi@evamfinance.com") == "acc"

    st = await dr.add_folders("EVAM", "ravi@evamfinance.com",
                              ["ROOT1234567", "SECONDROOT0001", "ROOT1234567"])
    assert st["added"] == 2 and [r["id"] for r in st["roots"]] == ["ROOT1234567", "SECONDROOT0001"]
    again = await dr.add_folders("EVAM", "ravi@evamfinance.com", ["SECONDROOT0001"])
    assert again["added"] == 0, "a folder already read is passed over, not refused"
    await dr.run_drive("EVAM", "ravi@evamfinance.com")
    assert {"FY25.pdf", "GST certificate.pdf"} <= {c["filename"] for c in ingest.calls}

    # A reconnect keeps the folders and the counts.
    dr.drives("EVAM")["ravi@evamfinance.com"]["status"] = "reconnect"
    st = await dr.connect("EVAM", "ravi@evamfinance.com", "c2")
    assert st["status"] == "connected" and len(st["roots"]) == 2 and st["counts"]["files"] > 0


@pytest.mark.asyncio
async def test_the_picker_token_route_needs_a_key_and_a_connected_drive(pulse):
    hdr = {"X-Tenant": "EVAM", "X-User-Email": "ravi@evamfinance.com"}
    r = await pulse.get("/v1/drive/picker-token", headers=hdr)
    assert r.status_code == 503 and "PULSE_GOOGLE_PICKER_KEY" in r.json()["message"]
    me = await pulse.get("/v1/drive/me", headers=hdr)
    assert me.json()["picker"] is False


# --------------------------------------------------------------------------- #
# Nothing listed is lost: a model that is down pauses the pass; overflow waits
# --------------------------------------------------------------------------- #
class _BrokeExtractor(Extractor):
    """Claude with no credit left: every conversation is refused for the account."""

    def __init__(self) -> None:
        super().__init__("stub")
        self.broke = True

    async def note(self, t, company=None, *, meeting=False):
        if self.broke:
            from app.mail.extract import EngineUnavailableError
            raise EngineUnavailableError("Claude refused the request (HTTP 400): Your credit balance "
                                         "is too low to access the Anthropic API.")
        return await super().note(t, company)


def _three_threads() -> dict[str, Any]:
    return {f"t{i}": _thread(f"t{i}", _msg(f"m{i}", "Ravi <ravi@acmesolar.in>", "madhu@evamfinance.com",
                                         D0, f"Loan topic {i}", f"Need a term loan of Rs {i + 2} crore for "
                                         f"the Jodhpur plant, terms by Friday please.",
                                         rfc=f"<loan{i}@acmesolar.in>"))
            for i in range(3)}


@pytest.mark.asyncio
async def test_a_model_with_no_credit_pauses_the_pass_and_loses_nothing(tmp_path):
    google = FakeGoogle("madhu@evamfinance.com", _three_threads())
    google.added = ["t0", "t1", "t2"]
    reg, ext = FakeRegister([ACME]), _BrokeExtractor()
    reader = mailr.MailReader(MailStore(str(tmp_path / "mail.json")), google, ext, reg.firms_fn,
                              reg.subject_fn, reg.file_fn, reg.intel_fn,
                              mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS), ["EVAM"])
    _connected(reader, "madhu@evamfinance.com")
    for _ in range(4):                       # more passes than RETRY_PASSES while it is down
        await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    rec = reader.store.mailbox("EVAM", "madhu@evamfinance.com")
    assert reg.filed == []
    assert set(rec["retry"]) == {"t0", "t1", "t2"} and set(rec["retry"].values()) == {0}
    assert rec["error"].startswith("Paused") and "credit balance" in rec["error"]
    ext.broke = False                        # credit topped up
    await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert len(reg.filed) == 3 and rec["retry"] == {} and rec["error"] is None


@pytest.mark.asyncio
async def test_conversations_past_the_per_pass_limit_wait_for_the_next_pass(tmp_path):
    google = FakeGoogle("madhu@evamfinance.com", _three_threads())
    google.added = ["t0", "t1", "t2"]
    reg = FakeRegister([ACME])
    reader = mailr.MailReader(MailStore(str(tmp_path / "mail.json")), google, Extractor("stub"),
                              reg.firms_fn, reg.subject_fn, reg.file_fn, reg.intel_fn,
                              mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS,
                                               max_threads_per_run=2), ["EVAM"])
    _connected(reader, "madhu@evamfinance.com")
    first = await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert len(reg.filed) == 2 and "1 more conversations wait" in first["note"]
    await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert len(reg.filed) == 3


@pytest.mark.asyncio
async def test_gmail_slow_down_is_retried_then_becomes_a_pause_not_a_failure(tmp_path):
    import httpx

    from app.mail.google import GoogleMail, RateLimitedError

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] <= 2:
            return httpx.Response(403, text='{"error":{"code":403,"message":"Quota exceeded for quota '
                                           "metric 'Total Query Cost' and limit "
                                           "'Units per minute per user'\"}}")
        return httpx.Response(200, json={"emailAddress": "madhu@evamfinance.com", "historyId": "9"})

    g = GoogleMail("id", "secret", http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
                   min_interval_s=0, backoff_s=0)
    assert (await g.profile("acc"))["historyId"] == "9" and calls["n"] == 3

    always = GoogleMail("id", "secret", http=httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(429, text="Too Many Requests"))), min_interval_s=0, backoff_s=0)
    with pytest.raises(RateLimitedError):
        await always.profile("acc")

    # In the reader: the pass pauses, everything stays owed, no retry is used up.
    google = FakeGoogle("madhu@evamfinance.com", _three_threads())
    google.added = ["t0", "t1", "t2"]
    real_thread = google.thread
    google.limited = True

    async def thread(access, tid):
        if google.limited:
            raise RateLimitedError("Gmail asked PRISM to slow down (403, per-user quota)")
        return await real_thread(access, tid)
    google.thread = thread
    reg = FakeRegister([ACME])
    reader = mailr.MailReader(MailStore(str(tmp_path / "mail.json")), google, Extractor("stub"),
                              reg.firms_fn, reg.subject_fn, reg.file_fn, reg.intel_fn,
                              mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS), ["EVAM"])
    _connected(reader, "madhu@evamfinance.com")
    for _ in range(4):
        await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    rec = reader.store.mailbox("EVAM", "madhu@evamfinance.com")
    assert reg.filed == [] and set(rec["retry"].values()) == {0} and len(rec["retry"]) == 3
    assert "slow down" in rec["error"] and rec["counts"]["errors"] == 4
    google.limited = False
    await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert len(reg.filed) == 3 and rec["error"] is None


# --------------------------------------------------------------------------- #
# A Drive laid out by KIND of document first ("Client and related")
# --------------------------------------------------------------------------- #
OXYZO = Firm(id="e-oxyzo", name="Oxyzo", legal_name="Oxyzo Financial Services Private Limited")
AXEL = Firm(id="e-axel", name="Axel Renewables", legal_name="Axel Renewables Private Limited")
MFT = Firm(id="e-mft", name="MFT", legal_name="MFT Energy Private Limited", code="MFT")
HYWORTH = Firm(id="e-hyworth", name="Hyworth", legal_name="Hyworth Private Limited")
WOG = Firm(id="e-wog", name="WOG", legal_name="WOG Technologies Private Limited", code="WOG")


def _type_first_tree(owner: str) -> FakeDrive:
    d = FakeDrive(owner)
    d.add(None, "CLIENTSROOT01", "Client and related", FOLDER)
    d.add("CLIENTSROOT01", "TNDA", "NDA's", FOLDER)
    d.add("TNDA", "TNDAOXY", "Oxyzo", FOLDER)
    d.add("TNDAOXY", "x-oxynda", "Oxyzo NDA signed.pdf", data=b"%PDF oxyzo nda")
    d.add("TNDA", "TNDAAXEL", "Axel Renewables 60MW NDA", FOLDER)
    d.add("TNDAAXEL", "x-axelnda", "signed copy.pdf", data=b"%PDF axel nda")
    d.add("CLIENTSROOT01", "TMAND", "Mandate letters", FOLDER)
    d.add("TMAND", "TMANDOXY", "Oxyzo", FOLDER)
    d.add("TMANDOXY", "x-oxymand", "Mandate.pdf", data=b"%PDF oxyzo mandate")
    d.add("CLIENTSROOT01", "TCREDIT", "Credit Notes", FOLDER)
    d.add("TCREDIT", "TCREDFINAL", "Final Credit Notes", FOLDER)
    d.add("TCREDFINAL", "x-mft", "MFT.docx", data=b"docx mft")
    d.add("TCREDFINAL", "x-hyworth", "Hyworth.docx", data=b"docx hyworth")
    d.add("TCREDFINAL", "x-unknown", "Aapaavani.docx", data=b"docx aapaavani")
    d.add("CLIENTSROOT01", "TMOM", "MOM", FOLDER)
    d.add("TMOM", "x-mom", "Oxyzo kickoff MOM.pdf", data=b"%PDF oxyzo mom")
    d.add("CLIENTSROOT01", "TFORMATS", "Legal Documents-Formats", FOLDER)
    d.add("TFORMATS", "x-format", "NDA template.docx", data=b"docx template")
    d.add("CLIENTSROOT01", "TCHETAN", "Chetan", FOLDER)
    d.add("TCHETAN", "x-chetan", "working.xlsx", data=b"xlsx")
    d.add("CLIENTSROOT01", "TPROG", "Progressed Deals", FOLDER)
    d.add("TPROG", "TSYND", "Syndication", FOLDER)
    d.add("TSYND", "TSYNDWOG", "WOG", FOLDER)
    d.add("TSYNDWOG", "x-wogts", "Term sheet v2.pdf", data=b"%PDF wog ts")
    return d


@pytest.mark.asyncio
async def test_a_drive_laid_out_by_kind_of_document_is_read_company_by_company(tmp_path):
    drive, ingest = _type_first_tree("prateek@evamfinance.com"), FakeIngest()
    store = MailStore(str(tmp_path / "mail.json"))
    dr = driver.DriveReader(store, DriveGoogle("x", {}), drive,
                            FakeRegister([ACME, OXYZO, AXEL, MFT, HYWORTH, WOG]).firms_fn, ingest,
                            driver.DriveConfig(), ["EVAM"])
    await dr.connect("EVAM", "prateek@evamfinance.com", "c", "CLIENTSROOT01")
    stats = await dr.run_drive("EVAM", "prateek@evamfinance.com")
    got = {c["filename"]: (c["entity_id"], c["section"]) for c in ingest.calls}
    assert got == {
        "Oxyzo NDA signed.pdf": ("e-oxyzo", "deal"),        # NDA's / Oxyzo
        "signed copy.pdf": ("e-axel", "deal"),              # NDA's / Axel Renewables 60MW NDA
        "Mandate.pdf": ("e-oxyzo", "deal"),                 # Mandate letters / Oxyzo
        "MFT.docx": ("e-mft", "cam"),                       # Credit Notes / …, named by company code
        "Hyworth.docx": ("e-hyworth", "cam"),               # … named by company name
        "Oxyzo kickoff MOM.pdf": ("e-oxyzo", "meet"),       # MOM, company in the file name
        "Term sheet v2.pdf": ("e-wog", "deal"),             # Progressed Deals / Syndication / WOG
    }, got
    waiting = {e["name"]: e for e in dr.queue("EVAM")}
    assert set(waiting) == {"Aapaavani.docx", "Chetan"}
    assert waiting["Aapaavani.docx"]["kind"] == "file"
    assert waiting["Aapaavani.docx"]["path"] == "Credit Notes/Final Credit Notes/Aapaavani.docx"
    assert waiting["Chetan"]["kind"] == "folder"
    assert stats["skipped"].get("not a customer folder") == 1, "the formats folder"

    # A person says which company the unnamed file is; it is filed on the next read.
    aap = Firm(id="e-aap", name="Aapaavani Energy")
    dr._firms = FakeRegister([ACME, OXYZO, AXEL, MFT, HYWORTH, WOG, aap]).firms_fn  # noqa: SLF001
    await dr.map_folder("EVAM", "x-unknown", "e-aap", by="prateek@evamfinance.com")
    await dr.run_drive("EVAM", "prateek@evamfinance.com")
    assert any(c["filename"] == "Aapaavani.docx" and c["entity_id"] == "e-aap" for c in ingest.calls)


# --------------------------------------------------------------------------- #
# The proposed standard: Shared drive / "Legal Name [CODE]" / the seven folders
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name,folders,want", [
    ("scan.pdf", ["01 KYC & Constitutional"], "kyc"),
    ("scan.pdf", ["02 Financials", "FY25"], "fin"),
    ("scan.pdf", ["03 Banking & Debt"], "bank"),
    ("scan.pdf", ["04 Compliance & Bureau"], "fin"),
    ("scan.pdf", ["05 Project & Technical"], "proj"),
    ("scan.pdf", ["06 Deal Documents"], "deal"),
    ("notes.pdf", ["07 Other"], None),
    ("HDFC statement Apr-Sep.pdf", ["07 Other"], "bank"),
])
def test_the_standards_seven_folders_map_exactly(name, folders, want):
    assert section_for(name, folders) == want


@pytest.mark.asyncio
async def test_the_standard_layout_files_everything_with_no_queue(tmp_path):
    sri = Firm(id="e-sri", name="Srichakra Polymers", legal_name="Srichakra Polymers Private Limited",
               code="SRIPOLY")
    acme = Firm(id="e-acme", name="Acme Solar", legal_name="Acme Solar Private Limited", code="ACMESOLAR")
    d = FakeDrive("ravi@evamfinance.com")
    d.add(None, "SHAREDROOT001", "PRISM Clients", FOLDER)
    d.add("SHAREDROOT001", "CACME", "Acme Solar Pvt Ltd [ACMESOLAR]", FOLDER)
    d.add("CACME", "CACME06", "06 Deal Documents", FOLDER)
    d.add("CACME06", "x-ts", "Term sheet v2 signed.pdf", data=b"%PDF ts")
    d.add("SHAREDROOT001", "GSRI", "Srichakra Group [SRICHAKRA]", FOLDER)
    d.add("GSRI", "CSRI", "Srichakra Polymers [SRIPOLY]", FOLDER)
    d.add("CSRI", "CSRI02", "02 Financials", FOLDER)
    d.add("CSRI02", "x-fy", "Audited financials FY25.pdf", data=b"%PDF fy25")
    d.add("SHAREDROOT001", "TPL", "_Templates", FOLDER)
    d.add("TPL", "x-tpl", "NDA format.docx", data=b"docx")
    ingest = FakeIngest()
    dr = driver.DriveReader(MailStore(str(tmp_path / "mail.json")), DriveGoogle("x", {}), d,
                            FakeRegister([acme, sri]).firms_fn, ingest, driver.DriveConfig(), ["EVAM"])
    await dr.connect("EVAM", "ravi@evamfinance.com", "c", "SHAREDROOT001")
    await dr.run_drive("EVAM", "ravi@evamfinance.com")
    got = {c["filename"]: (c["entity_id"], c["section"]) for c in ingest.calls}
    assert got == {"Term sheet v2 signed.pdf": ("e-acme", "deal"),
                   "Audited financials FY25.pdf": ("e-sri", "fin")}
    assert dr.queue("EVAM") == [], "the group's own folder has no files here, so nothing waits"
    assert driver.match_folder("Acme Solar Pvt Ltd [ACMESOLAR]", [acme, sri]).confidence == 0.95


# --------------------------------------------------------------------------- #
# Not a customer conversation: kept out of the review queue
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("sender,subject,text,why", [
    ("Shashi <shashivh@gmail.com>", "(no subject)",
     "Can we meet on Monday to look at the flat in Whitefield?",
     "personal address, no company named"),
    ("Termius <team@termius.com>", "Your Termius Trial Expires Soon",
     "Check this guide on how to avoid disruptions at the trial's end.", "automated sender"),
    ("Gmail <32.mrtviylzo5@forwarding.example>", "Forwarding confirmation",
     "This message was automatically generated by Gmail. Please confirm.", "automated sender"),
    ("Acme Cloud <sales@acmecloud.io>", "Welcome to Acme Cloud", "Your workspace is ready, start here.",
     "service or marketing mail"),
])
@pytest.mark.asyncio
async def test_personal_and_service_mail_naming_no_company_stays_out_of_the_queue(tmp_path, sender, subject,
                                                                                    text, why):
    raw = _thread("tx", _msg("mx", sender, "shashikanth@evamfinance.com", D0, subject, text,
                             rfc=f"<{abs(hash(subject))}@x>"))
    google = FakeGoogle("shashikanth@evamfinance.com", {"tx": raw})
    google.added = ["tx"]
    reg = FakeRegister([ACME])
    reader = mailr.MailReader(MailStore(str(tmp_path / "mail.json")), google, Extractor("stub"),
                              reg.firms_fn, reg.subject_fn, reg.file_fn, reg.intel_fn,
                              mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS), ["EVAM"])
    _connected(reader, "shashikanth@evamfinance.com")
    stats = await reader.run_mailbox("EVAM", "shashikanth@evamfinance.com")
    assert stats["skipped"].get(why) == 1, stats["skipped"]
    assert reader.queue("EVAM") == [] and reg.filed == []


@pytest.mark.asyncio
async def test_a_promoter_writing_from_gmail_who_names_the_company_is_still_filed(tmp_path):
    raw = _thread("tg", _msg("mg", "Ravi Shah <ravishah1972@gmail.com>", "madhu@evamfinance.com", D0,
                             "Acme Solar - term loan papers",
                             "Sending the Acme Solar audited accounts tomorrow.",
                             rfc="<promoter@gmail.com>"))
    google = FakeGoogle("madhu@evamfinance.com", {"tg": raw})
    google.added = ["tg"]
    reg = FakeRegister([ACME])
    reader = mailr.MailReader(MailStore(str(tmp_path / "mail.json")), google, Extractor("stub"),
                              reg.firms_fn, reg.subject_fn, reg.file_fn, reg.intel_fn,
                              mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS), ["EVAM"])
    _connected(reader, "madhu@evamfinance.com")
    await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert len(reg.filed) == 1 and reg.filed[0][1]["subject_id"] == "e-acme"
