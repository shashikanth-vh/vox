"""Assistant reads — the facts Chitti answers "who is handling what" from.

Each test builds the desk the way people really write it (the same person as "Bhavana"
on one line and "Bhavana Rao" on another, a follow-up date already gone, an early
warning assigned by e-mail) and asserts the read tells that story under the caller's
RBAC, names what it matched, and returns ambiguity instead of guessing."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from tests.test_handover import ADMIN
from tests.test_increment4 import SVC, _accepted_line

pytestmark = pytest.mark.asyncio

BDRM_OTHER = {"X-User-Email": "someone@evamfinance.com", "X-User-Roles": "BDRM"}
LMS_OP = {"X-User-Email": "ops@evamfinance.com", "X-User-Roles": "LMS Operator"}


async def _person(client, name: str, full: str, email: str, role: str = "BDRM") -> None:  # noqa: ANN001
    r = await client.post("/v1/people", json={"name": name, "full_name": full,
                                               "role": role, "email": email}, headers=ADMIN)
    assert r.status_code == 201, r.text


async def _company(client, code: str, name: str) -> str:  # noqa: ANN001
    r = await client.post("/v1/entities", json={"code": code, "legal_name": name,
                                                 "sector": "Solar"}, headers=ADMIN)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _bhavana_desk(client) -> dict[str, str]:  # noqa: ANN001
    await _person(client, "Bhavana", "Bhavana Rao", "bhavana@evamfinance.com", "Deal Analyst")
    await _person(client, "Ravi", "Ravi Kumar", "ravi@evamfinance.com")
    sun = await _company(client, "SUN", "Sunrise Agro Private Limited")
    zeon = await _company(client, "ZEON", "Zeon Solar Private Limited")
    other = await _company(client, "OTH", "Other Works Limited")

    lend = await client.post("/v1/lending", json={
        "entity_id": sun, "stage": "Diligence", "amount_cr": 12.0, "pending_with": "Client",
        "rm": "Ravi", "analyst": "Bhavana"}, headers=ADMIN)
    assert lend.status_code == 201, lend.text
    syn = await client.post("/v1/syndication", json={
        "entity_id": zeon, "status": "Deal Sourced", "amount_cr": 40.0,
        "rm": "Bhavana Rao"}, headers=ADMIN)
    assert syn.status_code == 201, syn.text
    not_hers = await client.post("/v1/lending", json={
        "entity_id": other, "stage": "Diligence", "amount_cr": 3.0, "rm": "Ravi"}, headers=ADMIN)
    assert not_hers.status_code == 201, not_hers.text
    lead = await client.post("/v1/leads", json={
        "company": "Kintech Synergy", "sector": "Solar", "source": "BDRM", "rm": "Bhavana",
        "next_action": "Send term sheet",
        "next_action_date": (date.today() - timedelta(days=3)).isoformat()}, headers=ADMIN)
    assert lead.status_code == 201, lead.text
    inter = await client.post("/v1/interactions", json={
        "subject_type": "Entity", "subject_id": sun, "interaction_type": "Call",
        "summary": "Promoter delayed the equity infusion to March",
        "notes": "Equity infusion now expected after the board meeting.",
        "performed_by": "Bhavana"}, headers=ADMIN)
    assert inter.status_code in (200, 201), inter.text
    return {"sun": sun, "zeon": zeon, "other": other, "lending": lend.json()["id"]}


async def test_person_workload_matches_every_name_and_says_which(client):
    ids = await _bhavana_desk(client)
    # A deal over the same company's lending line: one story, not two rows.
    deal = await client.post("/v1/deals", json={"entity_id": ids["sun"], "product_type": "Lending",
                                                "analyst": "Bhavana"}, headers=ADMIN)
    assert deal.status_code == 201, deal.text
    r = await client.get("/v1/assistant/person", params={"q": "bhavana"}, headers=ADMIN)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["person"]["name"] == "Bhavana Rao"
    companies = {(ln["kind"], ln["company"]) for ln in body["live"]}
    assert ("Lending", "Sunrise Agro Private Limited") in companies
    assert ("Platform deal", "Zeon Solar Private Limited") in companies
    assert ("Lead", "Kintech Synergy") in companies
    # Ravi's own line is not hers.
    assert not any(ln["company"] == "Other Works Limited" for ln in body["live"])
    # The raw values it matched are shown, so a wrong match is visible.
    assert {"Bhavana", "Bhavana Rao"} <= set(body["matched_names"])
    roles = {ln["company"]: ln["role"] for ln in body["live"]}
    assert roles["Sunrise Agro Private Limited"] == "Analyst"
    assert roles["Zeon Solar Private Limited"] == "RM"
    # The follow-up date already gone waits on her.
    assert any(w["what"] == "overdue lead follow-up" and w["company"] == "Kintech Synergy"
               for w in body["waiting_on_them"])
    assert body["recent_interactions"][0]["company"] == "Sunrise Agro Private Limited"
    # No Access in tests: assignments could not be read, and the answer says so.
    assert any("assignments" in n for n in body["notes"])
    assert body["summary"]["live_amount_cr"] == 52.0
    assert not any(ln["kind"] == "Deal" for ln in body["live"])


async def test_person_query_that_fits_two_colleagues_is_returned_not_guessed(client):
    await _person(client, "Priya S", "Priya Shah", "priya.shah@evamfinance.com")
    await _person(client, "Priya N", "Priya Nair", "priya.nair@evamfinance.com")
    r = await client.get("/v1/assistant/person", params={"q": "priya"}, headers=ADMIN)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ambiguous"] is True
    assert {c["name"] for c in body["candidates"]} == {"Priya Shah", "Priya Nair"}


async def test_person_lookup_needs_the_roster_view(client):
    await _person(client, "Bhavana", "Bhavana Rao", "bhavana@evamfinance.com")
    r = await client.get("/v1/assistant/person", params={"q": "bhavana"}, headers=LMS_OP)
    assert r.status_code == 403


async def test_company_resolves_a_short_name_and_adds_days_in_stage(client):
    ids = await _bhavana_desk(client)
    r = await client.get("/v1/assistant/company", params={"q": "sunrise"}, headers=ADMIN)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["anchor"]["entity_id"] == ids["sun"]
    line = body["lending"][0]
    assert line["analyst"] == "Bhavana" and line["pending_with"] == "Client"
    assert "days_in_stage" in line and "ladder" not in line
    assert body["loan_book"]["servicing"] == "off"
    assert body["recent_activity"], "an Admin sees what moved on the company"


async def test_company_query_that_fits_two_companies_is_ambiguous(client):
    await _company(client, "SA1", "Surya Power One Limited")
    await _company(client, "SA2", "Surya Power Two Limited")
    r = await client.get("/v1/assistant/company", params={"q": "surya power"}, headers=ADMIN)
    assert r.status_code == 200, r.text
    assert r.json()["ambiguous"] is True
    assert len(r.json()["candidates"]) == 2


async def test_scoped_caller_sees_nothing_outside_their_book(client):
    ids = await _bhavana_desk(client)
    r = await client.get("/v1/assistant/company", params={"entity_id": ids["sun"]},
                         headers=BDRM_OTHER)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["lending"] == [] and body["loan_book"]["accounts"] == []
    # Not an Admin: the activity log is named as restricted, not silently empty.
    assert "activity_log" in body["restricted"]
    found = await client.get("/v1/assistant/find", params={"q": "sunrise"}, headers=BDRM_OTHER)
    assert found.status_code == 200
    assert found.json()["companies"] == []


async def test_disbursed_line_shows_its_loan_account_and_tranches(client, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "lms_enabled", True)
    monkeypatch.setattr(get_settings(), "service_api_keys", {"trn-key": "svc_workflows"})
    lid = await _accepted_line(client, monkeypatch)
    t = await client.post("/v1/internal/sanction-terms", json={
        "lending_id": lid, "amount_cr": 8.0, "rate_kind": "Fixed", "rate_pct": 15.0,
        "tenor_months": 54, "day_count": "365"}, headers=ADMIN)
    assert t.status_code == 201, t.text
    tr = await client.post(f"/v1/internal/lending/{lid}/tranches", json={
        "tranche_ref": "T1", "amount": 5.0, "disbursed_on": "2026-03-24"}, headers=SVC)
    assert tr.status_code == 201, tr.text
    eid = (await client.get(f"/v1/lending/{lid}", headers=ADMIN)).json()["entity_id"]
    r = await client.get("/v1/assistant/company", params={"entity_id": eid}, headers=ADMIN)
    assert r.status_code == 200, r.text
    book = r.json()["loan_book"]
    assert book["servicing"] == "on"
    assert book["accounts"][0]["amount"] == 5.0
    assert book["accounts"][0]["outstanding"] == 5.0
    assert book["accounts"][0]["status"] == "Standard"
    assert [t["ref"] for t in book["tranches"]] == ["T1"]
    line = r.json()["lending"][0]
    # Booked: Disbursed, or straight on to CP/CS Completed when the CS side had settled.
    assert line["stage"] in ("Disbursed", "CP/CS Completed")
    assert line["disbursed_amount"] == 5.0 and line["disbursement_date"]


async def test_notes_search_finds_what_was_said(client):
    await _bhavana_desk(client)
    r = await client.get("/v1/assistant/notes", params={"q": "equity infusion delay"},
                         headers=ADMIN)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["matching"] == "full-text"
    assert body["hits"] and body["hits"][0]["company"] == "Sunrise Agro Private Limited"
    assert "«" in body["hits"][0]["snippet"]


async def test_misspelt_colleague_is_still_found(client):
    await _bhavana_desk(client)
    r = await client.get("/v1/assistant/person", params={"q": "Bhavna"}, headers=ADMIN)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["person"]["name"] == "Bhavana Rao"
    assert body["summary"]["product_lines"] == 2


async def test_colleague_name_inside_a_company_name_is_not_taken_for_the_company(client):
    await _bhavana_desk(client)
    khu = await _company(client, "KHU", "Khurshnam Infra (Palitana, Bhavnagar)")
    r = await client.get("/v1/assistant/company", params={"q": "Bhavna"}, headers=ADMIN)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["found"] is False
    assert body["looks_like_person"]["name"] == "Bhavana Rao"
    found = await client.get("/v1/assistant/find", params={"q": "Bhavna"}, headers=ADMIN)
    assert found.json()["likely_person"]["name"] == "Bhavana Rao"
    # A company whose name is a whole word still wins.
    ok = await client.get("/v1/assistant/company", params={"q": "Khurshnam"}, headers=ADMIN)
    assert ok.json()["anchor"]["entity_id"] == khu


async def test_notes_for_a_short_name_that_fits_two_companies_search_both(client):
    ids = await _bhavana_desk(client)
    other_zeon = await _company(client, "ZEC", "Zeon Charging Private Limited")
    for eid, text in ((ids["zeon"], "Promoter Balaji will share the GST returns"),
                      (other_zeon, "Promoter asked for a revised term sheet")):
        r = await client.post("/v1/interactions", json={
            "subject_type": "Entity", "subject_id": eid, "interaction_type": "Call",
            "summary": text, "performed_by": "Bhavana"}, headers=ADMIN)
        assert r.status_code in (200, 201), r.text
    r = await client.get("/v1/assistant/notes", params={"q": "promoter", "company": "Zeon"},
                         headers=ADMIN)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["several_companies"] is True
    assert {h["company"] for h in body["hits"]} == {"Zeon Solar Private Limited",
                                                    "Zeon Charging Private Limited"}
    # Sunrise's promoter note is outside the companies asked about.
    assert all(h["company"] != "Sunrise Agro Private Limited" for h in body["hits"])


async def test_portfolio_names_stuck_lines_and_workload(client, db_session):
    from sqlalchemy import text

    ids = await _bhavana_desk(client)
    await db_session.execute(text(
        "UPDATE lending_tracker SET stage_updated_at = :d WHERE id = :i"),
        {"d": date.today() - timedelta(days=90), "i": ids["lending"]})
    await db_session.commit()
    r = await client.get("/v1/assistant/portfolio", headers=ADMIN)
    assert r.status_code == 200, r.text
    body = r.json()
    assert any(s["company"] == "Sunrise Agro Private Limited" and s["days_in_stage"] >= 90
               for s in body["stuck"])
    load = {w["name"]: w["lines"] for w in body["workload"]}
    # "Bhavana" on one row and "Bhavana Rao" on another are one colleague, under the
    # roster's name — so the desk view and her own answer agree.
    assert load.get("Ravi Kumar") == 2
    assert load.get("Bhavana Rao") == 2 and "Bhavana" not in load
    assert "leads are not counted" in body["workload_counts"]
    assert body["overdue_lead_followups_total"] == 1
    narrowed = await client.get("/v1/assistant/portfolio", params={"owner": "bhavana"},
                                headers=ADMIN)
    assert narrowed.status_code == 200, narrowed.text
    assert narrowed.json()["filters"]["owner"] == "Bhavana Rao"
    assert {s["company"] for s in narrowed.json()["stuck"]} == {"Sunrise Agro Private Limited"}


async def test_activity_is_admin_only_and_filters_by_person(client):
    await _bhavana_desk(client)
    denied = await client.get("/v1/assistant/activity", headers=BDRM_OTHER)
    assert denied.status_code == 403
    r = await client.get("/v1/assistant/activity", params={"days": 1}, headers=ADMIN)
    assert r.status_code == 200, r.text
    assert r.json()["count"] >= 1
    assert all(i["what"] for i in r.json()["items"])


async def test_pending_changes_follow_the_requests_screen_rule(client):
    ids = await _bhavana_desk(client)
    req = await client.post("/v1/requests", json={
        "subject_type": "Lending", "subject_id": ids["lending"], "field": "stage",
        "to_value": "Note Circulated", "note": "IC pack ready"},
        headers={"X-User-Email": "mgmt@evamfinance.com", "X-User-Roles": "Management"})
    assert req.status_code == 201, req.text
    admin = (await client.get("/v1/assistant/portfolio", headers=ADMIN)).json()
    assert admin["pending_changes"] == 1 and len(admin["pending_changes_list"]) == 1
    # A BD RM neither approves Lending nor raised it: the requests screen hides it, so must this.
    other = await client.get("/v1/assistant/portfolio", headers=BDRM_OTHER)
    assert other.status_code == 200, other.text
    assert not other.json()["pending_changes"]
    assert other.json()["pending_changes_list"] == []


def test_deal_and_lead_states_land_in_the_right_bucket():
    from types import SimpleNamespace

    from app.api.assistant import _line_state

    assert _line_state("Deal", SimpleNamespace(stage="Screened Out"))[1] == "dead"
    assert _line_state("Deal", SimpleNamespace(stage="Closed Won"))[1] == "done"
    assert _line_state("Deal", SimpleNamespace(stage="On Hold"))[1] == "hold"
    assert _line_state("Deal", SimpleNamespace(stage="In Pipeline"))[1] == "flight"
    assert _line_state("Lead", SimpleNamespace(status="On Hold", converted_deal_id=None))[1] == "hold"


def test_covenant_due_dates_keep_the_month_end():
    from app.api.assistant import _next_due

    assert _next_due(date(2026, 3, 31), "Quarterly", date(2026, 7, 1)) == date(2026, 9, 30)
    assert _next_due(date(2026, 1, 31), "Monthly", date(2026, 3, 1)) == date(2026, 3, 31)
    assert _next_due(date(2026, 5, 15), "Annual", date(2026, 1, 1)) == date(2026, 5, 15)


async def test_unknown_product_filter_is_refused(client):
    r = await client.get("/v1/assistant/portfolio", params={"product": "leads"}, headers=ADMIN)
    assert r.status_code == 422
