"""Named fields from a document, with Sarvam's confidence for each (Doc AI Extract).

OCR text says what a page reads, not how sure the reader was. Pulze's CAM took a PAN from
one card scan's text layer (KWOPS2099A) when every other document — and Sarvam Extract's
read of the card itself, at 0.977 confidence — said KWDPS2099A. Extract gives the value
and a confidence, so a CAM can weigh one document's reading against the rest.

The schemas are fixed here (one per ``kind``), not sent by callers: a result is cached
per (tenant, file hash, kind, schema version, mode), so a document is paid for once
(₹1 a page basic, ₹2.50 advanced). Only the last four digits of an Aadhaar number are
asked for — the full number is never read or stored.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from evam_backend_core.logging import get_logger
from evam_backend_core.sarvam_cost import doc_ai_cost

from app.config import Settings
from app.knowledge.sarvam_client import extract_fields

log = get_logger("docrag.fields")

_KYC = {
    "type": "object",
    "properties": {
        "document_type": {"type": "string", "description":
                          "What the document is: PAN card, Aadhaar, passport, voter ID, "
                          "driving licence, GST certificate, certificate of incorporation, other"},
        "name": {"type": "string", "description": "The holder's full name, as printed"},
        "father_name": {"type": "string", "description": "Father's name, as printed"},
        "date_of_birth": {"type": "string", "description": "Date of birth or incorporation, DD/MM/YYYY"},
        "pan": {"type": "string", "description":
                "Permanent Account Number: 10 characters, five letters, four digits, one letter"},
        "gstin": {"type": "string", "description": "15-character GSTIN"},
        "cin": {"type": "string", "description": "21-character Corporate Identity Number"},
        "aadhaar_last4": {"type": "string", "description":
                          "Only the LAST FOUR digits of the Aadhaar number; never the full number"},
    },
}
# Bump a kind's version when its schema changes, so cached reads are redone.
SCHEMAS: dict[str, tuple[int, dict[str, Any]]] = {"kyc": (1, _KYC)}
MODES = ("basic", "advanced")


class FieldExtractor:
    def __init__(self, settings: Settings) -> None:
        self.root = Path(settings.data_dir) / ".extract-cache" / "fields"
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def _lock_for(self, key: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def fields(self, tenant: str, filename: str, data: bytes, kind: str,
               mode: str) -> dict[str, Any]:
        """Raises KeyError for an unknown kind and SarvamError when Sarvam fails (never
        cached, so the next call retries)."""
        version, schema = SCHEMAS[kind]
        started = time.monotonic()
        digest = hashlib.sha256(data).hexdigest()
        path = self.root / tenant / f"{digest}-{kind}-v{version}-{mode}.json"
        with self._lock_for(str(path)):
            if path.exists():
                hit = json.loads(path.read_text(encoding="utf-8"))
                return {**hit, "filename": filename, "cached": True,
                        "telemetry": {"cached": True, "pages": 0, "inr": 0.0,
                                      "seconds": round(time.monotonic() - started, 2)}}
            with tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / f"source{Path(filename).suffix.lower()}"
                src.write_bytes(data)
                got = extract_fields(str(src), schema, mode=mode)
            body = {"sha256": digest, "kind": kind, "mode": mode, "status": got.status,
                    "fields": got.fields, "annotations": got.annotations,
                    "job_id": got.job_id, "pages": got.pages}
            if got.status == "completed":
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp_path = path.with_name(path.name + ".tmp")
                tmp_path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp_path, path)
            inr = doc_ai_cost(f"extract_{mode}", got.pages)
            log.info("docrag_fields sha=%s kind=%s mode=%s pages=%d inr=%s seconds=%.1f",
                     digest[:12], kind, mode, got.pages, inr, got.seconds,
                     extra={"event": "docrag_fields", "tenant": tenant, "sha256": digest[:12],
                            "kind": kind, "mode": mode, "pages": got.pages, "inr": inr})
            return {**body, "filename": filename, "cached": False,
                    "telemetry": {"cached": False, "pages": got.pages, "inr": inr,
                                  "seconds": round(got.seconds, 2)}}
