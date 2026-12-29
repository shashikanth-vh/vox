"""Release 418: a smaller COPY of a document, to send where files must be under a size."""

from __future__ import annotations

import io
import random
import zipfile

import pytest
from httpx import AsyncClient
from moto import mock_aws

from app import storage as storage_mod
from app.repositories.shrink import shrink
from tests.test_duplicates import ADMIN, _docs, _entity, _text_pdf
from tests.test_storage import _store

KB = 1024


def _page(seed: int, w: int = 1240, h: int = 1754):
    """A page as a scanner gives it: print on paper, with the grain that makes scans large."""
    from PIL import Image, ImageDraw

    rnd = random.Random(seed)  # noqa: S311 - a picture for a test
    im = Image.new("RGB", (w, h), (250, 248, 240))
    d = ImageDraw.Draw(im)
    for y in range(90, h - 90, 40):
        d.text(
            (90, y), f"Statement of account line {y}: credit 1,23,456.00 debit 78,901.00", fill=(20, 20, 30)
        )
    px = im.load()
    for _ in range(40_000):
        px[rnd.randrange(w), rnd.randrange(h)] = (rnd.randrange(170, 255),) * 3
    return im


@pytest.fixture(scope="module")
def scan() -> bytes:
    pages = [_page(n) for n in range(3)]
    out = io.BytesIO()
    pages[0].save(out, "PDF", save_all=True, append_images=pages[1:], quality=95, resolution=150)
    return out.getvalue()


def _png() -> bytes:
    out = io.BytesIO()
    _page(9).save(out, "PNG")
    return out.getvalue()


def test_a_scanned_pdf_is_made_to_fit_and_keeps_its_pages(scan):
    from pypdf import PdfReader

    assert len(scan) > 900 * KB
    got = shrink(scan, "Bank statement.pdf", 400 * KB)
    assert got["reached"] and len(got["data"]) <= 400 * KB and got["original"] == len(scan)
    assert got["name"] == "Bank statement.pdf" and got["how"] == "its pictures were made smaller"
    assert len(PdfReader(io.BytesIO(got["data"])).pages) == 3
    # a gentler size keeps more of the picture: the copy is as large as the size allows it to be
    assert len(shrink(scan, "s.pdf", 700 * KB)["data"]) >= len(got["data"])


def test_a_size_that_cannot_be_reached_gives_the_smallest_copy_and_says_so(scan):
    got = shrink(scan, "s.pdf", 20 * KB)
    assert not got["reached"] and 20 * KB < len(got["data"]) < len(scan) // 4


def test_what_is_already_small_or_has_nothing_to_give_comes_back_as_it_is(scan):
    text = _text_pdf([f"line {i} of a paper that is all words" for i in range(40)])
    for data, name, limit, reached in (
        (text, "t.pdf", 500 * KB, True),  # within the size already
        (text, "t.pdf", 200, False),  # all text: nothing to draw smaller
        (b"PK" + b"x" * 5000, "pack.zip", 100, False),
        (b"not a pdf at all " * 200, "broken.pdf", 100, False),
    ):
        got = shrink(data, name, limit)
        assert got["data"] == data and got["reached"] is reached and got["how"], name
    assert shrink(b"x" * 9000, "pack.zip", 100)["how"] == "this kind of file cannot be made smaller"


def test_a_picture_comes_back_as_a_smaller_jpg():
    from PIL import Image

    png = _png()
    got = shrink(png, "site photo.png", 150 * KB)
    assert got["reached"] and got["name"] == "site photo.jpg"
    assert Image.open(io.BytesIO(got["data"])).format == "JPEG"


