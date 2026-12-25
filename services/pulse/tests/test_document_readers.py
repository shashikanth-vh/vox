"""Documents the readers find: e-mail attachments and each analyst's customer folders in
Drive, both handed to the Register's ingest door (one copy per company).

Google is faked. The ingest door is a fake in the unit tests (it records what it was
handed and answers like the Register) and the real Register in the last test."""

from __future__ import annotations

import base64
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from evam_register_client.errors import ConflictError as RegisterConflict

from app.docs.classify import keep_reason, section_for
from app.drive import reader as driver
from app.drive.google import FOLDER, folder_id_from
from app.mail import reader as mailr
from app.mail.extract import Extractor
from app.mail.match import Firm
from app.mail.store import MailStore
from tests.test_mailbox import INTERNAL, LABELS, FakeGoogle, FakeRegister, _b64, _connected

D0 = datetime(2026, 10, 2, 9, 0, tzinfo=UTC)
ACME = Firm(id="e-acme", name="Acme Solar", legal_name="Acme Solar Private Limited",
            domains=["acmesolar.in"], code="ACMESOLAR")
BETA = Firm(id="e-beta", name="Beta Power", legal_name="Beta Power Limited")


# --------------------------------------------------------------------------- #
# Where a file goes, and which files are kept
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name,folders,want", [
    ("FY25 Audited Financials.pdf", [], "fin"),
    ("HDFC bank statement Apr-Sep.pdf", [], "bank"),
    ("GSTR-3B Mar26.pdf", [], "fin"),
    ("GST registration certificate.pdf", [], "kyc"),
    ("Director PAN - Ravi.jpg", [], "prom"),
    ("DPR 50MW Jodhpur.pdf", [], "proj"),
    ("Term Sheet v3.docx", [], "deal"),
    ("scan_0012.pdf", ["Banking"], "bank"),
    ("scan_0012.pdf", ["KYC", "Directors"], "kyc"),
    ("random notes.pdf", [], None),
])
def test_a_file_goes_to_the_folder_its_drive_folder_or_name_says(name, folders, want):
    assert section_for(name, folders) == want


def test_documents_and_real_images_are_kept_logos_and_invites_are_not():
    assert keep_reason("FY25.pdf", "application/pdf", 200_000) is None
    assert keep_reason("CMA.xlsx", "", 50_000) is None
    assert keep_reason("bundle.zip", "application/zip", 9_000_000) is None
    assert keep_reason("aadhaar front.jpg", "image/jpeg", 450_000) is None
    assert keep_reason("logo.png", "image/png", 450_000, inline=True) == "inline image"
    assert keep_reason("icon.png", "image/png", 4_000) == "small image"
    assert keep_reason("invite.ics", "text/calendar", 2_000) == "not a document"
    assert keep_reason("huge.pdf", "application/pdf", 80 * 1024 * 1024) == "too large"


# --------------------------------------------------------------------------- #
# E-mail attachments
# --------------------------------------------------------------------------- #
PDF = b"%PDF-1.4 FY25 audited financials of Acme"


def _att_msg(mid: str, rfc: str, when: datetime) -> dict[str, Any]:
    headers = [{"name": "From", "value": "Ravi Shah <ravi@acmesolar.in>"},
               {"name": "To", "value": "madhu@evamfinance.com"},
               {"name": "Date", "value": when.strftime("%a, %d %b %Y %H:%M:%S +0000")},
               {"name": "Subject", "value": "Audited financials FY25"},
               {"name": "Message-ID", "value": rfc}]
    return {"id": mid, "threadId": "t-" + mid, "labelIds": ["INBOX"],
            "internalDate": str(int(when.timestamp() * 1000)), "snippet": "PFA",
            "payload": {"mimeType": "multipart/mixed", "headers": headers, "parts": [
                {"mimeType": "text/plain", "body": {"data": _b64("Hi Madhu, PFA the audited "
                                                                  "financials for FY25.")}},
                {"mimeType": "application/pdf", "filename": "FY25 Audited.pdf",
                 "headers": [{"name": "Content-Disposition", "value": "attachment"}],
                 "body": {"attachmentId": "ATT-" + mid, "size": len(PDF)}},
                {"mimeType": "image/png", "filename": "logo.png",
                 "headers": [{"name": "Content-Disposition", "value": "inline"},
                             {"name": "Content-ID", "value": "<logo>"}],
                 "body": {"attachmentId": "LOGO-" + mid, "size": 9000}},
                {"mimeType": "text/calendar", "filename": "invite.ics",
                 "body": {"data": base64.urlsafe_b64encode(b"BEGIN:VCALENDAR").decode()}},
            ]}}


