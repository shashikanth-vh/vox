"""Google Workspace reading: an admin chooses whose mailbox and Drive PRISM reads,
through domain-wide delegation — no consent popup, no token of the person's."""

from __future__ import annotations

import base64
import json
import time
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.docs.fetch import DriveLinkFetcher
from app.drive import reader as driver
from app.drive.google import FOLDER
from app.drive.google import SCOPE as DRIVE_SCOPE
from app.google_workspace import Workspace, WorkspaceDeniedError, access_for, due
from app.mail import reader as mailr
from app.mail.google import SCOPE as GMAIL_SCOPE
from app.mail.store import MailStore
from tests.test_document_readers import ACME, BETA, FakeDrive, FakeIngest, _tree
from tests.test_mailbox import ACME_THREAD, INTERNAL, LABELS, FakeGoogle, FakeRegister, _connected

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KEY_INFO = {
    "type": "service_account", "project_id": "prism-test", "client_id": "1122334455",
    "client_email": "prism-reader@prism-test.iam.gserviceaccount.com",
    "token_uri": "https://oauth2.googleapis.com/token",
    "private_key": _KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()).decode(),
}


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class GoogleTokenEndpoint:
    """Google's token endpoint for the JWT-bearer grant: checks the signature and
    answers per user and scope, as Google Admin's delegation would."""

    def __init__(self, allowed: dict[str, set[str]]) -> None:
        self.allowed = allowed          # user -> scopes Google Admin allows
        self.claims: list[dict[str, Any]] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        form = dict(x.split("=", 1) for x in req.content.decode().split("&"))
        assert form["grant_type"] == "urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Ajwt-bearer"
        head, claims, sig = form["assertion"].split(".")
        _KEY.public_key().verify(_unb64(sig), f"{head}.{claims}".encode(), padding.PKCS1v15(),
                                 hashes.SHA256())
        c = json.loads(_unb64(claims))
        self.claims.append(c)
        if c["sub"] not in self.allowed:
            return httpx.Response(400, json={"error": "invalid_grant",
                                             "error_description": "Invalid email or User ID"})
        if c["scope"] not in self.allowed[c["sub"]]:
            return httpx.Response(401, json={"error": "unauthorized_client",
                                             "error_description":
                                                 "Client is unauthorized to retrieve access tokens"})
        return httpx.Response(200, json={"access_token": f"ws-{c['sub']}-{c['scope'][-8:]}",
                                         "expires_in": 3600})


def _ws(allowed: dict[str, set[str]]) -> tuple[Workspace, GoogleTokenEndpoint]:
    endpoint = GoogleTokenEndpoint(allowed)
    ws = Workspace("", INTERNAL, key_info=KEY_INFO,
                   http=httpx.AsyncClient(transport=httpx.MockTransport(endpoint)))
    return ws, endpoint


BOTH = {GMAIL_SCOPE, DRIVE_SCOPE}


# --------------------------------------------------------------------------- #
# The token
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_a_signed_request_names_the_user_and_the_read_only_scope_and_is_reused():
    ws, endpoint = _ws({"prateek@evamfinance.com": BOTH})
    assert ws.configured and ws.setup()["client_id"] == "1122334455"
    assert "private_key" not in json.dumps(ws.setup())
    tok = await ws.token("Prateek@EvamFinance.com", GMAIL_SCOPE)
    assert tok.startswith("ws-prateek@evamfinance.com")
    [c] = endpoint.claims
    assert c["sub"] == "prateek@evamfinance.com" and c["scope"] == GMAIL_SCOPE
    assert c["iss"] == KEY_INFO["client_email"] and c["aud"] == KEY_INFO["token_uri"]
    assert c["exp"] - c["iat"] == 3600
    await ws.token("prateek@evamfinance.com", GMAIL_SCOPE)
    assert len(endpoint.claims) == 1, "an hour's token is reused"


@pytest.mark.asyncio
async def test_google_admin_refusals_say_what_to_fix_and_outsiders_are_never_asked_for():
    ws, endpoint = _ws({"prateek@evamfinance.com": {GMAIL_SCOPE}})
    with pytest.raises(WorkspaceDeniedError, match="1122334455.*Domain-wide delegation"):
        await ws.token("prateek@evamfinance.com", DRIVE_SCOPE)
    with pytest.raises(WorkspaceDeniedError, match="not know .*as an active user"):
        await ws.token("leaver@evamfinance.com", GMAIL_SCOPE)
    with pytest.raises(WorkspaceDeniedError, match="not in the firm's own domains"):
        await ws.token("ravi@acmesolar.in", GMAIL_SCOPE)
    assert all(c["sub"] != "ravi@acmesolar.in" for c in endpoint.claims)


def test_no_key_on_the_server_means_not_set_up(tmp_path):
    ws = Workspace(str(tmp_path / "missing.json"), INTERNAL)
    assert not ws.configured and ws.setup()["error"] == "no service-account key on this server"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"type": "authorized_user"}))
    assert "not a Google service-account key" in Workspace(str(bad), INTERNAL).setup()["error"]


