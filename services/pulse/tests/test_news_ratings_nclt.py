"""Rating actions (CRISIL, ICRA, CARE) and NCLT cause lists, read once for the book and
matched to watched firms by registered name. Shapes are copied from the live sources
(18 Dec 2026); every company here is made up. Nothing reaches the internet."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.news import monitor as mon
from app.news import nclt, official, ratings
from tests.test_news_monitor import FakeSearch, _monitor

CRISIL_JSON = {"numFound": 3, "docs": [
    {"companyName": "Velstra Batteries Private Limited", "ratingDate": "Dec 17, 2026",
     "heading": "Velstra Batteries Private Limited:Issuer not cooperating, based on "
                "best-available information; Ratings downgraded to 'Crisil B+/Stable'",
     "ratingFileName": "VelstraBatteries_December 17_ 2026_RR_1.html"},
    {"companyName": "Quorin Solar Limited", "ratingDate": "Dec 16, 2026",
     "heading": "Quorin Solar Limited:Rating reaffirmed at 'Crisil A-/Stable'",
     "ratingFileName": "QuorinSolar_December 16_ 2026_RR_2.html"},
    {"companyName": "Corvane Agro LLP", "ratingDate": "Dec 15, 2026",
     "heading": "Corvane Agro LLP:Ratings downgraded to 'Crisil D'",
     "ratingFileName": "CorvaneAgro.html"}]}

ICRA_PAGE = ("<html><head><title>Velstra Batteries Private Limited: Rating downgraded to "
             "[ICRA]BB (Negative) - ICRA An Affiliate of Moody&#x27;s</title></head></html>")

CARE_JSON = {"items": [
    {"company_name": "Velstra Batteries Private Limited",
     "rating_title": "CARE BB; Stable; ISSUER NOT COOPERATING*",
     "rr_pr_published_date": "2026-12-17T00:00:00.000Z"},
    {"company_name": "Quorin Solar Limited", "rating_title": "CARE A; Stable",
     "rr_pr_published_date": "2026-12-16T00:00:00.000Z"}]}

INDEX_HTML = """<table>
<tr><td>Court</td><td>Title</td><td>Date</td><td>Documents</td></tr>
<tr><td>Mumbai Bench Court-I</td><td>Cause List - Mumbai Bench - Court No. I</td>
<td>18/12/2026</td><td><a href="/sites/default/files/pdf_cause_list/Mumbai%20I.pdf">View</a></td></tr>
<tr><td>Chennai Bench Court-II</td><td>Cause List Chennai II</td><td>18/12/2026</td>
<td><a href="/sites/default/files/pdf_cause_list/Chennai%20II.pdf">View</a></td></tr>
</table>"""

# A cause list's text as pypdf gives it: items numbered, columns run together, names
# broken across lines.
CAUSE_LIST = """NATIONAL COMPANY LAW TRIBUNAL
M UMBAI BENCH - Court-I
DATE: 18.12.2026
FOR ADMISSION
1. C.P.
(IB)/1192(MB)2026
(NEW CP) Admission IBC Under
Sec 9
Murli Krishna Pharma Private Limited
Vs Velstra Batteries Private
Limited
HARSH K (I 11156)
2. C.P.
(IB)/172(MB)2024
 For Order IBC Under
