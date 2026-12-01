"""A Gmail thread as the reader sees it: its messages in order, who took part, the
plain text of each message without the quoted history, and the filters that keep
the reader to conversations with outsiders.

Nothing here talks to Google; it reads the JSON ``users.threads.get?format=full``
returns, which makes it testable from fixtures.
"""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import getaddresses, parsedate_to_datetime
from typing import Any

from app.docs.links import DocLink, doc_links

# Senders that are machines, not people. Matched against the local part and the
# display name, lower-cased.
AUTOMATED_RX = re.compile(
    r"(no-?reply|donotreply|do-not-reply|notification|newsletter|mailer-daemon|postmaster|"
    r"bounce|unsubscribe|calendar-notification|noreply@|alerts?@|updates?@|digest@|"
    r"billing@|invoice@|receipt@|support@|helpdesk|jira|github|linkedin|zoom\.us|"
    r"teams\.microsoft|docusign|calendly|google\.com$)", re.I)
# Public mail providers: a domain match on them says nothing about the company.
PUBLIC_DOMAINS = {"gmail.com", "googlemail.com", "yahoo.com", "yahoo.in", "yahoo.co.in",
                  "outlook.com", "hotmail.com", "live.com", "rediffmail.com", "icloud.com",
                  "protonmail.com", "proton.me", "aol.com", "msn.com", "ymail.com"}

_QUOTE_HEAD_RX = re.compile(
    r"^(On .{5,120} wrote:|From: .+|-{2,} ?Original Message ?-{2,}|-{2,} ?Forwarded message ?-{2,}|"
    r"Sent from my .+|Get Outlook for .+|_{5,}|> ?.*)$", re.M)
_SIGNATURE_RX = re.compile(r"^(--\s*|regards,?|thanks( and|&) regards,?|best regards,?|warm regards,?|"
                           r"thanks,?|kind regards,?|sincerely,?)\s*$", re.I | re.M)
_WS_RX = re.compile(r"[ \t]+")


@dataclass
class Party:
    email: str
    name: str = ""

    @property
    def domain(self) -> str:
        return self.email.rsplit("@", 1)[-1].lower() if "@" in self.email else ""


@dataclass
class Attachment:
    """A file on a message, as Gmail describes it. The bytes are fetched only when the
    reader decides to keep it (``attachment_id``), unless Gmail sent them inline."""
    filename: str
    mime: str
    size: int
    attachment_id: str = ""
    data: str = ""              # base64url, when Gmail included the bytes in the part
    inline: bool = False        # Content-Disposition inline / has a Content-ID (a logo)


@dataclass
class Message:
    id: str
    message_id: str          # the RFC Message-ID header (identity across mailboxes)
    sender: Party
    to: list[Party]
    cc: list[Party]
    date: datetime
    subject: str
    text: str                # this message's own words, quoted history removed
    labels: list[str] = field(default_factory=list)
    automated: bool = False
    attachments: list[Attachment] = field(default_factory=list)
    links: list[DocLink] = field(default_factory=list)   # Drive / SharePoint / … shares


