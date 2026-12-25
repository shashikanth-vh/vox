"""Google Workspace: the admin's way to have mailboxes and Drives read, without each
person connecting their own.

Google calls it *domain-wide delegation*. A service account (a robot identity in the
Google Cloud project) is allowed, by a Workspace super-admin in Google Admin, to read
Gmail and Drive read-only *as* a user of the domain. PRISM signs a short request
with the service account's key, names the user, and Google hands back an access
token for that one user, for an hour.

What PRISM may do is decided in two places, and both must agree:

* **Google Admin** (Security → API controls → Domain-wide delegation): the service
  account's client ID and the two read-only scopes below. Remove that entry and every
  Workspace mailbox stops at once.
* **PRISM** (Employees → Mail & Drive reading): which people are read. Only addresses
  in the firm's own domains (``PULSE_MAIL_INTERNAL_DOMAINS``) can be named — never a
  customer's.

The key file lives on the server only (``deploy/compose/pulse-secrets/``), mounted
read-only into Pulse; it is never in the repository, a release zip or a response.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
from typing import Any

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from app.drive.google import SCOPE as DRIVE_SCOPE
from app.mail.google import SCOPE as GMAIL_SCOPE
from app.mail.google import GoogleError, NotConfiguredError, TokenDeadError

log = logging.getLogger("pulse.mail")

SCOPES = (GMAIL_SCOPE, DRIVE_SCOPE)
JWT_BEARER = "urn:ietf:params:oauth:grant-type:jwt-bearer"


class WorkspaceDeniedError(TokenDeadError):
    """Google refused to act as this user: delegation not granted for the scope, the
    user is not in the Workspace, or the account is suspended."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Workspace:
    def __init__(self, key_file: str, internal_domains: set[str], *,
                 http: httpx.AsyncClient | None = None, key_info: dict[str, Any] | None = None) -> None:
        self.key_file = key_file
        self.domains = {d.lower() for d in internal_domains}
        self._http = http or httpx.AsyncClient(timeout=30.0)
        self._own_http = http is None
        self._cache: dict[tuple[str, str], tuple[str, float]] = {}
        self.info: dict[str, Any] = {}
        self.error = ""
        self._key: Any = None
        self._load(key_info)

    def _load(self, key_info: dict[str, Any] | None) -> None:
        try:
            if key_info is None:
                if not self.key_file or not os.path.isfile(self.key_file):
                    self.error = "no service-account key on this server"
                    return
                with open(self.key_file, encoding="utf-8") as fh:
                    key_info = json.load(fh)
            if key_info.get("type") != "service_account" or not key_info.get("private_key"):
                self.error = "the key file is not a Google service-account key (JSON)"
                return
            self._key = serialization.load_pem_private_key(key_info["private_key"].encode(), password=None)
            self.info = {k: key_info.get(k) for k in ("client_email", "client_id", "project_id", "token_uri")}
            self.error = ""
        except PermissionError:
            # chmod 600 by the server's login user: PRISM runs as its own user in the container
            self.error = (f"PRISM is not allowed to read the key file — on the server run: sudo chown "
                          f"{os.getuid()}:{os.getgid()} deploy/compose/pulse-secrets/workspace-sa.json, "
                          f"then docker compose restart pulse")
            log.error("pulse_workspace_key_unreadable",
                      extra={"error": "permission denied", "uid": os.getuid()})
        except (OSError, ValueError, TypeError) as exc:
            self.error = f"the key file could not be read ({type(exc).__name__})"
            log.error("pulse_workspace_key_unreadable", extra={"error": str(exc)[:200]})

    @property
    def configured(self) -> bool:
        return self._key is not None

    def in_domain(self, email: str) -> bool:
        return "@" in email and email.rsplit("@", 1)[1].lower() in self.domains

    def setup(self) -> dict[str, Any]:
        """What the admin pastes into Google Admin — never the key itself."""
        return {"configured": self.configured, "error": self.error or None,
                "client_id": self.info.get("client_id"), "client_email": self.info.get("client_email"),
                "project_id": self.info.get("project_id"), "scopes": list(SCOPES),
                "scopes_csv": ",".join(SCOPES), "domains": sorted(self.domains)}

    async def aclose(self) -> None:
        if self._own_http:
            await self._http.aclose()

    def _assertion(self, subject: str, scope: str) -> str:
        now = int(time.time())
        head = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        claims = _b64(json.dumps({
            "iss": self.info["client_email"], "sub": subject, "scope": scope,
            "aud": self.info.get("token_uri") or "https://oauth2.googleapis.com/token",
            "iat": now, "exp": now + 3600}).encode())
        signed = f"{head}.{claims}".encode()
        sig = self._key.sign(signed, padding.PKCS1v15(), hashes.SHA256())
        return f"{head}.{claims}.{_b64(sig)}"

    async def token(self, subject: str, scope: str) -> str:
        """An access token to ``subject``'s Gmail or Drive (read-only), for about an hour."""
        subject = subject.strip().lower()
        if not self.configured:
            raise NotConfiguredError(f"Google Workspace reading is not set up on this server: {self.error}")
        if not self.in_domain(subject):
            raise WorkspaceDeniedError(f"{subject} is not in the firm's own domains "
                                       f"({', '.join(sorted(self.domains))}).")
        hit = self._cache.get((subject, scope))
        if hit and hit[1] > time.time() + 120:
            return hit[0]
        assertion = self._assertion(subject, scope)
        r = await self._http.post(self.info.get("token_uri") or "https://oauth2.googleapis.com/token",
                                  data={"grant_type": JWT_BEARER, "assertion": assertion})
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code == 200 and body.get("access_token"):
            self._cache[(subject, scope)] = (str(body["access_token"]),
                                             time.time() + int(body.get("expires_in") or 3600))
            return str(body["access_token"])
        err = str(body.get("error") or "")
        desc = str(body.get("error_description") or "")
        what = "Gmail" if scope == GMAIL_SCOPE else "Drive"
        if err == "unauthorized_client" or "not authorized" in desc.lower():
            raise WorkspaceDeniedError(
                f"Google Admin has not allowed PRISM to read {what}: add client ID "
                f"{self.info.get('client_id')} with the scope {scope} under Security → API controls → "
                "Domain-wide delegation (it can take a few minutes to apply).")
        if err == "invalid_grant":
            raise WorkspaceDeniedError(f"Google does not know {subject} as an active user of the "
                                       f"Workspace ({desc or err}).")
        raise GoogleError(f"Google refused the Workspace token: {r.status_code} {err} {desc}".strip())


