"""Zips on the Data Register are opened while a report is generated — the borrower's
folders ("Bank Statements.zip", "CIBIL Scores.zip") are read file by file, HTML bureau
reports included, and whatever cannot be read is named with its reason."""

from __future__ import annotations

import io
import zipfile

from test_cam_staged import _job_app, _poll
from test_cam_staged import _Engine as _StagedEngine
from test_cam_workbench import LENDING, _app, _call, _RegisterStub

from app.archive import MAX_MEMBERS, is_zip, unpack_zip

CIBIL_HTML = (b"<html><head><style>td{color:red}</style></head><body>"
              b"<table><tr><td>CIBIL TransUnion Score</td><td>781</td></tr></table>"
              b"</body></html>")


def _zip(entries: dict[str, bytes], *, locked: tuple[str, ...] = ()) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    blob = bytearray(buf.getvalue())
    # zipfile cannot write an encrypted member; set the encryption bit in the local and
    # central headers, which is all a reader sees of a password-protected file.
    for name in locked:
        raw = name.encode()
        for sig, flag_at, name_at in ((b"PK\x03\x04", 6, 30), (b"PK\x01\x02", 8, 46)):
            at = blob.find(sig)
            while at != -1 and bytes(blob[at + name_at:at + name_at + len(raw)]) != raw:
                at = blob.find(sig, at + 1)
            blob[at + flag_at] |= 0x1
    return bytes(blob)


# ---------------------------------------------------------------- the archive itself
def test_every_file_comes_out_typed_with_its_path_kept():
    files, skipped = unpack_zip(_zip({
        "Kotak/statement.pdf": b"%PDF-1.4 kotak",
        "BOB/statement.pdf": b"%PDF-1.4 bob",
        "CIBIL Report.html": CIBIL_HTML,
        "Net worth.docx": b"PK word",
        "GST.csv": b"month,turnover\nApr,10",
        # A crafted path is only ever a label — and never even looks like a path out.
        "../../etc/passwd.pdf": b"%PDF evil",
    }), "Folder.zip")
    assert skipped == []
    got = {f.name: (f.suffix, f.ctype) for f in files}
    # Two statement.pdf files from two banks stay two documents.
    assert got["Kotak/statement.pdf"] == (".pdf", "application/pdf")
    assert "BOB/statement.pdf" in got
    assert got["CIBIL Report.html"] == (".html", "text/html")
    assert got["GST.csv"] == (".csv", "text/csv")
    assert got["Net worth.docx"][0] == ".docx"
    assert "etc/passwd.pdf" in got


def test_os_packaging_is_not_a_document():
    files, skipped = unpack_zip(_zip({
        "scan.pdf": b"%PDF", "__MACOSX/._scan.pdf": b"fork", "._scan.pdf": b"fork",
        ".DS_Store": b"x", "sub/Thumbs.db": b"x"}), "Mac folder.zip")
    assert [f.name for f in files] == ["scan.pdf"] and skipped == []


def test_a_nested_zip_opens_one_level_and_no_further():
    deepest = _zip({"too deep.pdf": b"%PDF"})
    blob = _zip({"FY25.zip": _zip({"Apr.pdf": b"%PDF apr", "inner.zip": deepest}),
                 "cover.pdf": b"%PDF cover"})
    files, skipped = unpack_zip(blob, "Bank Statements.zip")
    assert sorted(f.name for f in files) == ["FY25.zip / Apr.pdf", "cover.pdf"]
    assert skipped[0]["file"] == "Bank Statements.zip / FY25.zip / inner.zip"
    assert "zip inside a zip" in skipped[0]["reason"]


def test_a_locked_member_is_named_and_the_rest_still_read():
    files, skipped = unpack_zip(_zip({"ITR.pdf": b"%PDF", "Locked.pdf": b"secret"},
                                     locked=("Locked.pdf",)), "ITR Reports.zip")
    assert [f.name for f in files] == ["ITR.pdf"]
    assert skipped == [{"file": "ITR Reports.zip / Locked.pdf", "member": "Locked.pdf",
                        "reason": "password-protected — PRISM cannot open it"}]


def test_garbage_and_bomb_shapes_are_refused_with_the_reason():
    files, skipped = unpack_zip(b"this is not a zip", "broken.zip")
    assert files == [] and skipped[0]["file"] == "broken.zip"
    assert skipped[0]["reason"] == "not a readable zip archive"

    n = MAX_MEMBERS + 1
    files, skipped = unpack_zip(_zip({f"p{i}.pdf": b"%PDF" for i in range(n)}), "bomb.zip")
    assert files == [] and f"{n} files" in skipped[0]["reason"]


