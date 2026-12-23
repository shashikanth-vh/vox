"""The zip half of the Company-360 indexing bridge: what travels, what is
refused, and that every refusal carries its reason."""
from __future__ import annotations

import io
import zipfile

from app.archive import MAX_MEMBERS
from app.panorama_bridge import indexable_members


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_readable_members_travel_with_their_path_inside():
    blob = _zip({
        "folder/CIBIL Report.pdf": b"%PDF-1.4 fake",
        "Aadhar front.jpg": b"\xff\xd8\xff fake",
        # A crafted path is a label only, and loses its way out.
        "../../etc/passwd.pdf": b"%PDF evil",
    })
    files, skipped = indexable_members(blob, "CIBIL Consent.zip")
    assert [(n, s) for n, _, s in files] == [
        ("folder/CIBIL Report.pdf", ".pdf"), ("Aadhar front.jpg", ".jpg"),
        ("etc/passwd.pdf", ".pdf")]
    assert skipped == []


def test_unreadable_members_are_skipped_with_reasons():
    blob = _zip({"MOA.docx": b"PK docx", "notes.txt": b"hello",
                 "scan.pdf": b"%PDF ok"})
    files, skipped = indexable_members(blob, "MOA pack.zip")
    assert [n for n, _, _ in files] == ["scan.pdf"]
    # The reports read these in-process; the DocRAG index cannot take them.
    reasons = {s["file"]: s["reason"] for s in skipped}
    assert ".docx" in reasons["MOA pack.zip / MOA.docx"]
    assert "MOA pack.zip / notes.txt" in reasons


def test_a_nested_zip_is_opened_and_garbage_is_named():
    blob = _zip({"inner.zip": _zip({"deep.pdf": b"%PDF"})})
    files, skipped = indexable_members(blob, "outer.zip")
    assert [n for n, _, _ in files] == ["inner.zip / deep.pdf"] and skipped == []

    files, skipped = indexable_members(b"this is not a zip", "broken.zip")
    assert files == []
    assert skipped == [{"file": "broken.zip",
                        "reason": "not a readable zip archive"}]


def test_member_count_guard_refuses_a_bomb_shape():
    n = MAX_MEMBERS + 1
    blob = _zip({f"p{i}.pdf": b"%PDF" for i in range(n)})
    files, skipped = indexable_members(blob, "bomb.zip")
    assert files == []
    assert f"{n} files" in skipped[0]["reason"]


def test_already_indexed_matches_only_this_company_prefix():
    from app.panorama_bridge import already_indexed

    listing = {"items": [
        {"id": "a1", "filename": "Aadhi Vishwa Energy — UDYAM.pdf"},
        {"id": "a2", "filename": "Aadhi Vishwa Energy — kyc.zip/pan.pdf"},
        {"id": "b1", "filename": "Aadhi Vishwa Energy LLP — UDYAM.pdf"},
        {"id": "c1", "name": "Other Co — UDYAM.pdf"},
        {"filename": "Aadhi Vishwa Energy — no-id.pdf"},
        "junk",
    ]}
    got = already_indexed(listing, "Aadhi Vishwa Energy")
    assert got == {"UDYAM.pdf": "a1", "kyc.zip/pan.pdf": "a2"}
    assert already_indexed({}, "Aadhi Vishwa Energy") == {}
    assert already_indexed({"items": None}, "X") == {}
