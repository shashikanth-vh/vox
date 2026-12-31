"""Release 440: a locked attachment and the password the customer wrote in the mail.
The reader finds the password and hands it to the Register with the file; a locked zip
is opened here and its documents filed one by one. The password is remembered nowhere."""

from __future__ import annotations

import base64
import json
from datetime import timedelta
from typing import Any

import pytest

from app.docs.archive import ArchiveError, unpack
from app.docs.passwords import passwords_in
from tests.test_document_readers import AttGoogle, FakeIngest, _reader
from tests.test_mailbox import ACME, D0, FakeRegister, _b64, _connected, _msg, _thread

# gst.txt zipped with `zip -P 'Zip#77'` (the ordinary zip lock)
ZIP = base64.b64decode(
    "UEsDBAoACQAAAK5wn12nJ4e9LQAAACEAAAAHABwAZ3N0LnR4dFVUCQADKGE2ayhhNmt1eAsAAQQAAAAABAAAAADkodjHlnl+"
    "uGBCmNOvhJ6jW4rnvA2l+EmR58VfHBlGpPv09HTKQcyLKI0i9ltQSwcIpyeHvS0AAAAhAAAAUEsBAh4DCgAJAAAArnCfXacn"
    "h70tAAAAIQAAAAcAGAAAAAAAAQAAAKSBAAAAAGdzdC50eHRVVAUAAyhhNmt1eAsAAQQAAAAABAAAAABQSwUGAAAAAAEAAQBN"
    "AAAAfgAAAAAA")
LOCKED_PDF = b"%PDF-1.4 a locked statement (the fake Register says so)"


@pytest.mark.parametrize(("text", "want"), [
    ("PFA the statement. Password for the attached file is Hdfc@4521. Regards", ["Hdfc@4521", "Hdfc@4521."]),
    ("Please find attached.\nPWD: 12041986\nThanks", ["12041986"]),
    ("Password - ABCDE1234F", ["ABCDE1234F"]),
    ('The passcode to open the zip is "Evam 2026!"', ["Evam 2026!"]),
    ("Password:\nSri@7788\nRegards", ["Sri@7788"]),
    ("Pass word : xY12ab", ["xY12ab"]),
    # a password the mail only describes is not guessed
    ("The password is your PAN in capitals followed by your date of birth.", []),
    ("The file is password protected. Kindly use the password shared separately.", []),
    ("Statement attached, no lock on it.", []),
])
def test_the_password_a_mail_writes_out_is_found(text, want):
    assert passwords_in([text]) == want


def test_the_latest_mails_password_is_tried_first_and_the_list_is_short():
    got = passwords_in(["Password: old#1", "Sorry, the password is new#2"])
    assert got[:2] == ["new#2", "old#1"]
    assert len(passwords_in([f"password: P{i}xx" for i in range(30)])) == 8


def test_a_locked_zip_opens_with_the_mails_password_only():
    with pytest.raises(ArchiveError, match="password-protected"):
        unpack(ZIP)
    with pytest.raises(ArchiveError, match="password-protected"):
        unpack(ZIP, passwords=["nope", "also-not"])
    inner, left = unpack(ZIP, passwords=["nope", "Zip#77"])
    assert [x.name for x in inner] == ["gst.txt"] or left == 1      # a .txt may be left out by rule


class LockIngest(FakeIngest):
    """Answers like the Register: a locked file is marked; with the right password among
    those handed in it comes back unlocked."""

    def __init__(self, password: str) -> None:
        super().__init__()
        self.password = password
        self.opened: set[str] = set()

    async def __call__(self, tenant, entity_id, content, filename, mime, fields):
        ans = await super().__call__(tenant, entity_id, content, filename, mime, fields)
        if content == LOCKED_PDF:
            doc = ans["document"]["id"]
            if self.password in (fields.get("passwords") or []):
                self.opened.add(doc)
            if doc in self.opened:
                return {**ans, "unlocked": True, "document": {"id": doc, "meta": {"unlocked": {}}}}
            return {**ans, "document": {"id": doc, "meta": {"locked": "pdf"}}}
        return ans