def test_the_pictures_inside_an_office_file_are_made_smaller_in_place():
    jpg = io.BytesIO()
    _page(4).save(jpg, "JPEG", quality=95)
    src = io.BytesIO()
    with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("ppt/slides/slide1.xml", "<p:sld/>")
        z.writestr("ppt/media/image1.jpeg", jpg.getvalue())
    deck = src.getvalue()
    got = shrink(deck, "IM.pptx", 250 * KB)
    assert got["reached"] and got["name"] == "IM.pptx"
    with zipfile.ZipFile(io.BytesIO(got["data"])) as z:
        assert z.namelist() == ["[Content_Types].xml", "ppt/slides/slide1.xml", "ppt/media/image1.jpeg"]
        assert z.read("ppt/slides/slide1.xml") == b"<p:sld/>"
        assert len(z.read("ppt/media/image1.jpeg")) < len(jpg.getvalue())


async def test_a_smaller_copy_downloads_and_the_file_on_record_is_untouched(
    client: AsyncClient, scan, monkeypatch
):
    with mock_aws():  # a scan is too large to be kept in the database row
        monkeypatch.setattr(storage_mod, "get_storage", lambda: _store())
        await _smaller_copy(client, scan)


async def _smaller_copy(client: AsyncClient, scan: bytes) -> None:
    eid = await _entity(client)

    async def up(name, body, slot, ctype="application/pdf", section="op_bank"):
        r = await client.post(
            f"/v1/entities/{eid}/documents/upload",
            headers=ADMIN,
            data={"section": section, "slot_key": slot, "title": name},
            files={"file": (name, body, ctype)},
        )
        assert r.status_code in (200, 201), r.text
        return r.json()["id"]

    big = await up("HDFC statement.pdf", scan, "bs12~u1")
    small = await up(
        "Note.pdf",
        _text_pdf(["a short note " * 5, "with a second line of words"]),
        "x_n1",
        section="in_lender",
    )
    r = await client.get(f"/v1/documents/{big}/smaller", params={"max_kb": 400}, headers=ADMIN)
    assert r.status_code == 200, r.text
    assert len(r.content) <= 400 * KB and r.headers["x-reached"] == "true"
    assert int(r.headers["x-original-bytes"]) == len(scan) and int(r.headers["x-bytes"]) == len(r.content)
    assert r.headers["x-how"] == "its pictures were made smaller" and r.content[:5] == b"%PDF-"
    # the document itself: same bytes, same size
    import hashlib

    kept = (await _docs(client, eid))[big]
    assert kept["size_bytes"] == len(scan) and kept["checksum"] == hashlib.sha256(scan).hexdigest()
    # one already within the size is simply the file
    r = await client.get(f"/v1/documents/{small}/smaller", params={"max_kb": 400}, headers=ADMIN)
    assert r.headers["x-reached"] == "true" and int(r.headers["x-bytes"]) == int(
        r.headers["x-original-bytes"]
    )
    assert (
        await client.get(f"/v1/documents/{big}/smaller", params={"max_kb": 5}, headers=ADMIN)
    ).status_code == 422
    # whoever cannot read the company's file cannot have a copy of it either
    other = {"X-User-Email": "an@evamfinance.com", "X-User-Roles": "Analyst"}
    assert (
        await client.get(f"/v1/documents/{big}/smaller", params={"max_kb": 400}, headers=other)
    ).status_code == 403

    # a folder as a zip, each file made to fit; and that folder only
    r = await client.get(
        f"/v1/entities/{eid}/documents/archive",
        headers=ADMIN,
        params={"max_file_kb": 400, "under": "Customer Provided Info > Business Data"},
    )
    assert r.status_code == 200, r.text
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        names = z.namelist()
        assert len(names) == 1 and names[0].endswith("Operational Data/Bank Statements/HDFC statement.pdf")
        assert len(z.read(names[0])) <= 400 * KB
    assert r.headers["x-not-reached"] == "0" and "Business Data.zip" in r.headers["content-disposition"]
    whole = await client.get(f"/v1/entities/{eid}/documents/archive", headers=ADMIN)
    with zipfile.ZipFile(io.BytesIO(whole.content)) as z:
        assert len(z.namelist()) == 2 and max(i.file_size for i in z.infolist()) == len(scan)
    r = await client.get(
        f"/v1/entities/{eid}/documents/archive", headers=ADMIN, params={"under": "Evam Workings"}
    )
    assert r.status_code == 404