def test_office_files_are_not_mistaken_for_archives():
    assert is_zip("x.zip", "application/zip", _zip({"a.pdf": b"%PDF"}))
    assert not is_zip("x.xlsx", "", _zip({"[Content_Types].xml": b"<x/>", "xl/a": b""}))
    assert not is_zip("x.pdf", "", b"%PDF-1.4")


# ---------------------------------------------------------------- the CAM reads them
FOLDER = "Borrower folders.zip"


def _with_folder(stub: _RegisterStub) -> None:
    stub.docs["zip-1"] = ("application/x-zip-compressed", _zip({
        "statements/Kotak April.csv": b"month,credits\nApr-2026,4512000",
        "CIBIL Report.html": CIBIL_HTML,
        "GST.zip": _zip({"GSTR3B Apr.csv": b"month,turnover\nApr-2026,3990000"}),
        "Locked ITR.pdf": b"secret",
        # The same bytes as the loose EBITDA sheet: read once, said so.
        "EBITDA copy.csv": b"year,ebitda\n2025,14",
        "__MACOSX/._CIBIL Report.html": b"fork",
    }, locked=("Locked ITR.pdf",)))


async def test_the_staged_cam_reads_each_file_in_a_zip(monkeypatch):
    eng = _StagedEngine()
    app, stub = _job_app(monkeypatch, eng)
    _with_folder(stub)
    start = await _call(app, "POST", f"/v1/cam/{LENDING}/draft", json={
        "prompt_doc_id": "master", "source_doc_ids": ["fin-2", "zip-1"],
        "doc_titles": {"fin-2": "EBITDA sheet.csv", "zip-1": FOLDER}})
    assert start.status_code == 202, start.text
    job = await _poll(app, start.json()["job_id"])
    assert job["status"] == "done", job
    fates = {d["document"]: d for d in job["documents"]}
    for read in ("statements/Kotak April.csv", "CIBIL Report.html", "GST.zip / GSTR3B Apr.csv"):
        assert "reason" not in fates[f"{FOLDER} / {read}"], fates[f"{FOLDER} / {read}"]
    assert "password-protected" in fates[f"{FOLDER} / Locked ITR.pdf"]["reason"]
    assert fates[f"{FOLDER} / EBITDA copy.csv"]["reason"] == \
        "the same file as EBITDA sheet.csv — read once"
    assert not any("__MACOSX" in name for name in fates)
    # The files' own text reached the engine — the HTML as text, not markup.
    sent = "\n".join(u for _s, u in eng.fake.calls)
    assert "4512000" in sent and "3990000" in sent
    assert "CIBIL TransUnion Score" in sent and "color:red" not in sent
    # The transcript names each file, so the analyst sees what the draft stood on.
    [gen_turn] = [t for t in stub.turns if t["content"].startswith("[generate")]
    assert f"{FOLDER} / CIBIL Report.html" in gen_turn["content"]


async def test_generate_names_the_file_inside_and_records_the_archive_once(monkeypatch):
    app = _app(monkeypatch)
    stub = _RegisterStub()
    _with_folder(stub)
    app.state.http = stub
    gen = await _call(app, "POST", f"/v1/cam/{LENDING}/generate", json={
        "source_doc_ids": ["zip-1"], "prompt_doc_id": "prompt-1"})
    assert gen.status_code == 201, gen.text
    body = gen.json()
    assert {i["file"] for i in body["included"]} == {
        "statements/Kotak April.csv", "CIBIL Report.html", "GST.zip / GSTR3B Apr.csv",
        "EBITDA copy.csv"}
    assert [(s["file"], "password-protected" in s["reason"]) for s in body["skipped"]] == [
        ("Locked ITR.pdf", True)]
    # The durable transcript lists Register ids — the archive once, so a later draft
    # re-reads the archive, not a member id the Register has never heard of.
    assert stub.turns[0]["content"].endswith("documents: zip-1")


async def test_an_archive_is_not_a_prompt_document(monkeypatch):
    app = _app(monkeypatch)
    stub = _RegisterStub()
    _with_folder(stub)
    app.state.http = stub
    r = await _call(app, "POST", f"/v1/cam/{LENDING}/generate", json={
        "source_doc_ids": ["fin-1"], "prompt_doc_id": "zip-1"})
    assert r.status_code == 422 and "zip archive" in r.json()["error"]["detail"]