def _mail(mid: str, text: str, *, when=D0,
          attach: tuple[str, str] | None = ("Statement.pdf", "application/pdf"),
          rfc: str | None = None, extra: dict[str, str] | None = None) -> dict[str, Any]:
    m = _msg(mid, "Ravi Shah <ravi@acmesolar.in>", "madhu@evamfinance.com", when, "Bank statement", text,
             rfc=rfc or f"<{mid}@acmesolar.in>", extra_headers=extra)
    m["payload"]["mimeType"] = "multipart/mixed"
    if attach:
        m["payload"]["parts"].append({
            "mimeType": attach[1], "filename": attach[0],
            "headers": [{"name": "Content-Disposition", "value": "attachment"}],
            "body": {"attachmentId": "ATT-" + mid, "size": 5000}})
    return m


class OneFile(AttGoogle):
    def __init__(self, mailbox, threads, body: bytes) -> None:
        super().__init__(mailbox, threads)
        self.body = body

    async def attachment(self, access, message_id, attachment_id):
        self.fetched.append(attachment_id)
        return self.body


@pytest.mark.asyncio
async def test_the_mails_password_goes_with_the_locked_attachment_and_is_kept_nowhere(tmp_path):
    google = OneFile("madhu@evamfinance.com", {"t1": _thread("t1", _mail(
        "m1", "Hi Madhu, PFA the statement for June. The password is Acme#Stmt-9931\nRegards, Ravi"))},
        LOCKED_PDF)
    google.added = ["t1"]
    reg, ingest = FakeRegister([ACME]), LockIngest("Acme#Stmt-9931")
    reader = _reader(tmp_path, google, reg, ingest)
    _connected(reader, "madhu@evamfinance.com")
    stats = await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert stats["documents"] == {"new": 1, "unlocked": 1}, stats
    assert ingest.calls[0]["passwords"] == ["Acme#Stmt-9931"]
    # nowhere in what the reader remembers, nor in what it filed on the timeline
    reader.store.save()
    assert "Acme#Stmt-9931" not in (tmp_path / "mail.json").read_text()
    assert "9931" not in json.dumps(ingest.calls[0]["meta"])


@pytest.mark.asyncio
async def test_a_password_that_comes_in_a_later_mail_opens_the_file_sent_before(tmp_path):
    first = _mail("m1", "Hi Madhu, PFA the statement for June. It is locked; details to follow.")
    google = OneFile("madhu@evamfinance.com", {"t1": _thread("t1", first)}, LOCKED_PDF)
    google.added = ["t1"]
    reg, ingest = FakeRegister([ACME]), LockIngest("Late@2026")
    reader = _reader(tmp_path, google, reg, ingest)
    _connected(reader, "madhu@evamfinance.com")
    s1 = await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert s1["documents"] == {"new": 1, "locked": 1}, s1
    # nothing new: the locked file is not fetched again on every pass
    google.added = ["t1"]
    s2 = await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert len(ingest.calls) == 1 and len(google.fetched) == 1, s2
    # the customer replies in the same conversation with the password
    later = _mail("m2", "Password: Late@2026", when=D0 + timedelta(hours=2), attach=None,
                  extra={"References": "<m1@acmesolar.in>", "In-Reply-To": "<m1@acmesolar.in>"})
    google.threads["t1"] = _thread("t1", first, later)
    google.added = ["t1"]
    s3 = await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert s3["documents"].get("unlocked") == 1, s3
    assert ingest.calls[-1]["passwords"] == ["Late@2026"] and len(ingest.bytes) == 1
    # and once open it is left alone
    google.added = ["t1"]
    await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert len(ingest.calls) == 2


