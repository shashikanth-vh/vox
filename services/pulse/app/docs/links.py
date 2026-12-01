"""Links in e-mails that point at documents.

A customer often sends a link instead of an attachment — a Drive file, a data-room
folder, a SharePoint or Zoho WorkDrive share. Google links can be opened with the
Drive permission of the person whose mailbox it is (when they have connected their
Drive); the others cannot be opened by PRISM and go on the Fetch list, so someone can
ask for the files.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

_URL_RX = re.compile(r"https?://[^\s\"'<>()\[\]{}|\\^`]+", re.I)
_TRAIL = ".,;:!?)]}>'\""

_GOOGLE: list[tuple[str, re.Pattern[str]]] = [
    ("folder", re.compile(r"drive\.google\.com/drive/(?:u/\d+/)?folders/([A-Za-z0-9_-]{10,})")),
    ("file", re.compile(r"drive\.google\.com/file/(?:u/\d+/)?d/([A-Za-z0-9_-]{10,})")),
    ("file", re.compile(r"drive\.google\.com/(?:open|uc)\?(?:[^ ]*&)?id=([A-Za-z0-9_-]{10,})")),
    ("file", re.compile(r"docs\.google\.com/(?:document|spreadsheets|presentation)/(?:u/\d+/)?d/"
                        r"([A-Za-z0-9_-]{10,})")),
]
# Shares PRISM has no way into. host pattern -> what to call it on the Fetch list.
_EXTERNAL: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(^|\.)sharepoint\.com$"), "SharePoint"),
    (re.compile(r"(^|\.)onedrive\.live\.com$|^1drv\.ms$"), "OneDrive"),
    (re.compile(r"workdrive\.zoho\.|(^|\.)zohoworkdrive\.|^files\.zoho\."), "Zoho WorkDrive"),
    (re.compile(r"(^|\.)dropbox\.com$|^db\.tt$"), "Dropbox"),
    (re.compile(r"(^|\.)wetransfer\.com$|^we\.tl$"), "WeTransfer"),
    (re.compile(r"(^|\.)box\.com$"), "Box"),
    (re.compile(r"(^|\.)icloud\.com$"), "iCloud"),
    (re.compile(r"(^|\.)mega\.nz$"), "MEGA"),
    (re.compile(r"(^|\.)read\.ai$"), "Read AI report"),
    (re.compile(r"(^|\.)otter\.ai$"), "Otter report"),
]


@dataclass(frozen=True)
class DocLink:
    url: str
    kind: str          # "file" | "folder" (Google Drive) | "external"
    ref: str           # the Drive id, or the service's name for an external share


def urls_in(text: str) -> list[str]:
    out: list[str] = []
    for m in _URL_RX.finditer(text or ""):
        u = m.group(0).rstrip(_TRAIL).replace("&amp;", "&")
        if u not in out:
            out.append(u)
    return out


def classify(url: str) -> DocLink | None:
    for kind, rx in _GOOGLE:
        m = rx.search(url)
        if m:
            return DocLink(url=url, kind=kind, ref=m.group(1))
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return None
    if host.endswith("docs.google.com") and "/forms/" in url:
        return None
    for rx, name in _EXTERNAL:
        if rx.search(host):
            # Read AI / Otter only matter when the link is to a report, not the home page
            if name.endswith("report") and len(urlparse(url).path.strip("/")) < 6:
                return None
            return DocLink(url=url, kind="external", ref=name)
    return None


def doc_links(text: str) -> list[DocLink]:
    out: list[DocLink] = []
    for u in urls_in(unquote(text or "") if "%2F" in (text or "") else (text or "")):
        d = classify(u)
        if d is not None and all(x.ref != d.ref or x.kind != d.kind for x in out):
            out.append(d)
    return out