# --------------------------------------------------------------------------- #
# Mailboxes
# --------------------------------------------------------------------------- #
class WsGoogle(FakeGoogle):
    """Gmail that answers for whichever user the token was minted for."""

    async def profile(self, access: str) -> dict[str, Any]:
        who = access.split("-", 1)[1].rsplit("-", 1)[0] if access.startswith("ws-") else self.code_profile
        return {"emailAddress": who, "historyId": self.history_id}

    async def access_token(self, refresh_token: str) -> str:
        raise AssertionError("a Workspace mailbox never uses a refresh token")


def _reader(tmp_path, ws: Workspace, threads=None) -> tuple[mailr.MailReader, FakeRegister]:
    google = WsGoogle("prateek@evamfinance.com", threads or {"t1": ACME_THREAD})
    reg = FakeRegister([ACME, BETA])
    store = MailStore(str(tmp_path / "mail.json"))
    reader = mailr.MailReader(store, google, mailr.Extractor("stub"), reg.firms_fn, reg.subject_fn,
                              reg.file_fn, reg.intel_fn,
                              mailr.MailConfig(internal_domains=INTERNAL, excluded_labels=LABELS),
                              ["EVAM"], workspace=ws)
    return reader, reg


@pytest.mark.asyncio
async def test_an_admin_enrols_a_mailbox_and_it_is_read_with_no_token_of_theirs(tmp_path):
    ws, _ = _ws({"prateek@evamfinance.com": BOTH})
    reader, reg = _reader(tmp_path, ws)
    st = await reader.enrol("EVAM", "prateek@evamfinance.com", since_months=12, by="admin@evamfinance.com")
    assert st["auth"] == "workspace" and st["enrolled_by"] == "admin@evamfinance.com"
    rec = reader.store.mailbox("EVAM", "prateek@evamfinance.com")
    assert rec["token"] is None and rec["since"]
    reader.google.added = ["t1"]
    stats = await reader.run_mailbox("EVAM", "prateek@evamfinance.com")
    assert stats["filed"] == 1 and rec["error"] is None
    assert reg.filed[0][1]["performed_by"] == "prateek@evamfinance.com"
    # the person cannot connect over it, nor is a popup needed
    with pytest.raises(mailr.MailError, match="already read through Google Workspace"):
        await reader.connect("EVAM", "prateek@evamfinance.com", "code")


@pytest.mark.asyncio
async def test_a_mailbox_the_person_connected_becomes_a_workspace_one_and_keeps_its_place(tmp_path):
    ws, _ = _ws({"madhu@evamfinance.com": BOTH})
    reader, _ = _reader(tmp_path, ws)
    _connected(reader, "madhu@evamfinance.com", since="2026-01-01", history_id="555")
    rec = reader.store.mailbox("EVAM", "madhu@evamfinance.com")
    rec["counts"]["filed"] = 40
    await reader.enrol("EVAM", "madhu@evamfinance.com", by="admin@evamfinance.com")
    rec = reader.store.mailbox("EVAM", "madhu@evamfinance.com")
    assert "token" not in rec and rec["auth"] == "workspace"
    assert rec["history_id"] == "555" and rec["since"] == "2026-01-01" and rec["counts"]["filed"] == 40


@pytest.mark.asyncio
async def test_a_refused_workspace_mailbox_says_so_and_is_tried_again_later(tmp_path):
    ws, endpoint = _ws({"prateek@evamfinance.com": BOTH})
    reader, _ = _reader(tmp_path, ws)
    await reader.enrol("EVAM", "prateek@evamfinance.com")
    endpoint.allowed.clear()          # the delegation was removed in Google Admin
    ws._cache.clear()                 # noqa: SLF001 - the hour's token has run out
    await reader.run_mailbox("EVAM", "prateek@evamfinance.com")
    rec = reader.store.mailbox("EVAM", "prateek@evamfinance.com")
    assert rec["status"] == "reconnect" and rec["error"].startswith("Google Workspace refused")
    now = time.time()
    assert not due(rec, now + 3600, 3600), "not every hour"
    assert due(rec, now + 6 * 3600 + 5, 3600), "but every six hours, in case Admin fixed it"
    personal = {**rec, "auth": None}
    assert not due(personal, now + 99 * 3600, 3600), "a person's own connection waits for them"


@pytest.mark.asyncio
async def test_enrolling_checks_the_mailbox_opens_now(tmp_path):
    ws, _ = _ws({"prateek@evamfinance.com": {DRIVE_SCOPE}})
    reader, _ = _reader(tmp_path, ws)
    with pytest.raises(WorkspaceDeniedError, match="Domain-wide delegation"):
        await reader.enrol("EVAM", "prateek@evamfinance.com")
    assert reader.store.mailbox("EVAM", "prateek@evamfinance.com") is None
    no_ws, _ = _reader(tmp_path, Workspace("", INTERNAL))
    with pytest.raises(mailr.MailError, match="not set up"):
        await no_ws.enrol("EVAM", "prateek@evamfinance.com")