Sec 9
Quorin Solar Limited
Vs New Bombay Paper Mills Private
Limited
3. C.P.(CAA)/155(MB)
2026 For Order Sec. 230-
232 - Second
Motion
Corvane Agro LLP
4. C.P.
(IB)/40(MB)2026 Admission IBC Under Sec 9
Acme Traders Vs Tvm Global Medicines Private Limited
"""

LISTING = {"court": "Mumbai Bench Court-I", "title": "Cause List", "date": "20261218",
           "url": "https://nclt.gov.in/sites/default/files/pdf_cause_list/Mumbai%20I.pdf"}
VELSTRA = {"id": "v", "name": "Velstra Batteries",
           "legal_name": "Velstra Batteries Private Limited"}
QUORIN = {"id": "q", "name": "Quorin Solar", "legal_name": "Quorin Solar Limited"}


# --------------------------------------------------------------------------- ratings
def test_a_rating_action_is_graded_by_what_the_agency_did():
    assert ratings.severity_of("Ratings downgraded to 'Crisil D'") == "UGLY"
    assert ratings.severity_of("Issuer not cooperating; rating moved to B+") == "BAD"
    assert ratings.severity_of("rated CARE BB; Stable; ISSUER NOT COOPERATING*") == "BAD"
    assert ratings.severity_of("Outlook revised to Negative") == "BAD"
    assert ratings.severity_of("Rating reaffirmed at 'Crisil A-/Stable'") == "GOOD"
    assert ratings.severity_of("Ratings upgraded to [ICRA]AA- (Stable)") == "GOOD"


@pytest.mark.parametrize(("action", "graded"), [
    ("[ICRA]D assigned", "UGLY"),                       # ICRA's default grade, first word
    ("Ratings downgraded to [ICRA]D", "UGLY"),          # … and after a space
    ("Ratings upgraded; outlook revised to Stable from Negative", "GOOD"),
    ("Rating removed from Rating Watch with Negative Implications", "GOOD"),
    ("Rating reaffirmed and withdrawn", "GOOD"),        # a withdrawal is not stress
    ("Outlook revised to Negative from Stable", "BAD"),
    ("Rating downgraded and removed from Rating Watch with Negative Implications", "BAD"),
    ("Rating withdrawn; issuer not cooperating", "BAD"),
])
def test_icras_default_grade_and_stress_that_has_passed_are_read_right(action, graded):
    assert ratings.severity_of(action) == graded


def test_each_agencys_list_becomes_records_with_the_registered_name():
    crisil = ratings.parse_crisil(CRISIL_JSON)
    assert [r["severity"] for r in crisil] == ["BAD", "GOOD", "UGLY"]
    first = crisil[0]
    assert first["company"] == "Velstra Batteries Private Limited"
    assert first["when"] == "20261217" and first["official"] and first["source"] == "CRISIL"
    assert first["title"].startswith("CRISIL: Velstra Batteries Private Limited — Issuer")
    assert first["url"].endswith("VelstraBatteries_December%2017_%202026_RR_1.html")
    icra = ratings.parse_icra(147637, ICRA_PAGE, "20261218")
    assert icra is not None and icra["company"] == "Velstra Batteries Private Limited"
    assert icra["severity"] == "BAD" and "ICRA An Affiliate" not in icra["title"]
    assert ratings.parse_icra(1, "<title>ICRA Limited</title>", "") is None, "no action named"
    care = ratings.parse_care(CARE_JSON)
    assert care[0]["severity"] == "BAD" and care[0]["when"] == "20261217"
    with pytest.raises(ValueError):
        ratings.parse_crisil({"error": "maintenance"})


def test_a_rating_matches_only_the_same_registered_name():
    recs = ratings.parse_crisil(CRISIL_JSON)
    hits = official.match_official(recs, VELSTRA)
    assert [h["source"] for h in hits] == ["CRISIL"] and hits[0]["matched"]
    assert hits[0]["evidence"]["forums"] == ["Rating agency"]
    # A longer name that contains the firm's is another company.
    assert official.match_official(recs, {"id": "x", "name": "Velstra"}) == []
    assert official.match_official(recs, {"id": "y", "name": "Velstra Batteries Exports"}) == []


@pytest.mark.asyncio
async def test_icra_is_walked_forward_from_the_last_rationale_read():
    asked: list[str] = []

    def serve(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        asked.append(url)
        if url == ratings.ICRA_LIST:
            return httpx.Response(200, text='<a href="/Rationale/ShowRationaleReport?Id=103">'
                                            '<a href="/Rationale/ShowRationaleReport?id=104">')
        if url.endswith("Id=102"):
            return httpx.Response(404)
        return httpx.Response(200, text=ICRA_PAGE)

    client = httpx.AsyncClient(transport=httpx.MockTransport(serve))
    recs, last, gaps = await ratings.fetch_icra(client, 100, spacing_s=0)
    assert last == 104 and len(recs) == 3, "101, 103, 104; 102 is not public"
    assert gaps == []
    assert not any(u.endswith("Id=100") for u in asked), "what was read is not read again"
    recs, last, gaps = await ratings.fetch_icra(client, 104, spacing_s=0)
    assert recs == [] and last == 104


@pytest.mark.asyncio
async def test_icra_stops_where_it_was_refused_and_names_what_it_did_not_read():
    """A 429 or a 5xx is not a read: the walk stops there and resumes from it next pass.
    Ids too far behind are not walked, and the detail says how many and which."""
    busy = {"on": True}

    def serve(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == ratings.ICRA_LIST:
            return httpx.Response(200, text='<a href="/Rationale/ShowRationaleReport?Id=104">')
        if url.endswith("Id=103") and busy["on"]:
            return httpx.Response(429)
        return httpx.Response(200, text=ICRA_PAGE)

    client = httpx.AsyncClient(transport=httpx.MockTransport(serve))
    recs, last, gaps = await ratings.fetch_icra(client, 100, spacing_s=0)
    assert last == 102 and len(recs) == 2, "101 and 102 read; 103 refused, 104 not reached"
    assert gaps and "2 ids not read yet (no. 103–104)" in gaps[0] and "429" in gaps[0]
    busy["on"] = False
    recs, last, gaps = await ratings.fetch_icra(client, last, spacing_s=0)
    assert last == 104 and len(recs) == 2 and gaps == []
    # Two hundred and more behind: the oldest are named, not dropped in silence.
    recs, last, gaps = await ratings.fetch_icra(client, 100, most=2, spacing_s=0)
    assert last == 104 and "2 ids not read (no. 101–102)" in gaps[0]


# ------------------------------------------------------------------------------ NCLT
def test_the_index_gives_each_courts_list_with_its_date():
    rows = nclt.index_rows(INDEX_HTML)
    assert [r["court"] for r in rows] == ["Mumbai Bench Court-I", "Chennai Bench Court-II"]
    assert rows[0]["date"] == "20261218"
    assert rows[0]["url"] == LISTING["url"]


def test_a_firm_in_a_cause_list_is_read_as_the_list_has_it():
    v = nclt.records_for(CAUSE_LIST, VELSTRA, LISTING)
    assert len(v) == 1 and v[0]["severity"] == "BAD"
    assert "C.P.(IB)/1192(MB)2026" in v[0]["title"]
    assert "Murli Krishna Pharma Private Limited Vs Velstra Batteries Private Limited" in \
        v[0]["title"]
    assert "respondent" in v[0]["snippet"] and "not an admission" in v[0]["snippet"]
    assert v[0]["when"] == "20261218" and v[0]["source"] == "NCLT"
    q = nclt.records_for(CAUSE_LIST, QUORIN, LISTING)
    assert len(q) == 1 and "petitioner" in q[0]["snippet"], "named first: it is owed money"
    c = nclt.records_for(CAUSE_LIST, {"id": "c", "name": "Corvane Agro LLP"}, LISTING)
    assert c[0]["severity"] == "GOOD" and "restructuring" in c[0]["snippet"]


def test_a_name_inside_another_companys_name_is_not_a_match():
    assert nclt.records_for(CAUSE_LIST, {"id": "g", "name": "Global Medicines"}, LISTING) == []
    assert nclt.records_for(CAUSE_LIST, {"id": "a", "name": "Acme"}, LISTING) == [], \
        "a short name is not distinct enough to find in a list"
    assert nclt.records_for(CAUSE_LIST, {"id": "s",
                                         "name": "Tvm Global Medicines Pvt Ltd"}, LISTING)


# ------------------------------------------------------------------- in the monitor
@pytest.mark.asyncio
async def test_the_monitor_files_ratings_and_listings_and_reads_each_list_once(tmp_path,
                                                                              monkeypatch):
    lists_read: list[str] = []

    async def crisil(client, rows):
        return ratings.parse_crisil(CRISIL_JSON)

    async def icra(client, after):
        return [], after, []

    async def care(client, pages):
        return ratings.parse_care(CARE_JSON)

    async def index(client, pages=2):
        return nclt.index_rows(INDEX_HTML)

    async def one_list(client, url):
        lists_read.append(url)
        if "Chennai" in url:
            raise ValueError("not a PDF")
        return CAUSE_LIST

    monkeypatch.setattr(ratings, "fetch_crisil", crisil)
    monkeypatch.setattr(ratings, "fetch_icra", icra)
    monkeypatch.setattr(ratings, "fetch_care", care)
    monkeypatch.setattr(nclt, "fetch_index", index)
    monkeypatch.setattr(nclt, "fetch_list", one_list)
    monkeypatch.setattr(mon.asyncio, "sleep", _no_wait)
    m, filed = _monitor(tmp_path, [VELSTRA, QUORIN], FakeSearch(), ratings=True, nclt=True)
    await m.run("EVAM", full=True)
    rows: list[dict[str, Any]] = [row for _, _, row in filed if row["intel_type"] == "Regulatory"]
    sources = sorted({r["source"] for r in rows})
    assert sources == ["PULSE:CARE", "PULSE:CRISIL", "PULSE:NCLT"]
    velstra_nclt = [r for r in rows if r["entity_id"] == "v" and r["source"] == "PULSE:NCLT"]
    assert velstra_nclt and velstra_nclt[0]["signal"] == "AMBER"
    o = m.status("EVAM")["official"]
    assert o["NCLT"]["ok"] and "1 could not be read (Chennai Bench Court-II: not a PDF)" in \
        o["NCLT"]["detail"]
    assert o["CRISIL"]["matched"] == 2 and "Acuité" in m.status("EVAM")["not_covered"]
    # The next pass reads only the list that failed, and files nothing twice.
    before = len(filed)
    await m.run("EVAM", full=True)
    assert lists_read.count(LISTING["url"]) == 1 and len(lists_read) == 3
    assert len(filed) == before


async def _no_wait(_s: float) -> None:
    return None


# Chennai prints no full stop after the serial number, and the case number follows it.
CHENNAI_LIST = """204 CP/IB/250/CHE/2026 Main Case
For hearing
Sec 230 of the Act
First Firm Private Limited
VS
Second Firm Private Limited
205 C.P. (IB)/229/(CHE)/2026 Main Case
For hearing
Sec 9 Rule 6 of IBC,
2016
Orvane Contractors
Vs
Tessaly Enviro Technologies Pvt
Ltd
206 IA(IBC)/1894/CHE/2026
For liquidation
Third Firm Private Limited
Vs
Fourth Firm Private Limited
"""


def test_a_list_without_full_stops_is_still_split_into_its_matters():
    firm = {"id": "t", "name": "Tessaly Enviro Technologies Private Limited"}
    (m,) = nclt.find_matters(CHENNAI_LIST, firm)
    assert m["case_no"].startswith("C.P.(IB)/229") and m["respondent"] and not m["scheme"]
    assert m["parties"].startswith("Orvane Contractors Vs Tessaly")
    assert nclt.meaning(m)[0] == "BAD"


def test_a_coined_brand_is_found_under_its_registered_name():
    text = ("101.  C.P. (IB)/1200(MB)2026 Main Case New Application IBC Under Sec 9\n"
            "Solvantix Energy Private Limited\nVs\nOther Renewable Energies Private\nLimited\n")
    (m,) = nclt.find_matters(text, {"id": "n", "name": "Solvantix"})
    assert not m["respondent"] and m["case_no"].startswith("C.P.(IB)/1200")
    # An everyday word, or a name of another trade, is still not enough.
    assert nclt.find_matters(text.replace("Solvantix", "Future"), {"name": "Future"}) == []
    assert nclt.find_matters(text.replace("Solvantix Energy", "Solvantix Kapoor"),
                             {"name": "Solvantix"}) == []