@dataclass
class Thread:
    thread_id: str
    messages: list[Message]

    @property
    def subject(self) -> str:
        for m in self.messages:
            if m.subject.strip():
                return re.sub(r"^((re|fw|fwd|aw|wg)\s*:\s*)+", "", m.subject.strip(), flags=re.I).strip()
        return "(no subject)"

    @property
    def first(self) -> Message:
        return self.messages[0]

    @property
    def last(self) -> Message:
        return self.messages[-1]

    @property
    def key(self) -> str:
        """The conversation's identity ACROSS mailboxes: the first message's Message-ID.
        The same thread sits under a different Gmail thread id in every recipient's
        mailbox; the Message-ID header is the one thing they share."""
        root = self.first.message_id or f"{self.thread_id}:{self.first.id}"
        return hashlib.sha256(root.strip().lower().encode()).hexdigest()[:32]

    def parties(self) -> list[Party]:
        seen: dict[str, Party] = {}
        for m in self.messages:
            for p in (m.sender, *m.to, *m.cc):
                if p.email and p.email not in seen:
                    seen[p.email] = p
                elif p.email and p.name and not seen[p.email].name:
                    seen[p.email].name = p.name
        return list(seen.values())

    def outsiders(self, internal_domains: set[str]) -> list[Party]:
        return [p for p in self.parties() if p.domain and p.domain not in internal_domains]

    def insiders(self, internal_domains: set[str]) -> list[Party]:
        return [p for p in self.parties() if p.domain in internal_domains]

    def text(self, max_chars: int = 12_000) -> str:
        """The conversation as the model reads it, newest last, trimmed from the middle
        when long so the opening and the latest exchange both survive."""
        parts = []
        for m in self.messages:
            who = m.sender.name or m.sender.email
            body = m.text.strip()
            if m.attachments:
                body = (body + "\n" if body else "") + "[attached: " + ", ".join(
                    a.filename for a in m.attachments if not a.inline)[:400] + "]"
            parts.append(f"[{m.date.strftime('%Y-%m-%d %H:%M')}] {who} <{m.sender.email}>:\n{body}")
        full = "\n\n".join(parts)
        if len(full) <= max_chars:
            return full
        head = full[: max_chars // 3]
        tail = full[-(max_chars - len(head) - 40):]
        return head + "\n\n[... earlier messages trimmed ...]\n\n" + tail


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
def _headers(payload: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for h in payload.get("headers") or []:
        name = str(h.get("name") or "").lower()
        if name and name not in out:
            out[name] = str(h.get("value") or "")
    return out


def _parties(value: str) -> list[Party]:
    out = []
    for name, addr in getaddresses([value or ""]):
        addr = addr.strip().lower()
        if "@" in addr:
            out.append(Party(email=addr, name=name.strip().strip('"')))
    return out


def _decode(data: str) -> str:
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
    except (ValueError, TypeError):
        return ""


def _body(payload: dict[str, Any]) -> str:
    """text/plain if the message has one, else the HTML stripped to text."""
    plain, html = [], []

    def walk(part: dict[str, Any]) -> None:
        mime = str(part.get("mimeType") or "")
        data = (part.get("body") or {}).get("data")
        if data and mime == "text/plain":
            plain.append(_decode(data))
        elif data and mime == "text/html":
            html.append(_decode(data))
        for sub in part.get("parts") or []:
            walk(sub)

    walk(payload)
    if plain:
        return "\n".join(plain)
    if html:
        return html_to_text("\n".join(html))
    return str(payload.get("snippet") or "")


def _raw_bodies(payload: dict[str, Any]) -> str:
    """The message's text and HTML as sent (links intact), for finding shared documents."""
    out: list[str] = []

    def walk(part: dict[str, Any]) -> None:
        data = (part.get("body") or {}).get("data")
        if data and str(part.get("mimeType") or "") in ("text/plain", "text/html"):
            out.append(_decode(data))
        for sub in part.get("parts") or []:
            walk(sub)

    walk(payload)
    return "\n".join(out)


def _attachments(payload: dict[str, Any]) -> list[Attachment]:
    """Every part that carries a file name — the message's attachments."""
    out: list[Attachment] = []

    def walk(part: dict[str, Any]) -> None:
        name = str(part.get("filename") or "").strip()
        body = part.get("body") or {}
        if name and (body.get("attachmentId") or body.get("data")):
            h = _headers(part)
            disp = h.get("content-disposition", "").lower()
            out.append(Attachment(
                filename=name, mime=str(part.get("mimeType") or ""),
                size=int(body.get("size") or 0), attachment_id=str(body.get("attachmentId") or ""),
                data=str(body.get("data") or "") if not body.get("attachmentId") else "",
                inline=disp.startswith("inline") or (bool(h.get("content-id"))
                                                     and not disp.startswith("attachment"))))
        for sub in part.get("parts") or []:
            walk(sub)

    walk(payload)
    return out


def html_to_text(html: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>|</h\d>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<")
            .replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'"))
    return "\n".join(_WS_RX.sub(" ", ln).strip() for ln in text.splitlines())


def own_words(text: str) -> str:
    """This message's words: cut at the first quoted-history marker, drop the
    signature tail, squeeze blank lines."""
    m = _QUOTE_HEAD_RX.search(text)
    if m:
        text = text[: m.start()]
    sig = _SIGNATURE_RX.search(text)
    if sig and sig.start() > 40:
        text = text[: sig.start()]
    lines = [ln.rstrip() for ln in text.splitlines()]
    out: list[str] = []
    for ln in lines:
        if ln.strip() == "" and out and out[-1] == "":
            continue
        out.append(ln)
    return "\n".join(out).strip()


def _when(headers: dict[str, str], internal_ms: Any) -> datetime:
    try:
        d = parsedate_to_datetime(headers.get("date", ""))
        if d.tzinfo is None:
            d = d.replace(tzinfo=UTC)
        return d.astimezone(UTC)
    except (TypeError, ValueError, IndexError):
        pass
    try:
        return datetime.fromtimestamp(int(internal_ms) / 1000, tz=UTC)
    except (TypeError, ValueError):
        return datetime.now(UTC)


def is_automated(sender: Party, headers: dict[str, str]) -> bool:
    if AUTOMATED_RX.search(f"{sender.name} {sender.email}".lower()):
        return True
    if headers.get("list-unsubscribe") or headers.get("list-id"):
        return True
    if headers.get("auto-submitted", "no").lower() not in ("", "no"):
        return True
    return headers.get("precedence", "").lower() in ("bulk", "list", "junk")


def parse_thread(raw: dict[str, Any]) -> Thread | None:
    """``users.threads.get?format=full`` → Thread, messages in date order. None when
    the thread has no readable message."""
    messages: list[Message] = []
    for m in raw.get("messages") or []:
        payload = m.get("payload") or {}
        h = _headers(payload)
        senders = _parties(h.get("from", ""))
        sender = senders[0] if senders else Party(email="")
        text = own_words(_body({**payload, "snippet": m.get("snippet", "")}))
        messages.append(Message(
            id=str(m.get("id") or ""), message_id=h.get("message-id", "").strip(),
            sender=sender, to=_parties(h.get("to", "")), cc=_parties(h.get("cc", "")),
            date=_when(h, m.get("internalDate")), subject=h.get("subject", ""),
            text=text, labels=[str(x) for x in (m.get("labelIds") or [])],
            automated=is_automated(sender, h), attachments=_attachments(payload),
            links=doc_links(_raw_bodies(payload))))
    messages = [m for m in messages if m.sender.email]
    if not messages:
        return None
    messages.sort(key=lambda m: m.date)
    return Thread(thread_id=str(raw.get("id") or ""), messages=messages)


# --------------------------------------------------------------------------- #
# Filters — why a thread is left out
# --------------------------------------------------------------------------- #
# Kannan's standing instructions (28 Nov 2026): what is about Evam, or about many
# customers at once, is not filed against a customer. Matched on the subject.
_EXCLUDED_SUBJECTS: list[tuple[str, re.Pattern[str]]] = [
    ("Evam fee record", re.compile(
        r"\b(fee|fees|retainer|success fee|professional charges)\b.{0,40}\b(invoice|request|bill|"
        r"clarification|pipeline|payment|due|proforma|reminder)\b|\b(invoice|proforma|bill)\b.{0,40}"
        r"\b(fee|fees|retainer|advisory|professional)\b", re.I)),
    ("multi-customer tracker", re.compile(
        r"collections?\s*mis|portfolio\s*(mis|report|tracker|review|summary)|\b(deal|pipeline|"
        r"lead|disbursement)\s*(tracker|status|summary|table|report)\b|weekly\s*mis|monthly\s*mis|"
        r"\bmis\s*(report|update)\b", re.I)),
    ("PRISM's own mail", re.compile(
        r"\b(prism|atlas)\b.{0,30}\b(digest|notification|alert|news radar|draft cam)\b|"
        r"\bnews radar\b|\bdaily digest\b", re.I)),
    ("calendar reply", re.compile(
        r"^(invitation|updated invitation|accepted|declined|tentatively accepted|"
        r"canceled event|cancelled event|new event|event updated)\b.{0,5}:", re.I)),
]
# A message that says nothing new: a chaser, an acknowledgement, a thank-you.
_CHASER_RX = re.compile(
    r"^\W*(gentle\s+)?(reminder|following up|follow[- ]up|any update|awaiting|pl(ease|s)\s+(update|revert|"
    r"confirm)|noted|received|acknowledged|thanks?( you)?|thank you|ok(ay)?|sure|will do|done|"
    r"well received|copy that)\b", re.I)


def _says_nothing_new(m: Message) -> bool:
    words = re.sub(r"\s+", " ", m.text).strip()
    return (len(words) <= 160 and not any(not a.inline for a in m.attachments)
            and (not words or bool(_CHASER_RX.search(words))))


def skip_reason(t: Thread, internal_domains: set[str], excluded_labels: set[str],
                extra_subjects: re.Pattern[str] | None = None) -> str | None:
    """None = read it. Otherwise the reason, for the status page's counts."""
    labels = {lb.lower() for m in t.messages for lb in m.labels}
    if any(lb.lower() in labels for lb in excluded_labels):
        return "excluded label"
    if "spam" in labels or "trash" in labels:
        return "spam or trash"
    human = [m for m in t.messages if not m.automated]
    if not human:
        return "automated sender"
    if not t.outsiders(internal_domains):
        return "internal only"
    subject = t.subject
    for why, rx in _EXCLUDED_SUBJECTS:
        if rx.search(subject):
            return why
    if extra_subjects is not None and extra_subjects.search(subject):
        return "excluded subject"
    # A mail that only carries a file ("PFA the audited financials") is still a conversation.
    if not any(m.text.strip() or any(not a.inline for a in m.attachments) for m in human):
        return "no text"
    if all(_says_nothing_new(m) for m in human):
        return "no new information"
    return None