# --------------------------------------------------------------------------- #
# Drive, and Drive links in a Workspace mailbox
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_an_admin_enrols_a_drive_with_folder_links_and_it_is_read(tmp_path):
    ws, _ = _ws({"ravi@evamfinance.com": BOTH})
    drive, ingest = _tree("ravi@evamfinance.com"), FakeIngest()
    store = MailStore(str(tmp_path / "mail.json"))
    reg = FakeRegister([ACME, BETA])
    dr = driver.DriveReader(store, WsGoogle("ravi@evamfinance.com", {}), drive, reg.firms_fn, ingest,
                            driver.DriveConfig(), ["EVAM"], workspace=ws)
    st = await dr.enrol("EVAM", "ravi@evamfinance.com",
                        ["https://drive.google.com/drive/folders/ROOT1234567"], by="admin@evamfinance.com")
    assert st["auth"] == "workspace" and [r["name"] for r in st["roots"]] == ["Clients"]
    stats = await dr.run_drive("EVAM", "ravi@evamfinance.com")
    assert stats["mapped"] == 1 and {c["filename"] for c in ingest.calls} == {"FY25.pdf", "Call notes.pdf"}
    with pytest.raises(driver.DriveError, match="their Google account"):
        await dr.enrol("EVAM", "ravi@evamfinance.com", ["https://drive.google.com/drive/folders/NOPE1234567"])
    with pytest.raises(driver.DriveError, match="already read through Google Workspace"):
        await dr.connect("EVAM", "ravi@evamfinance.com", "code")


@pytest.mark.asyncio
async def test_drive_links_in_a_workspace_mailbox_open_as_that_person(tmp_path):
    ws, endpoint = _ws({"prateek@evamfinance.com": BOTH})
    store = MailStore(str(tmp_path / "mail.json"))
    store.put_mailbox("EVAM", "prateek@evamfinance.com", {"email": "prateek@evamfinance.com",
                                                          "auth": "workspace"})
    drive = FakeDrive("prateek@evamfinance.com")
    drive.add(None, "DATAROOM1234", "Acme data room", FOLDER)
    drive.add("DATAROOM1234", "f1", "CMA.xlsx", data=b"cma")
    fetcher = DriveLinkFetcher(store, WsGoogle("x", {}), drive, workspace=ws)
    access, files = await fetcher.items("EVAM", "prateek@evamfinance.com", "folder", "DATAROOM1234")
    assert access.startswith("ws-prateek") and [f["name"] for f in files] == ["CMA.xlsx"]
    assert endpoint.claims[-1]["scope"] == DRIVE_SCOPE


@pytest.mark.asyncio
async def test_a_personal_connection_still_uses_its_own_refresh_token():
    class G:
        async def access_token(self, refresh: str) -> str:
            return "own-" + refresh

    tok = await access_for({"email": "a@evamfinance.com", "token": "sealed"},
                           open_token=lambda s: "r1", google=G(), workspace=None, scope=GMAIL_SCOPE)
    assert tok == "own-r1"


# --------------------------------------------------------------------------- #
# The admin routes
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_only_admin_or_management_see_and_change_workspace_reading(pulse):
    plain = {"X-User-Email": "rm@evamfinance.com", "X-User-Roles": "BD RM"}
    admin = {"X-User-Email": "admin@evamfinance.com", "X-User-Roles": "Admin"}
    assert (await pulse.get("/v1/workspace", headers=plain)).status_code == 403
    assert (await pulse.post("/v1/workspace/mail", headers=plain,
                             json={"emails": ["prateek@evamfinance.com"]})).status_code == 403
    assert (await pulse.post("/v1/workspace/mail/remove", headers=plain,
                             json={"email": "prateek@evamfinance.com"})).status_code == 403
    r = await pulse.get("/v1/workspace", headers=admin)
    assert r.status_code == 200
    body = r.json()
    assert body["configured"] is False and body["scopes"] == [GMAIL_SCOPE, DRIVE_SCOPE]
    r = await pulse.post("/v1/workspace/mail", headers=admin, json={"emails": ["prateek@evamfinance.com"]})
    assert r.json()["results"][0]["ok"] is False
    assert "not set up" in r.json()["results"][0]["message"]


def test_a_key_file_prism_may_not_read_says_how_to_fix_it(tmp_path, monkeypatch):
    """chmod 600 by the server's login user: PRISM's own user in the container cannot read
    it — the panel says so with the exact chown, not a bare error."""
    import builtins

    from app.google_workspace import Workspace

    key = tmp_path / "workspace-sa.json"
    key.write_text("{}")
    real_open = builtins.open

    def denied(path, *a, **kw):
        if str(path) == str(key):
            raise PermissionError(13, "Permission denied")
        return real_open(path, *a, **kw)

    monkeypatch.setattr(builtins, "open", denied)
    ws = Workspace(str(key), {"evamfinance.com"})
    assert not ws.configured
    assert "not allowed to read the key file" in ws.error and "sudo chown" in ws.error
