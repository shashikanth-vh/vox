"""The mailbox reader's memory, persisted atomically, one section per tenant.

Tokens are the only secret here and they are encrypted at rest (Fernet). The key
comes from ``PULSE_MAIL_TOKEN_KEY``; when that is blank a key file is generated next
to the store on first use, so a fresh deployment works and the key lives only on
the data volume, never in the repository or the compose file.

Bodies are NOT kept: a filed conversation remembers its identity, the message it
was filed up to and the interaction it became. A queued conversation keeps the
little the reviewer needs to place it (subject, parties, date, a short excerpt).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

log = logging.getLogger("pulse.mail")

QUEUE_MAX = 2000               # per tenant; oldest entries fall off first
CONVERSATION_MEMORY_MAX = 50_000
ATTACHMENT_MEMORY_MAX = 200_000  # attachment refs already handed to the Register
LEFT_OUT_MAX = 5000            # per tenant: conversations left out, kept 30 days


class MailStoreError(RuntimeError):
    """The store cannot be written (permissions, disk) — reported, never silent."""


class MailStore:
    def __init__(self, path: str, token_key: str = "") -> None:
        self.path = path
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {}
        self._fernet = Fernet(self._key(token_key))
        self.load()

    # -- the key ---------------------------------------------------------------
    def _key(self, given: str) -> bytes:
        if given.strip():
            return given.strip().encode()
        key_path = os.path.join(os.path.dirname(self.path) or ".", "mail.key")
        try:
            with open(key_path, "rb") as fh:
                key = fh.read().strip()
            if key:
                return key
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.error("pulse_mail_key_unreadable", extra={"path": key_path, "error": str(exc)})
        key = Fernet.generate_key()
        try:
            os.makedirs(os.path.dirname(key_path) or ".", exist_ok=True)
            fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(key)
        except OSError as exc:
            # No durable key: tokens would not survive a restart. Still usable now.
            log.error("pulse_mail_key_unwritable", extra={"path": key_path, "error": str(exc)})
        return key

    def seal(self, secret: str) -> str:
        return self._fernet.encrypt(secret.encode()).decode()

    def open_token(self, sealed: str) -> str | None:
        try:
            return self._fernet.decrypt(sealed.encode()).decode()
        except (InvalidToken, ValueError, TypeError):
            return None

    # -- persistence -----------------------------------------------------------
    def load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            self._data = data if isinstance(data, dict) else {}
        except FileNotFoundError:
            self._data = {}
        except (OSError, ValueError) as exc:
            log.error("pulse_mail_store_unreadable", extra={"path": self.path, "error": str(exc)})
            self._data = {}

    def save(self) -> None:
        with self._lock:
            try:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                tmp = self.path + ".tmp"
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(self._data, fh)
                os.replace(tmp, self.path)
            except OSError as exc:
                log.error("pulse_mail_save_failed", extra={"error": str(exc)})
                raise MailStoreError(str(exc)) from exc

    def probe(self) -> tuple[bool, str]:
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path + ".probe", "w", encoding="utf-8") as fh:
                fh.write("ok")
            os.remove(self.path + ".probe")
            return True, ""
        except OSError as exc:
            return False, str(exc)

    # -- sections --------------------------------------------------------------
    def tenant(self, tenant: str) -> dict[str, Any]:
        with self._lock:
            t = self._data.setdefault(tenant.upper(), {})
            t.setdefault("mailboxes", {})      # email -> connection record
            t.setdefault("conversations", {})  # conversation key -> what was filed
            t.setdefault("queue", {})          # conversation key -> waiting for a person
            t.setdefault("ignored", {})        # conversation key -> when
            t.setdefault("run", {})
            t.setdefault("attachments", {})    # attachment ref -> what the Register made of it
            t.setdefault("fetch", {})          # linked documents PRISM could not open
            return t

    def mailbox(self, tenant: str, email: str) -> dict[str, Any] | None:
        with self._lock:
            return self.tenant(tenant)["mailboxes"].get(email.lower())

    def mailboxes(self, tenant: str) -> dict[str, dict[str, Any]]:
        with self._lock:
            return dict(self.tenant(tenant)["mailboxes"])

    def put_mailbox(self, tenant: str, email: str, record: dict[str, Any]) -> None:
        with self._lock:
            self.tenant(tenant)["mailboxes"][email.lower()] = record

    def drop_mailbox(self, tenant: str, email: str) -> bool:
        with self._lock:
            return self.tenant(tenant)["mailboxes"].pop(email.lower(), None) is not None

    def conversation(self, tenant: str, key: str) -> dict[str, Any] | None:
        with self._lock:
            return self.tenant(tenant)["conversations"].get(key)

    def put_conversation(self, tenant: str, key: str, record: dict[str, Any]) -> None:
        with self._lock:
            convs = self.tenant(tenant)["conversations"]
            convs[key] = record
            if len(convs) > CONVERSATION_MEMORY_MAX:
                oldest = sorted(convs, key=lambda k: convs[k].get("filed_at", 0))
                for k in oldest[: len(convs) - CONVERSATION_MEMORY_MAX]:
                    del convs[k]

    def attachment_seen(self, tenant: str, ref: str) -> bool:
        with self._lock:
            return ref in self.tenant(tenant)["attachments"]

    def attachment_mark(self, tenant: str, ref: str) -> dict[str, Any] | None:
        with self._lock:
            got = self.tenant(tenant)["attachments"].get(ref)
            return got if isinstance(got, dict) else None

    def mark_attachment(self, tenant: str, ref: str, record: dict[str, Any]) -> None:
        """Remembered so the next mailbox holding the same message does not fetch the
        file again. Losing this memory costs only a download: the Register answers
        'seen' for a source it already holds."""
        with self._lock:
            atts = self.tenant(tenant)["attachments"]
            atts[ref] = record
            if len(atts) > ATTACHMENT_MEMORY_MAX:
                for k in list(atts)[: len(atts) - ATTACHMENT_MEMORY_MAX]:
                    del atts[k]

    # -- the Fetch list: documents a mail links to that could not be opened -----
    @staticmethod
    def fetch_key(url: str) -> str:
        return hashlib.sha256(url.strip().encode()).hexdigest()[:20]

    def put_fetch(self, tenant: str, url: str, entry: dict[str, Any]) -> None:
        with self._lock:
            f = self.tenant(tenant)["fetch"]
            key = self.fetch_key(url)
            old = f.get(key) or {}
            f[key] = {**old, **entry, "key": key,
                      "first_seen": old.get("first_seen") or time.time(),
                      "last_try": time.time(), "tries": int(old.get("tries") or 0)}
            if len(f) > QUEUE_MAX:
                for k in sorted(f, key=lambda k: f[k].get("first_seen", 0))[: len(f) - QUEUE_MAX]:
                    del f[k]

    def drop_fetch(self, tenant: str, url_or_key: str) -> bool:
        with self._lock:
            f = self.tenant(tenant)["fetch"]
            key = url_or_key if url_or_key in f else self.fetch_key(url_or_key)
            return f.pop(key, None) is not None

    def fetch_list(self, tenant: str) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.tenant(tenant)["fetch"].values())

    def queue(self, tenant: str) -> dict[str, dict[str, Any]]:
        with self._lock:
            return dict(self.tenant(tenant)["queue"])

    def enqueue(self, tenant: str, key: str, entry: dict[str, Any]) -> None:
        with self._lock:
            q = self.tenant(tenant)["queue"]
            q[key] = entry
            if len(q) > QUEUE_MAX:
                oldest = sorted(q, key=lambda k: q[k].get("queued_at", 0))
                for k in oldest[: len(q) - QUEUE_MAX]:
                    del q[k]

    def dequeue(self, tenant: str, key: str) -> dict[str, Any] | None:
        with self._lock:
            return self.tenant(tenant)["queue"].pop(key, None)

    def ignore(self, tenant: str, key: str) -> None:
        with self._lock:
            self.tenant(tenant)["ignored"][key] = time.time()

    def ignored_domains(self, tenant: str) -> dict[str, Any]:
        """Senders' domains a person chose never to see again in the review queue
        (an office landlord, a data vendor). Mail from them that names a company is
        still filed; only mail that names none is left out."""
        with self._lock:
            return self.tenant(tenant).setdefault("ignored_domains", {})

    def lender_domains(self, tenant: str) -> dict[str, Any]:
        """Lenders' and financiers' domains a person marked: their mail that names no
        client waits under *Probably not needed*, and their domain never names a company."""
        with self._lock:
            return self.tenant(tenant).setdefault("lender_domains", {})

    def left_out(self, tenant: str) -> dict[str, Any]:
        """Conversations the reader left out, for 30 days: subject, sender and why —
        never the text. One entry per conversation, however many mailboxes hold it."""
        with self._lock:
            return self.tenant(tenant).setdefault("left_out", {})

    def note_left_out(self, tenant: str, key: str, entry: dict[str, Any], *,
                      keep: int = LEFT_OUT_MAX) -> None:
        with self._lock:
            lo = self.left_out(tenant)
            known = lo.get(key)
            if known is not None:
                boxes = set(known.get("mailboxes") or [known.get("mailbox")]) | {entry.get("mailbox")}
                known.update({k: v for k, v in entry.items() if k not in ("mailbox", "at")})
                known["mailboxes"] = sorted(b for b in boxes if b)
                return
            lo[key] = {**entry, "mailboxes": [entry.get("mailbox")]}
            if len(lo) > keep:
                for k in sorted(lo, key=lambda k: lo[k].get("at", 0))[: len(lo) - keep]:
                    del lo[k]

    def expire_left_out(self, tenant: str, days: int = 30) -> int:
        cutoff = time.time() - days * 86400
        with self._lock:
            lo = self.left_out(tenant)
            gone = [k for k, e in lo.items() if e.get("at", 0) < cutoff]
            for k in gone:
                del lo[k]
            return len(gone)

    def is_ignored(self, tenant: str, key: str) -> bool:
        with self._lock:
            return key in self.tenant(tenant)["ignored"]

    def expire_queue(self, tenant: str, days: int) -> int:
        cutoff = time.time() - days * 86400
        with self._lock:
            q = self.tenant(tenant)["queue"]
            gone = [k for k, e in q.items() if e.get("queued_at", 0) < cutoff]
            for k in gone:
                del q[k]
            return len(gone)