async def access_for(rec: dict[str, Any], *, open_token: Any, google: Any, workspace: Workspace | None,
                     scope: str) -> str:
    """The access token for one stored connection: the person's own (a refresh token
    they gave at Connect), or the Workspace's (the admin enrolled them)."""
    if rec.get("auth") == "workspace":
        if workspace is None or not workspace.configured:
            raise TokenDeadError("Google Workspace reading is not set up on this server any more")
        return await workspace.token(str(rec.get("email") or ""), scope)
    refresh = open_token(rec.get("token") or "")
    if not refresh:
        raise TokenDeadError("stored token unreadable")
    return await google.access_token(refresh)


def due(rec: dict[str, Any], now: float, interval_s: int, schedule: dict[str, Any] | None = None) -> bool:
    """Is this mailbox or Drive due for a read? On the firm's reading schedule (every N
    hours, or daily at set times; see app.reading_schedule). One whose permission failed
    waits for its person to reconnect; a Workspace one is tried again every 6 hours (the
    admin may have fixed the delegation in Google Admin since)."""
    from app.reading_schedule import is_due

    since = now - float(rec.get("last_run") or 0)
    if rec.get("status") == "reconnect":
        return rec.get("auth") == "workspace" and since >= max(interval_s, 6 * 3600)
    return is_due(rec, now, schedule, interval_s)