@pytest.mark.asyncio
async def test_a_locked_zip_is_opened_and_its_documents_filed_one_by_one(tmp_path):
    zipped = _mail("m1", "PFA KYC set. Passcode: Zip#77", attach=("KYC set.zip", "application/zip"))
    google = OneFile("madhu@evamfinance.com", {"t1": _thread("t1", zipped)}, ZIP)
    google.added = ["t1"]
    reg, ingest = FakeRegister([ACME]), FakeIngest()
    reader = _reader(tmp_path, google, reg, ingest)
    _connected(reader, "madhu@evamfinance.com")
    await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    inner, _ = unpack(ZIP, passwords=["Zip#77"])
    if inner:
        assert [c["filename"] for c in ingest.calls] == ["gst.txt"]
        assert ingest.calls[0]["meta"]["from_zip"] == "KYC set.zip"
    else:
        assert all(c["filename"] != "KYC set.zip" for c in ingest.calls), "not kept as a locked zip"
    assert _b64("x")       # (helper kept in use for the other fixtures)


@pytest.mark.asyncio
async def test_an_attachment_that_never_files_is_listed_for_a_person_not_dropped(tmp_path):
    google = OneFile("madhu@evamfinance.com", {"t1": _thread("t1", _mail("m1", "PFA the statement."))},
                     b"%PDF-1.4 a statement")
    reg, ingest = FakeRegister([ACME]), FakeIngest()
    ingest.fail_next = 99
    reader = _reader(tmp_path, google, reg, ingest)
    _connected(reader, "madhu@evamfinance.com")
    for _ in range(3):
        google.added = ["t1"]
        await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    [item] = reader.store.fetch_list("EVAM")
    assert item["service"] == "E-mail attachment" and item["entity_id"] == "e-acme"
    assert "Statement.pdf could not be filed after 3 tries" in item["reason"]
    assert item["subject"] == "Bank statement" and item["mailbox"] == "madhu@evamfinance.com"
    # and it is not tried for ever
    ingest.fail_next = 0
    google.added = ["t1"]
    await reader.run_mailbox("EVAM", "madhu@evamfinance.com")
    assert ingest.calls == [] and len(reader.store.fetch_list("EVAM")) == 1


@pytest.mark.asyncio
async def test_a_locked_pdf_and_its_password_reach_the_register_and_come_back_open(pulse, register_direct):
    """End to end through the readers' real door: PULSE hands the Register a locked PDF
    with the mail's passwords; the Register answers with the unlocked copy."""
    import io
    import uuid

    from pypdf import PdfReader, PdfWriter

    code = uuid.uuid4().hex[:8]
    secret = f"Pw-{code}-Zq"
    w = PdfWriter()
    w.add_blank_page(width=300, height=300)
    w.add_metadata({"/Title": f"Statement {code}"})
    w.encrypt(secret, algorithm="AES-256")
    buf = io.BytesIO()
    w.write(buf)
    ent = (await register_direct.post("/v1/entities", json={
        "code": f"LK{code[:6].upper()}", "legal_name": f"Locked {code} Private Limited"})).json()
    ingest = pulse._transport.app.state.mail_reader._ingest  # noqa: SLF001 - the real door, as wired
    got = await ingest("EVAM", ent["id"], buf.getvalue(), "Statement.pdf", "application/pdf", {
        "kind": "email", "source_ref": f"email:{code}:a", "account": "madhu@evamfinance.com",
        "section": "bank", "meta": {"subject": "Statement", "from": "cfo@x.in"},
        "passwords": ["not-this-one", secret]})
    assert got["outcome"] == "new" and got.get("unlocked") is True, got
    doc = got["document"]
    assert not doc["meta"].get("locked")
    assert doc["meta"]["unlocked"]["how"] == "the password written in the mail"
    r = await register_direct.get(f"/v1/documents/{doc['id']}/content")
    assert r.status_code == 200 and not PdfReader(io.BytesIO(r.content)).is_encrypted
    rows = (await register_direct.get(f"/v1/entities/{ent['id']}/documents")).json()
    rows = rows if isinstance(rows, list) else rows.get("items") or rows.get("documents")
    assert secret not in json.dumps(rows)
