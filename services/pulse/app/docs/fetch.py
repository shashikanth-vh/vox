"""Opening a Drive link found in an e-mail — with the Drive permission of the person
whose mailbox it is.

PRISM reads a shared file only as someone who could open it themselves: the mailbox's
owner, through the Drive connection they made in *My mailbox and Drive*. No connection,
or a file not shared with them, is a reason on the Fetch list — never a workaround.
A folder link (a data room) is read like a customer folder: its files, a few levels deep.
"""

from __future__ import annotations

from typing import Any

from app.drive.google import EXPORTS, FOLDER, SHORTCUT, GoogleDrive
from app.mail.google import GoogleError, GoogleMail, TokenDeadError
from app.mail.store import MailStore


class FetchError(RuntimeError):
    """Why the link could not be opened — shown on the Fetch list as it is."""


class DriveLinkFetcher:
    def __init__(self, store: MailStore, google: GoogleMail, drive: GoogleDrive, *,
                 max_files: int = 100, max_depth: int = 3) -> None:
        self.store = store
        self.google = google
        self.drive = drive
        self.max_files = max_files
        self.max_depth = max_depth

    async def access_for(self, tenant: str, account: str) -> str:
        rec = self.store.tenant(tenant).get("drives", {}).get(account.lower())
        if rec is None:
            raise FetchError(f"{account} has not connected Drive in PRISM — connect it, "
                             "or ask for the file as an attachment")
        if rec.get("status") == "reconnect":
            raise FetchError(f"{account}'s Drive connection needs a reconnect")
        refresh = self.store.open_token(rec.get("token") or "")
        if not refresh:
            raise FetchError(f"{account}'s Drive connection is unreadable — reconnect it")
        try:
            return await self.google.access_token(refresh)
        except TokenDeadError as exc:
            rec["status"] = "reconnect"
            raise FetchError(f"{account}'s Drive connection needs a reconnect ({exc})") from None

    async def items(self, tenant: str, account: str, kind: str,
                    ref: str) -> tuple[str, list[dict[str, Any]]]:
        """(access token, the files behind the link). Raises FetchError with the reason."""
        access = await self.access_for(tenant, account)
        try:
            item = await self.drive.file(access, ref)
        except GoogleError as exc:
            if "not found" in str(exc):
                raise FetchError(f"not shared with {account} (or deleted)") from None
            raise
        if item.get("trashed"):
            raise FetchError("the file is in the owner's trash")
        if item.get("mimeType") != FOLDER:
            return access, [item]
        files: list[dict[str, Any]] = []
        stack = [(item["id"], 0)]
        seen: set[str] = set()
        while stack and len(files) < self.max_files:
            fid, depth = stack.pop()
            if fid in seen:
                continue
            seen.add(fid)
            for child in await self.drive.children(access, fid, drive_id=item.get("driveId")):
                mime = str(child.get("mimeType") or "")
                if mime == FOLDER:
                    if depth < self.max_depth:
                        stack.append((child["id"], depth + 1))
                elif mime != SHORTCUT and (not mime.startswith("application/vnd.google-apps.")
                                           or mime in EXPORTS):
                    files.append(child)
        return access, files[: self.max_files]

    async def content(self, access: str, item: dict[str, Any]) -> tuple[bytes, str, str]:
        return await self.drive.content(access, item)