class AttGoogle(FakeGoogle):
    def __init__(self, mailbox: str, threads: dict[str, dict[str, Any]]) -> None:
        super().__init__(mailbox, threads)
        self.fetched: list[str] = []

    async def attachment(self, access: str, message_id: str, attachment_id: str) -> bytes:
        self.fetched.append(attachment_id)
        return PDF


class FakeIngest:
    """Answers like the Register: 'seen' for a source it holds, 'duplicate' for bytes it
    holds under the company, else 'new'."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.refs: dict[str, str] = {}
        self.bytes: dict[tuple[str, bytes], str] = {}
        self.fail_next = 0
        self.conflict_next = 0

    async def __call__(self, tenant: str, entity_id: str, content: bytes, filename: str,
                       mime: str, fields: dict[str, Any]) -> dict[str, Any]:
        if self.fail_next:
            self.fail_next -= 1
            raise RuntimeError("register unavailable")
        if self.conflict_next:
            self.conflict_next -= 1
            raise RegisterConflict("This source item is already filed for another company.")
        self.calls.append({"entity_id": entity_id, "filename": filename, "mime": mime,
                           "size": len(content), **fields})
        ref = fields["source_ref"]
        if ref in self.refs:
            return {"outcome": "seen", "document": {"id": self.refs[ref]}}
        doc = self.bytes.get((entity_id, content))
        outcome = "duplicate" if doc else "new"
        doc = doc or f"doc-{len(self.bytes) + 1}"
        self.bytes[(entity_id, content)] = doc
        self.refs[ref] = doc
        return {"outcome": outcome, "document": {"id": doc}}


def _reader(tmp_path, google, register, ingest, store=None) -> mailr.MailReader:
    store = store or MailStore(str(tmp_path / "mail.json"))
    config = mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS)
    return mailr.MailReader(store, google, Extractor("stub"), register.firms_fn, register.subject_fn,
                            register.file_fn, register.intel_fn, config, ["EVAM"],
                            add_domain=register.add_domain, ingest=ingest)


@pytest.mark.asyncio
async def test_a_filed_conversations_attachment_goes_to_the_register_once(tmp_path):
    raw = {"id": "ta", "messages": [_att_msg("ma", "<fy25@acmesolar.in>", D0)]}
    google = AttGoogle("madhu@evamfinance.com", {"ta": raw})
    google.added = ["ta"]
    reg, ingest = FakeRegister([ACME, BETA]), FakeIngest()
    reader = _reader(tmp_path, google, reg, ingest)
    _connected(reader, "madhu@evamfinance.com")
    stats = await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert stats["filed"] == 1, stats
    assert stats["documents"] == {"new": 1, "left out": 2}, "the logo and the invite are left out"
    [call] = ingest.calls
    assert call["entity_id"] == "e-acme" and call["filename"] == "FY25 Audited.pdf"
    assert call["kind"] == "email" and call["section"] == "fin"
    assert call["meta"]["subject"] == "Audited financials FY25"
    assert call["meta"]["from"] == "ravi@acmesolar.in"
    assert call["source_ref"].startswith("email:")

    # The same message in a colleague's mailbox: same Message-ID, so the conversation is
    # already filed and its attachment already handed over — nothing is fetched.
    other = {"id": "tb", "messages": [dict(_att_msg("mb", "<fy25@acmesolar.in>", D0), id="mb")]}
    g2 = AttGoogle("divya@evamfinance.com", {"tb": other})
    g2.added = ["tb"]
    reader.google = g2
    _connected(reader, "divya@evamfinance.com")
    s2 = await reader.run_mailbox("EVAM", "divya@evamfinance.com")
    assert s2["skipped"].get("already filed") == 1
    assert g2.fetched == [] and len(ingest.calls) == 1


@pytest.mark.asyncio
async def test_an_attachment_the_register_refused_is_retried_next_pass(tmp_path):
    raw = {"id": "ta", "messages": [_att_msg("ma", "<retry@acmesolar.in>", D0)]}
    google = AttGoogle("madhu@evamfinance.com", {"ta": raw})
    google.added = ["ta"]
    reg, ingest = FakeRegister([ACME]), FakeIngest()
    ingest.fail_next = 1
    reader = _reader(tmp_path, google, reg, ingest)
    _connected(reader, "madhu@evamfinance.com")
    s1 = await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert s1["filed"] == 1 and s1["errors"] == 1 and s1["documents"].get("failed") == 1
    rec = reader.store.mailbox("EVAM", "madhu@evamfinance.com")
    assert "ta" in rec["retry"], "the thread is retried for the file it still owes"
    s2 = await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert s2["documents"].get("new") == 1 and s2["errors"] == 0
    assert len(reg.filed) == 1, "the conversation is not filed twice"
    assert "ta" not in rec["retry"]


@pytest.mark.asyncio
async def test_an_attachment_filed_for_another_company_is_counted_not_retried(tmp_path):
    raw = {"id": "ta", "messages": [_att_msg("ma", "<elsewhere@acmesolar.in>", D0)]}
    google = AttGoogle("madhu@evamfinance.com", {"ta": raw})
    google.added = ["ta"]
    reg, ingest = FakeRegister([ACME]), FakeIngest()
    ingest.conflict_next = 1
    reader = _reader(tmp_path, google, reg, ingest)
    _connected(reader, "madhu@evamfinance.com")
    s1 = await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert s1["errors"] == 0 and s1["documents"].get("on another company") == 1, s1
    rec = reader.store.mailbox("EVAM", "madhu@evamfinance.com")
    assert "ta" not in rec.get("retry", {}), "a 409 is an answer, not a fault to retry"


@pytest.mark.asyncio
async def test_a_mailbox_connected_before_attachments_files_them_once(tmp_path):
    raw = {"id": "ta", "messages": [_att_msg("ma", "<old@acmesolar.in>", D0)]}
    google = AttGoogle("madhu@evamfinance.com", {"ta": raw})
    reg, ingest = FakeRegister([ACME]), FakeIngest()
    reader = _reader(tmp_path, google, reg, ingest)
    _connected(reader, "madhu@evamfinance.com", since="2026-01-01")
    rec = reader.store.mailbox("EVAM", "madhu@evamfinance.com")
    rec["backfill"]["done"] = True
    rec.pop("att_backfill", None)          # connected under the previous release
    from app.mail.threads import parse_thread
    key = parse_thread(raw).key
    reader.store.put_conversation("EVAM", key, {"entity_id": "e-acme", "entity_name": "Acme Solar",
                                                "last_message_id": "ma", "filed_at": time.time(),
                                                "last_message_rfc": "<old@acmesolar.in>"})
    stats = await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert stats["documents"].get("new") == 1 and not reg.filed, "attachments only, no re-filing"
    assert rec["att_backfill"]["done"] is True
    again = await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert again["documents"] == {} and len(ingest.calls) == 1


# --------------------------------------------------------------------------- #
# Drive
# --------------------------------------------------------------------------- #
def test_a_folder_link_or_id_names_the_folder():
    assert folder_id_from("https://drive.google.com/drive/folders/1AbCdEfGhIjKlMn?usp=sharing") \
        == "1AbCdEfGhIjKlMn"
    assert folder_id_from("https://drive.google.com/open?id=1AbCdEfGhIjKlMn") == "1AbCdEfGhIjKlMn"
    assert folder_id_from("1AbCdEfGhIjKlMn") == "1AbCdEfGhIjKlMn"
    assert folder_id_from("my clients") == ""


@pytest.mark.parametrize("name,want,conf", [
    ("Acme Solar", "e-acme", 0.95),
    ("Acme Solar Pvt Ltd", "e-acme", 0.95),
    ("ACMESOLAR", "e-acme", 0.95),
    ("Acme Solar - 50MW Jodhpur", "e-acme", 0.80),
    ("Beta Power", "e-beta", 0.95),
    ("Gamma Steel", None, None),
])
def test_a_customer_folder_is_matched_to_the_company_it_is_named_after(name, want, conf):
    m = driver.match_folder(name, [ACME, BETA])
    assert (m.firm.id if m else None) == want
    if conf:
        assert m.confidence == conf


class FakeDrive:
    """A Drive tree: id -> item, and parent -> children."""

    def __init__(self, owner: str) -> None:
        self.owner = owner
        self.items: dict[str, dict[str, Any]] = {}
        self.kids: dict[str, list[str]] = {}
        self.bytes: dict[str, bytes] = {}
        self.downloads: list[str] = []

    def add(self, parent: str | None, fid: str, name: str, mime: str = "application/pdf",
            data: bytes = b"", md5: str | None = None, version: int = 1) -> None:
        self.items[fid] = {"id": fid, "name": name, "mimeType": mime, "version": str(version),
                           "md5Checksum": md5 if md5 is not None else (
                               None if mime.startswith("application/vnd.google-apps")
                               else f"md5-{fid}-{version}"),
                           "size": str(len(data)), "webViewLink": f"https://drive/{fid}",
                           "modifiedTime": "2026-10-01T10:00:00Z"}
        self.bytes[fid] = data
        if parent:
            self.kids.setdefault(parent, []).append(fid)

    async def aclose(self) -> None:
        pass

    async def whoami(self, access):
        return {"emailAddress": self.owner}

    async def file(self, access, fid):
        if fid not in self.items:
            raise driver.GoogleError("not found")
        return self.items[fid]

    async def children(self, access, fid, *, drive_id=None):
        return [self.items[k] for k in self.kids.get(fid, [])]

    async def content(self, access, item):
        self.downloads.append(item["id"])
        if item["mimeType"] == "application/vnd.google-apps.document":
            return self.bytes[item["id"]], item["name"] + ".pdf", "application/pdf"
        return self.bytes[item["id"]], item["name"], item["mimeType"]


class DriveGoogle(FakeGoogle):
    async def exchange_code(self, code, redirect_uri="postmessage", *, scope="", what=""):
        return {"access_token": "acc", "refresh_token": "r-" + code,
                "scope": "https://www.googleapis.com/auth/drive.readonly"}


def _tree(owner: str) -> FakeDrive:
    d = FakeDrive(owner)
    d.add(None, "ROOT1234567", "Clients", FOLDER)
    d.add("ROOT1234567", "F-acme", "Acme Solar", FOLDER)
    d.add("F-acme", "F-fin", "Financials", FOLDER)
    d.add("F-fin", "x-fy25", "FY25.pdf", data=b"%PDF fy25")
    d.add("F-acme", "x-note", "Call notes", "application/vnd.google-apps.document",
          data=b"%PDF exported doc")
    d.add("F-acme", "x-form", "Survey", "application/vnd.google-apps.form")
    d.add("ROOT1234567", "F-gamma", "Gamma Steel", FOLDER)
    d.add("F-gamma", "x-g1", "Bank statement.pdf", data=b"%PDF gamma bank")
    d.add("ROOT1234567", "x-loose", "loose.pdf", data=b"%PDF loose")
    return d


async def _connected_drive(tmp_path, drive: FakeDrive, firms: list[Firm], ingest):
    store = MailStore(str(tmp_path / "mail.json"))
    reg = FakeRegister(firms)
    dr = driver.DriveReader(store, DriveGoogle(drive.owner, {}), drive, reg.firms_fn, ingest,
                            driver.DriveConfig(), ["EVAM"])
    await dr.connect("EVAM", drive.owner, "code1",
                     "https://drive.google.com/drive/folders/ROOT1234567")
    return dr


@pytest.mark.asyncio
async def test_drive_files_each_customer_folder_and_queues_the_unknown_one(tmp_path):
    drive, ingest = _tree("ravi@evamfinance.com"), FakeIngest()
    dr = await _connected_drive(tmp_path, drive, [ACME, BETA], ingest)
    stats = await dr.run_drive("EVAM", "ravi@evamfinance.com")
    assert (stats["folders"], stats["mapped"], stats["waiting"]) == (2, 1, 2)
    by_name = {c["filename"]: c for c in ingest.calls}
    assert set(by_name) == {"FY25.pdf", "Call notes.pdf"}, "the Form is not a document"
    fy = by_name["FY25.pdf"]
    assert fy["entity_id"] == "e-acme" and fy["kind"] == "drive" and fy["section"] == "fin"
    assert fy["item_key"] == "drive:x-fy25" and fy["source_ref"] == "drive:x-fy25:md5-x-fy25-1"
    assert fy["meta"]["path"] == "Clients/Acme Solar/Financials"
    assert by_name["Call notes.pdf"]["source_ref"] == "drive:x-note:v1"
    assert "x-loose" not in drive.downloads, "a loose file naming no company is not filed"
    waiting = {e["name"]: e for e in dr.queue("EVAM")}
    assert waiting["Gamma Steel"]["kind"] == "folder"
    assert waiting["Gamma Steel"]["owner"] == "ravi@evamfinance.com"
    assert waiting["loose.pdf"]["kind"] == "file", "it waits for a person to say which company"

    # The next pass downloads nothing: every file is at the version it was filed at.
    drive.downloads.clear()
    again = await dr.run_drive("EVAM", "ravi@evamfinance.com")
    assert drive.downloads == [] and again["documents"] == {"seen": 2}

    # An edited file is handed over again, as a new revision of the same item.
    drive.add(None, "x-fy25", "FY25.pdf", data=b"%PDF fy25 restated", version=2)
    await dr.run_drive("EVAM", "ravi@evamfinance.com")
    last = ingest.calls[-1]
    assert last["item_key"] == "drive:x-fy25" and last["source_ref"] == "drive:x-fy25:md5-x-fy25-2"

    # A person maps the waiting folder; its files are filed on the next read.
    gamma = Firm(id="e-gamma", name="Gamma Steel Works")
    dr._firms = FakeRegister([ACME, BETA, gamma]).firms_fn  # noqa: SLF001
    await dr.map_folder("EVAM", "F-gamma", "e-gamma", by="divya@evamfinance.com")
    assert [e["name"] for e in dr.queue("EVAM")] == ["loose.pdf"]
    await dr.run_drive("EVAM", "ravi@evamfinance.com")
    g = [c for c in ingest.calls if c["filename"] == "Bank statement.pdf"]
    assert g and g[0]["entity_id"] == "e-gamma" and g[0]["section"] == "bank"


@pytest.mark.asyncio
async def test_drive_counts_what_is_too_deep_and_what_waits_for_the_next_pass(tmp_path):
    """A subfolder past the depth and files past the pass's budget are not read — and
    counted with the reason, never left out in silence."""
    drive, ingest = _tree("ravi@evamfinance.com"), FakeIngest()
    drive.add("F-fin", "F-deep", "Archive", FOLDER)
    drive.add("F-deep", "x-deep", "FY19.pdf", data=b"%PDF fy19")
    drive.add("F-acme", "x-more", "Sanction letter.pdf", data=b"%PDF sanction")
    dr = await _connected_drive(tmp_path, drive, [ACME, BETA], ingest)
    dr.config = driver.DriveConfig(max_depth=1, max_files_per_run=2)
    stats = await dr.run_drive("EVAM", "ravi@evamfinance.com")
    assert stats["skipped"]["subfolder deeper than 1 levels, not read"] == 1
    assert stats["skipped"]["past this pass's 2 files, read next pass"] == 1
    assert stats["files"] == 2 and "x-deep" not in drive.downloads


@pytest.mark.asyncio
async def test_drive_refuses_another_account_and_a_non_folder(tmp_path):
    drive = _tree("ravi@evamfinance.com")
    store = MailStore(str(tmp_path / "mail.json"))
    dr = driver.DriveReader(store, DriveGoogle("x", {}), drive, FakeRegister([ACME]).firms_fn,
                            FakeIngest(), driver.DriveConfig(), ["EVAM"])
    with pytest.raises(driver.DriveError, match="signed in as divya"):
        await dr.connect("EVAM", "divya@evamfinance.com", "c", "ROOT1234567")
    with pytest.raises(driver.DriveError, match="not a folder"):
        drive.add("ROOT1234567", "FILE1234567890", "brochure.pdf", data=b"%PDF b")
        await dr.connect("EVAM", "ravi@evamfinance.com", "c",
                         "https://drive.google.com/open?id=FILE1234567890")
    with pytest.raises(driver.DriveError, match="cannot be opened"):
        await dr.connect("EVAM", "ravi@evamfinance.com", "c", "NOSUCHFOLDER123")
    sealed = store.tenant("EVAM").get("drives", {})
    assert sealed == {}


@pytest.mark.asyncio
async def test_a_dead_drive_token_asks_for_a_reconnect(tmp_path):
    drive, ingest = _tree("ravi@evamfinance.com"), FakeIngest()
    dr = await _connected_drive(tmp_path, drive, [ACME], ingest)
    dr.google.dead = True
    await dr.run_drive("EVAM", "ravi@evamfinance.com")
    st = dr.status("EVAM", "ravi@evamfinance.com")
    assert st["status"] == "reconnect" and "Reconnect" in st["error"]
    assert "token" not in st


# --------------------------------------------------------------------------- #
# End to end: the real Register keeps one copy across e-mail and Drive
# --------------------------------------------------------------------------- #
H = {"X-Tenant": "EVAM"}


@pytest.mark.asyncio
async def test_the_same_file_from_email_and_drive_is_one_document_in_the_register(pulse, register_direct):
    code = f"DOC{uuid.uuid4().hex[:6].upper()}"
    ent = (await register_direct.post("/v1/entities", json={
        "code": code, "legal_name": f"Acme Solar {code} Private Limited",
        "display_name": f"Acme Solar {code}"})).json()
    app = pulse._transport.app  # noqa: SLF001 - the test reaches the app the fixture built
    ingest = app.state.mail_reader._ingest  # noqa: SLF001 - the real door, as wired
    body = f"%PDF-1.4 {code} audited".encode()
    a = await ingest("EVAM", ent["id"], body, "FY25 Audited.pdf", "application/pdf", {
        "kind": "email", "source_ref": f"email:{code}:1", "account": "madhu@evamfinance.com",
        "section": "fin", "meta": {"subject": "Audited", "from": "cfo@x.in"}})
    b = await ingest("EVAM", ent["id"], body, "Audited FY25.pdf", "application/pdf", {
        "kind": "drive", "source_ref": f"drive:{code}:v1", "item_key": f"drive:{code}",
        "account": "ravi@evamfinance.com", "section": "fin",
        "meta": {"path": f"Clients/Acme Solar {code}/Financials"}})
    assert (a["outcome"], b["outcome"]) == ("new", "duplicate")
    assert a["document"]["id"] == b["document"]["id"]
    rows = (await register_direct.get(f"/v1/entities/{ent['id']}/documents")).json()
    rows = rows if isinstance(rows, list) else rows["items"]
    assert len(rows) == 1 and rows[0]["section"] == "fin"
    assert {s["kind"] for s in rows[0]["meta"]["sources"]} == {"email", "drive"}
    r = await pulse.get("/v1/drive/me", headers={**H, "X-User-Email": "ravi@evamfinance.com"})
    assert r.status_code == 200 and r.json()["connected"] is False
    r = await pulse.post("/v1/drive/connect", json={"code": "x", "folder": "ROOT1234567"},
                         headers={**H, "X-User-Email": "ravi@evamfinance.com"})
    assert r.status_code == 503 and "PULSE_GOOGLE_CLIENT_ID" in r.json()["message"]
    q = await pulse.get("/v1/drive/queue", headers={**H, "X-User-Email": "ravi@evamfinance.com"})
    assert q.status_code == 200 and q.json()["total"] == 0

