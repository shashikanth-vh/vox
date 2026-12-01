"""Google Drive, read-only, with plain httpx (no Google SDK).

The OAuth exchange and token refresh are the mailbox reader's (``GoogleMail``) — the
same Google client, a different permission (``drive.readonly``). This module is only
the Drive REST calls the Drive reader makes: who the token belongs to, a folder's
children, one file's metadata, and the bytes (downloaded, or exported for Google Docs,
Sheets and Slides, which have no file of their own).

Shared drives work the same as My Drive: every call passes ``supportsAllDrives`` and
lists with ``includeItemsFromAllDrives``.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from app.mail.google import GoogleError, TokenDeadError

DRIVE = "https://www.googleapis.com/drive/v3"
SCOPE = "https://www.googleapis.com/auth/drive.readonly"
FOLDER = "application/vnd.google-apps.folder"
SHORTCUT = "application/vnd.google-apps.shortcut"
# Google's own formats have no bytes to download — they are exported. Anything else
# native (Forms, Sites, Maps…) is not a document.
EXPORTS: dict[str, tuple[str, str]] = {
    "application/vnd.google-apps.document": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.spreadsheet": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
    "application/vnd.google-apps.presentation": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.drawing": ("application/pdf", ".pdf"),
}
FILE_FIELDS = "id,name,mimeType,md5Checksum,version,size,modifiedTime,webViewLink,driveId,trashed"
_ID_RX = re.compile(r"(?:folders/|[?&]id=|/d/)([A-Za-z0-9_-]{10,})")


def version_of(item: dict[str, Any]) -> str:
    """What changes when the file changes: its checksum (uploaded files), else Drive's
    own version counter (Google Docs and friends have no checksum)."""
    return str(item.get("md5Checksum") or (f"v{item['version']}" if item.get("version") else "")
               or item.get("modifiedTime") or "")


def folder_id_from(ref: str) -> str:
    """A folder id from what a person pastes: the folder's link (…/folders/<id>,
    …?id=<id>) or the bare id."""
    ref = (ref or "").strip()
    m = _ID_RX.search(ref)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{10,}", ref):
        return ref
    return ""


class GoogleDrive:
    def __init__(self, *, http: httpx.AsyncClient | None = None, timeout_s: float = 60.0) -> None:
        self._http = http or httpx.AsyncClient(timeout=timeout_s, follow_redirects=True)
        self._own_http = http is None

    async def aclose(self) -> None:
        if self._own_http:
            await self._http.aclose()

    async def _call(self, access: str, path: str, *, raw: bool = False, **params: Any) -> Any:
        r = await self._http.get(f"{DRIVE}/{path}", params=params,
                                 headers={"Authorization": f"Bearer {access}"})
        if r.status_code == 401:
            raise TokenDeadError("Drive refused the access token")
        if r.status_code == 404:
            raise GoogleError("not found")
        if r.status_code == 403 and "insufficient" in r.text.lower():
            raise TokenDeadError("the permission no longer covers Drive")
        if r.status_code == 429 or r.status_code >= 500 or (
                r.status_code == 403 and "rate" in r.text.lower()):
            raise GoogleError(f"Drive {r.status_code}: slow down / outage")
        if r.status_code != 200:
            raise GoogleError(f"Drive {r.status_code}: {r.text[:200]}")
        if raw:
            return r.content
        try:
            body = r.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}

    async def whoami(self, access: str) -> dict[str, Any]:
        body = await self._call(access, "about", fields="user(emailAddress,displayName)")
        return body.get("user") or {}

    async def file(self, access: str, file_id: str) -> dict[str, Any]:
        return await self._call(access, f"files/{file_id}", fields=FILE_FIELDS,
                                supportsAllDrives="true")

    async def children(self, access: str, folder_id: str, *,
                       drive_id: str | None = None) -> list[dict[str, Any]]:
        """Every item directly in a folder (not trashed), all pages."""
        out: list[dict[str, Any]] = []
        token: str | None = None
        params: dict[str, Any] = {
            "q": f"'{folder_id}' in parents and trashed = false",
            "fields": f"nextPageToken,files({FILE_FIELDS})", "pageSize": 1000,
            "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"}
        if drive_id:
            params.update(corpora="drive", driveId=drive_id)
        for _ in range(50):
            if token:
                params["pageToken"] = token
            body = await self._call(access, "files", **params)
            out.extend(body.get("files") or [])
            token = body.get("nextPageToken")
            if not token:
                break
        return out

    async def content(self, access: str, item: dict[str, Any]) -> tuple[bytes, str, str]:
        """(bytes, file name, mime). Google's own formats are exported; the name gets
        the exported format's extension."""
        mime = str(item.get("mimeType") or "")
        name = str(item.get("name") or "document")
        if mime in EXPORTS:
            out_mime, ext = EXPORTS[mime]
            data = await self._call(access, f"files/{item['id']}/export", raw=True, mimeType=out_mime)
            return data, (name if name.lower().endswith(ext) else name + ext), out_mime
        data = await self._call(access, f"files/{item['id']}", raw=True, alt="media",
                                supportsAllDrives="true")
        return data, name, mime or "application/octet-stream"
