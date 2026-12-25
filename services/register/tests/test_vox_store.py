"""The VOX conversation store — statuses hold their line, edits are atomic and
audited, consent is immutable in the database itself, and erasure is the one
sanctioned exception (Build Specification, Sections 12 and 16)."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import text

pytestmark = pytest.mark.asyncio


def _as(email: str, roles: str) -> dict:
    return {"X-User-Email": email, "X-User-Roles": roles}


RECORDER = _as("ananda@evamfinance.com", "BDRM")
OTHER_RM = _as("chetan@evamfinance.com", "BDRM")
MGMT = _as("kannan@evamfinance.com", "Management")
ADMIN = _as("admin@evamfinance.com", "Admin")


def _report(quantum=25):
    cell = lambda v, c="high", **kw: {"value": v, "confidence": c, **kw}  # noqa: E731
    return {
        "detected_use_cases": ["lending"],
        "common": {
            "meeting_type": cell("in_person"),
            "meeting_date": cell("2026-08-20"),
            "location": cell("Whitefield", "medium"),
            "sector": cell("Renewables"),
            "subsector": cell("Solar-Developer", "medium"),
            "attendees_counterparty": cell(["R. Sharma"], "medium"),
            "key_discussion_points": cell(["40 MW under construction"]),
            "action_items": cell([], "n/a"),
            "next_steps": cell("Review DPR"),
            "follow_up_date": cell(None, "n/a"),
            "opportunity_assessment": cell("Strong sponsor.", "n/a"),
            "opportunity_score": cell(4, "medium", user_override=False),
            "opportunity_score_override_reason": cell(None, "n/a"),
            "competitive_intelligence": cell("", "n/a"),
            "data_quality_flags": cell([], "n/a"),
        },
        "lending": {
            "requirement_nature": cell("project_finance"),
            "requirement_quantum_cr": cell(quantum, "low"),
            "company_turnover_cr": cell(None, "n/a"),
            "existing_bankers": cell("SBI", "medium"),
            "project_location": cell("Karnataka", "medium"),
            "present_requirement": cell("~25 Cr project finance"),
            "remarks": cell(None, "n/a"),
        },
        "entity_candidates": ["Suryodaya EPC", "SBI"],
    }


async def _make(client: AsyncClient, **kw) -> dict:
    body = {"recording_mode": "post_meeting", **kw}
    r = await client.post("/v1/vox/conversations", json=body, headers=RECORDER)
    assert r.status_code == 201, r.text
    return r.json()


async def _to_ready(client: AsyncClient, cid: str, report=None) -> dict:
    for status in ("processing", "ready"):
        payload = {"status": status}
        if status == "ready":
            payload["structured_report"] = report or _report()
            payload["raw_transcript"] = "met suryodaya at whitefield, forty megawatt"
            payload["prompt_version"] = "v1"
            payload["registry_version"] = "v1"
        r = await client.patch(f"/v1/vox/conversations/{cid}/pipeline", json=payload)
        assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ create / replay

async def test_a_note_is_created_queued_and_a_retry_replays(client: AsyncClient):
    cap = f"cap-{uuid.uuid4()}"
    first = await _make(client, capture_id=cap)
    assert first["status"] == "queued"
    again = await client.post("/v1/vox/conversations",
                              json={"recording_mode": "post_meeting", "capture_id": cap},
                              headers=RECORDER)
    assert again.status_code == 201
    assert again.json()["id"] == first["id"] and again.json()["replayed"] is True


async def test_live_mode_cannot_exist_without_consent(client: AsyncClient):
    r = await client.post("/v1/vox/conversations", json={"recording_mode": "live"},
                          headers=RECORDER)
    assert r.status_code in (400, 422), r.text
    consent = await client.post("/v1/vox/consents", json={
        "certification_text": "I certify that everyone in this meeting has been told "
                              "it is being recorded, and consented."}, headers=RECORDER)
    assert consent.status_code == 201, consent.text
    r = await client.post("/v1/vox/conversations",
                          json={"recording_mode": "live", "consent_id": consent.json()["id"]},
                          headers=RECORDER)
    assert r.status_code == 201, r.text


# ----------------------------------------------------------------- status machine

async def test_the_status_machine_refuses_illegal_moves(client: AsyncClient):
    row = await _make(client)
    cid = row["id"]
    # queued -> ready skips processing: refused
    r = await client.patch(f"/v1/vox/conversations/{cid}/pipeline", json={"status": "ready"})
    assert r.status_code == 409, r.text
    await _to_ready(client, cid)
    # ready -> queued goes backwards: refused
    r = await client.patch(f"/v1/vox/conversations/{cid}/pipeline", json={"status": "queued"})
    assert r.status_code == 409, r.text


async def test_failure_retry_and_permanent_failure_paths(client: AsyncClient):
    row = await _make(client)
    cid = row["id"]
    r = await client.patch(f"/v1/vox/conversations/{cid}/pipeline",
                           json={"status": "processing"})
    assert r.status_code == 200
    r = await client.patch(f"/v1/vox/conversations/{cid}/pipeline",
                           json={"status": "processing_failed",
                                 "processing_error": "whisper timeout after 120s",
                                 "retry_increment": True})
    assert r.status_code == 200 and r.json()["retry_count"] == 1
    # retry goes back to processing, then a clean ready clears the error
    r = await client.patch(f"/v1/vox/conversations/{cid}/pipeline", json={"status": "processing"})
    assert r.status_code == 200
    out = await _to_ready(client, cid)
    assert out["processing_error"] is None
    # the terminal state exists and is reachable only from a failure
    r = await client.patch(f"/v1/vox/conversations/{cid}/pipeline",
                           json={"status": "failed_permanently"})
    assert r.status_code == 409


async def test_ready_denormalises_and_tags_use_cases(client: AsyncClient):
    row = await _make(client)
    out = await _to_ready(client, row["id"])
    assert out["sector"] == "Renewables" and out["subsector"] == "Solar-Developer"
    assert out["meeting_date"] == "2026-08-20"
    got = (await client.get(f"/v1/vox/conversations/{row['id']}", headers=OTHER_RM)).json()
    assert got["use_cases"] == ["lending"]


# ------------------------------------------------------------------- the edit path

async def test_the_recorder_edits_and_the_audit_remembers(client: AsyncClient):
    row = await _make(client)
    await _to_ready(client, row["id"])
    r = await client.post(f"/v1/vox/conversations/{row['id']}/edits", json={
        "edits": [{"field_path": "lending.requirement_quantum_cr",
                   "new_value": {"value": 30, "confidence": "high"}}],
    }, headers=RECORDER)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["changed"] == 1
    assert body["structured_report"]["lending"]["requirement_quantum_cr"]["value"] == 30


async def test_an_unrelated_rm_cannot_edit_but_management_can(client: AsyncClient):
    row = await _make(client)
    await _to_ready(client, row["id"])
    r = await client.post(f"/v1/vox/conversations/{row['id']}/edits", json={
        "edits": [{"field_path": "lending.requirement_quantum_cr",
                   "new_value": {"value": 99, "confidence": "high"}}]}, headers=OTHER_RM)
    assert r.status_code == 403, r.text
    r = await client.post(f"/v1/vox/conversations/{row['id']}/edits", json={
        "edits": [{"field_path": "lending.requirement_quantum_cr",
                   "new_value": {"value": 40, "confidence": "high"}}]}, headers=MGMT)
    assert r.status_code == 200, r.text


async def test_score_override_and_use_case_retag_flow_through_the_same_path(client: AsyncClient):
    row = await _make(client)
    await _to_ready(client, row["id"])
    r = await client.post(f"/v1/vox/conversations/{row['id']}/edits", json={
        "edits": [{"field_path": "common.opportunity_score",
                   "new_value": {"value": 5, "confidence": "n/a", "user_override": True}}],
        "use_cases": ["lending", "asset_monetisation"],
    }, headers=RECORDER)
    assert r.status_code == 200, r.text
    got = (await client.get(f"/v1/vox/conversations/{row['id']}")).json()
    assert sorted(got["use_cases"]) == ["asset_monetisation", "lending"]
    assert got["structured_report"]["common"]["opportunity_score"]["user_override"] is True


async def test_edits_keep_the_denormalised_columns_honest(client: AsyncClient):
    row = await _make(client)
    await _to_ready(client, row["id"])
    r = await client.post(f"/v1/vox/conversations/{row['id']}/edits", json={
        "edits": [{"field_path": "common.subsector",
                   "new_value": {"value": "Wind", "confidence": "high"}}]}, headers=RECORDER)
    assert r.status_code == 200
    assert r.json()["subsector"] == "Wind"


# ------------------------------------------------------------------ approve / list

async def test_a_long_meeting_summary_syncs_whole_after_approval(client: AsyncClient):
    """The 300-char headline column used to be ALL the interaction kept — the desk
    read "…plus provide" and never learned the 40 Cr that followed. The edit-sync
    now keeps summary a headline and lands the WHOLE text in notes, which the
    interaction row expands."""
    long_summary = ("Prashant met the promoter of Arcedo Systems Private Limited at "
                    "their office in Hyderabad. The meeting was attended by SBI as "
                    "lender. Discussion covered the company's funding requirement, "
                    "collateral position currently held by ICICI, and a proposal for "
                    "SBI to take over the ICICI facility plus provide an additional "
                    "1.5 Cr FD. SBI agreed in principle to fund up to 40 Cr against "
                    "25 percent collateral coverage. SBI team to review internally "
                    "and confirm next steps.")
    assert len(long_summary) > 300
    ent = await client.post("/v1/entities", json={
        "code": "ARCEDOTEST", "legal_name": "Arcedo Systems Private Limited",
        "entity_type": "Company"}, headers=MGMT)
    assert ent.status_code == 201, ent.text
    eid = ent.json()["id"]
    itx = await client.post("/v1/interactions", json={
        "subject_type": "Entity", "subject_id": eid,
        "interaction_type": "VOX conversation", "summary": "seed"}, headers=MGMT)
    assert itx.status_code == 201, itx.text
    iid = itx.json()["id"]

    report = _report()
    report["common"]["meeting_summary"] = {"value": long_summary, "confidence": "high"}
    row = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    await _to_ready(client, row["id"], report=report)
    r = await client.post(f"/v1/vox/conversations/{row['id']}/edits",
                          json={"entity_id": eid, "interaction_id": iid},
                          headers=RECORDER)
    assert r.status_code == 200, r.text
    assert (await client.post(f"/v1/vox/conversations/{row['id']}/approve",
                              headers=RECORDER)).status_code == 200

    # Any post-approval content edit re-syncs the interaction from the report.
    r = await client.post(f"/v1/vox/conversations/{row['id']}/edits", json={
        "edits": [{"field_path": "common.subsector",
                   "new_value": {"value": "Wind", "confidence": "high"}}]},
        headers=RECORDER)
    assert r.status_code == 200, r.text

    got = (await client.get(f"/v1/interactions/{iid}", headers=MGMT)).json()
    assert got["summary"].endswith("…") and len(got["summary"]) <= 300
    assert got["notes"] == long_summary, "the whole summary must survive filing"


async def test_lane_remarks_land_on_the_product_line_at_approval(client: AsyncClient):
    """The team's ask: "when loan is disbursed and as and when the repayment is done
    ... the user wants to update it in remarks" — the reviewed lending remarks cell
    REPLACES the line's status field at approval, audited, without anyone typing it
    twice. An empty cell never blanks a hand-written status, and a company with two
    lines in a lane is never guessed at."""
    ent = await client.post("/v1/entities", json={
        "code": "REMARKSCO", "legal_name": "Remarks Co Private Limited",
        "entity_type": "Company"}, headers=MGMT)
    assert ent.status_code == 201, ent.text
    eid = ent.json()["id"]
    deal = await client.post("/v1/deals", json={
        "entity_id": eid, "rm": "SD", "is_lending": True}, headers=MGMT)
    assert deal.status_code == 201, deal.text
    line = await client.post("/v1/lending", json={
        "entity_id": eid, "deal_id": deal.json()["id"], "stage": "Data Awaited",
        "amount_cr": 12, "remarks": "Documents received partially"}, headers=MGMT)
    assert line.status_code == 201, line.text

    report = _report()
    report["lending"]["remarks"] = {
        "value": "Disbursement of 2 Cr completed; first repayment due October.",
        "confidence": "high"}
    row = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    await _to_ready(client, row["id"], report=report)
    r = await client.post(f"/v1/vox/conversations/{row['id']}/edits",
                          json={"entity_id": eid}, headers=RECORDER)
    assert r.status_code == 200, r.text
    assert (await client.post(f"/v1/vox/conversations/{row['id']}/approve",
                              headers=RECORDER)).status_code == 200

    got = (await client.get(f"/v1/lending/{line.json()['id']}", headers=MGMT)).json()
    assert got["remarks"] == \
        "Disbursement of 2 Cr completed; first repayment due October.", \
        "the reviewed lane remarks replace the line's status"

    # The change is on the trail, old → new, attributed.
    trail = (await client.get("/v1/activity",
                              headers=_as("admin@evamfinance.com", "Admin"))).json()
    hits = [x for x in trail["items"] if x["resource_type"] == "lending_tracker"
            and "Disbursement of 2 Cr" in x["summary"]]
    assert hits and "Documents received partially" in hits[0]["summary"]


async def test_spoken_chases_and_replies_land_on_the_chase_board(client: AsyncClient):
    """"I chased Godrej, no response — Axis reverted with queries": at approval each
    reviewed lender update files as the SAME interaction the Log-chase / Log-reply
    buttons write, so the existing roll-up stamps the dates and note snapshots the
    chase board shows. An unknown lender name files nothing."""
    ent = await client.post("/v1/entities", json={
        "code": "CHASECO", "legal_name": "Chase Co Private Limited",
        "entity_type": "Company"}, headers=MGMT)
    eid = ent.json()["id"]
    deal = (await client.post("/v1/deals", json={
        "entity_id": eid, "rm": "SD", "is_syndication": True}, headers=MGMT)).json()
    tracker = (await client.post("/v1/syndication", json={
        "entity_id": eid, "deal_id": deal["id"]}, headers=MGMT)).json()
    for name in ("Godrej Capital", "Axis Finance", "Canara Bank"):
        made = await client.post(f"/v1/syndication/{tracker['id']}/lenders", json={
            "lender_name": name, "status": "IM Circulated"}, headers=MGMT)
        assert made.status_code == 201, made.text

    report = _report()
    report["detected_use_cases"] = ["syndication"]
    report["syndication"] = {
        "facility_nature": {"value": "term_loan", "confidence": "medium"},
        "lender_updates": {"value": [
            {"lender": "Godrej", "kind": "chase",
             "note": "Chased for the IM response; no reply yet, following up Friday."},
            {"lender": "Axis Finance", "kind": "reply",
             "note": "Credit raised queries on the security structure."},
            {"lender": "HDFC", "kind": "chase", "note": "not on this mandate"},
            # The model's borrowed action_items shape, no kind — must still file
            # (owner→lender, action→note, direction read from the verbs).
            {"owner": "Canara Bank", "deadline": "2026-09-15",
             "action": "Committed to revert with sanction terms"},
        ], "confidence": "high"}}
    row = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    await _to_ready(client, row["id"], report=report)
    await client.post(f"/v1/vox/conversations/{row['id']}/edits",
                      json={"entity_id": eid, "deal_id": deal["id"]}, headers=RECORDER)
    assert (await client.post(f"/v1/vox/conversations/{row['id']}/approve",
                              headers=RECORDER)).status_code == 200

    lenders = (await client.get(f"/v1/syndication/{tracker['id']}/lenders",
                                headers=MGMT)).json()
    by_name = {ln["lender_name"]: ln for ln in lenders}
    g = by_name["Godrej Capital"]
    assert g["chased_date"], "the chase stamped the board"
    assert "no reply yet" in (g["last_chase_note"] or "")
    a = by_name["Axis Finance"]
    assert a["response_date"], "the reply stamped the board"
    assert "queries on the security" in (a["last_reply_note"] or "")
    assert not by_name["Godrej Capital"]["response_date"], \
        "a chase never fakes a reply"
    c = by_name["Canara Bank"]
    assert c["response_date"], "the borrowed owner/action shape still files"
    assert "revert with sanction terms" in (c["last_reply_note"] or "")


async def test_misheard_lender_files_forgivingly_and_a_correction_files_after_approval(
        client: AsyncClient):
    """"Gurdwaj Capital" is what STT makes of "Godrej Capital": the closest
    mandate lender files when it is clearly ahead of every other one. A name
    near nothing on the mandate still files nothing — and fixing it in review
    AFTER approval files it then, exactly once: the filed interactions carry
    the conversation id, and that DB ledger keeps every re-run idempotent."""
    ent = await client.post("/v1/entities", json={
        "code": "FUZZYCO", "legal_name": "Fuzzy Co Private Limited",
        "entity_type": "Company"}, headers=MGMT)
    eid = ent.json()["id"]
    deal = (await client.post("/v1/deals", json={
        "entity_id": eid, "rm": "SD", "is_syndication": True}, headers=MGMT)).json()
    tracker = (await client.post("/v1/syndication", json={
        "entity_id": eid, "deal_id": deal["id"]}, headers=MGMT)).json()
    for name in ("Godrej Capital", "Axis Finance - Delhi", "Canara Bank - Delhi"):
        made = await client.post(f"/v1/syndication/{tracker['id']}/lenders", json={
            "lender_name": name, "status": "IM Circulated"}, headers=MGMT)
        assert made.status_code == 201, made.text

    report = _report()
    report["detected_use_cases"] = ["syndication"]
    report["syndication"] = {
        "facility_nature": {"value": "term_loan", "confidence": "medium"},
        "lender_updates": {"value": [
            {"lender": "Gurdwaj Capital", "kind": "chase",
             "note": "Chased for the IM response today; follow up Friday."},
            {"lender": "Sundaram Home", "kind": "reply",
             "note": "Reverted with queries."},  # nothing on this mandate is close
        ], "confidence": "medium"}}
    row = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    await _to_ready(client, row["id"], report=report)
    await client.post(f"/v1/vox/conversations/{row['id']}/edits",
                      json={"entity_id": eid, "deal_id": deal["id"]}, headers=RECORDER)
    assert (await client.post(f"/v1/vox/conversations/{row['id']}/approve",
                              headers=RECORDER)).status_code == 200

    lenders = (await client.get(f"/v1/syndication/{tracker['id']}/lenders",
                                headers=MGMT)).json()
    by_name = {ln["lender_name"]: ln for ln in lenders}
    assert by_name["Godrej Capital"]["chased_date"], \
        "the STT mangling files to its obvious mandate lender"
    assert not any(ln["response_date"] for ln in lenders), \
        "a name near nothing on the mandate files nothing"

    # The reviewer fixes the unknown name AFTER approval — it files then. The
    # Godrej chase rides along unchanged and must not file twice.
    def _fixed(conf: str) -> dict:
        return {"value": [
            {"lender": "Gurdwaj Capital", "kind": "chase",
             "note": "Chased for the IM response today; follow up Friday."},
            {"lender": "Canara Bank - Delhi", "kind": "reply",
             "note": "Reverted with queries."},
        ], "confidence": conf, "user_override": True}
    for conf in ("high", "medium"):     # two saves, both with changes — one filing
        r = await client.post(f"/v1/vox/conversations/{row['id']}/edits", json={
            "edits": [{"field_path": "syndication.lender_updates",
                       "new_value": _fixed(conf)}]}, headers=RECORDER)
        assert r.status_code == 200, r.text
    lenders = (await client.get(f"/v1/syndication/{tracker['id']}/lenders",
                                headers=MGMT)).json()
    by_name = {ln["lender_name"]: ln for ln in lenders}
    assert by_name["Canara Bank - Delhi"]["response_date"], \
        "a post-approval correction still reaches the board"
    filed = (await client.get("/v1/interactions", params={
        "subject_type": "Syndication", "subject_id": tracker["id"],
        "source": "VOX"}, headers=MGMT)).json()
    assert len(filed["items"]) == 2, "the DB ledger keeps every re-run idempotent"
    for it in filed["items"]:
        assert "vox_conversation_id" not in (it.get("key_intel") or {}), \
            "the ledger key is plumbing — it must never render as intelligence"

    # The panel autosaves while the reviewer types: a row often files BEFORE
    # its note exists. Typing the note afterwards must refresh the filed
    # entry's words and the board snapshot — dates untouched, still no new row.
    late = [
        {"lender": "Gurdwaj Capital", "kind": "chase",
         "note": "Chased for the IM response today; follow up Friday."},
        {"lender": "Canara Bank - Delhi", "kind": "reply",
         "note": "Reverted with queries; they can sanction 4 Cr."},
    ]
    r = await client.post(f"/v1/vox/conversations/{row['id']}/edits", json={
        "edits": [{"field_path": "syndication.lender_updates",
                   "new_value": {"value": late, "confidence": "high",
                                 "user_override": True}}]}, headers=RECORDER)
    assert r.status_code == 200, r.text
    by_name = {ln["lender_name"]: ln for ln in
               (await client.get(f"/v1/syndication/{tracker['id']}/lenders",
                                 headers=MGMT)).json()}
    assert "sanction 4 Cr" in (by_name["Canara Bank - Delhi"]["last_reply_note"] or ""), \
        "a note typed after the row filed still reaches the board"
    filed = (await client.get("/v1/interactions", params={
        "subject_type": "Syndication", "subject_id": tracker["id"],
        "source": "VOX"}, headers=MGMT)).json()
    assert len(filed["items"]) == 2, "the refreshed note never mints a second row"
    canara = [it for it in filed["items"] if "sanction 4 Cr" in (it.get("notes") or "")]
    assert canara and canara[0]["direction"] == "Inbound"


async def test_lane_remarks_never_guess_and_never_blank(client: AsyncClient):
    ent = await client.post("/v1/entities", json={
        "code": "TWOLINESCO", "legal_name": "Two Lines Co Private Limited",
        "entity_type": "Company"}, headers=MGMT)
    eid = ent.json()["id"]
    d1 = (await client.post("/v1/deals", json={
        "entity_id": eid, "rm": "SD", "is_lending": True}, headers=MGMT)).json()
    l1 = (await client.post("/v1/lending", json={
        "entity_id": eid, "deal_id": d1["id"], "stage": "Data Awaited",
        "amount_cr": 5, "remarks": "keep me"}, headers=MGMT)).json()
    d2 = (await client.post("/v1/deals", json={
        "entity_id": eid, "rm": "SD", "is_lending": True}, headers=MGMT)).json()
    l2 = (await client.post("/v1/lending", json={
        "entity_id": eid, "deal_id": d2["id"], "stage": "Diligence",
        "amount_cr": 8, "remarks": "keep me too"}, headers=MGMT)).json()

    # TWO lines, no deal pin → the sync must not guess.
    report = _report()
    report["lending"]["remarks"] = {"value": "New status", "confidence": "high"}
    row = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    await _to_ready(client, row["id"], report=report)
    await client.post(f"/v1/vox/conversations/{row['id']}/edits",
                      json={"entity_id": eid}, headers=RECORDER)
    assert (await client.post(f"/v1/vox/conversations/{row['id']}/approve",
                              headers=RECORDER)).status_code == 200
    for lid, expect in ((l1["id"], "keep me"), (l2["id"], "keep me too")):
        got = (await client.get(f"/v1/lending/{lid}", headers=MGMT)).json()
        assert got["remarks"] == expect, "ambiguity must never write a credit line"

    # A deal pin resolves it; an EMPTY cell never blanks a hand-written status.
    report2 = _report()
    report2["lending"]["remarks"] = {"value": None, "confidence": "n/a"}
    row2 = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    await _to_ready(client, row2["id"], report=report2)
    await client.post(f"/v1/vox/conversations/{row2['id']}/edits",
                      json={"entity_id": eid, "deal_id": d1["id"]}, headers=RECORDER)
    assert (await client.post(f"/v1/vox/conversations/{row2['id']}/approve",
                              headers=RECORDER)).status_code == 200
    got = (await client.get(f"/v1/lending/{l1['id']}", headers=MGMT)).json()
    assert got["remarks"] == "keep me", "an empty reviewed cell writes nothing"


async def test_approve_needs_ready_and_is_idempotent(client: AsyncClient):
    row = await _make(client)
    r = await client.post(f"/v1/vox/conversations/{row['id']}/approve", headers=RECORDER)
    assert r.status_code == 409  # still queued
    await _to_ready(client, row["id"])
    r = await client.post(f"/v1/vox/conversations/{row['id']}/approve", headers=RECORDER)
    assert r.status_code == 200 and r.json()["status"] == "submitted"
    again = await client.post(f"/v1/vox/conversations/{row['id']}/approve", headers=RECORDER)
    assert again.status_code == 200 and again.json()["replayed"] is True


async def test_everyone_reads_everything_and_mine_narrows(client: AsyncClient):
    mine = await _make(client, capture_id=f"mine-{uuid.uuid4()}")
    other = await client.post("/v1/vox/conversations",
                              json={"recording_mode": "post_meeting"}, headers=OTHER_RM)
    assert other.status_code == 201
    everyone = (await client.get("/v1/vox/conversations", headers=OTHER_RM)).json()
    ids = {i["id"] for i in everyone["items"]}
    assert mine["id"] in ids and other.json()["id"] in ids  # no privacy tier (D2)
    only_mine = (await client.get("/v1/vox/conversations", params={"mine": "true"},
                                  headers=RECORDER)).json()
    assert all(i["recorder_email"] == "ananda@evamfinance.com" for i in only_mine["items"])
    assert mine["id"] in {i["id"] for i in only_mine["items"]}


async def test_search_and_filters_find_the_conversation(client: AsyncClient):
    row = await _make(client)
    await _to_ready(client, row["id"])
    by_q = (await client.get("/v1/vox/conversations",
                             params={"q": "suryodaya"})).json()
    assert row["id"] in {i["id"] for i in by_q["items"]}
    by_uc = (await client.get("/v1/vox/conversations",
                              params={"use_case": "lending", "status": "ready"})).json()
    assert row["id"] in {i["id"] for i in by_uc["items"]}
    none = (await client.get("/v1/vox/conversations",
                             params={"q": "zebra-quantum-nonsense"})).json()
    assert row["id"] not in {i["id"] for i in none["items"]}


# ---------------------------------------------------- immutability in the database

async def test_consent_records_refuse_update_and_delete(client: AsyncClient, db_session):
    r = await client.post("/v1/vox/consents", json={
        "certification_text": "I certify the attendees were told and consented."},
        headers=RECORDER)
    cid = r.json()["id"]
    # ids are server-issued UUIDs; the SQL is the test's own probe, not user input
    for stmt in (f"UPDATE vox_consent_records SET certification_text='edited' WHERE id='{cid}'",  # noqa: S608
                 f"DELETE FROM vox_consent_records WHERE id='{cid}'"):  # noqa: S608
        with pytest.raises(Exception) as exc:
            await db_session.execute(text(stmt))
        assert "immutable" in str(exc.value) or "never changed" in str(exc.value)
        await db_session.rollback()


async def test_the_edit_trail_is_append_only(client: AsyncClient, db_session):
    row = await _make(client)
    await _to_ready(client, row["id"])
    await client.post(f"/v1/vox/conversations/{row['id']}/edits", json={
        "edits": [{"field_path": "lending.requirement_quantum_cr",
                   "new_value": {"value": 31, "confidence": "high"}}]}, headers=RECORDER)
    # the trigger's refusal surfaces as a driver-wrapped DB error; any raise is the point
    with pytest.raises(Exception):  # noqa: B017
        await db_session.execute(text(
            f"DELETE FROM vox_conversation_edits WHERE conversation_id='{row['id']}'"))  # noqa: S608
    await db_session.rollback()


async def test_erasure_removes_content_but_consent_and_log_survive(client: AsyncClient):
    consent = await client.post("/v1/vox/consents", json={
        "certification_text": "I certify the attendees were told and consented."},
        headers=RECORDER)
    consent_id = consent.json()["id"]
    row = await _make(client, capture_id=f"erase-{uuid.uuid4()}", consent_id=consent_id)
    await _to_ready(client, row["id"])
    await client.post(f"/v1/vox/conversations/{row['id']}/edits", json={
        "edits": [{"field_path": "lending.requirement_quantum_cr",
                   "new_value": {"value": 30, "confidence": "high"}}]}, headers=RECORDER)

    approved = await client.post(f"/v1/vox/conversations/{row['id']}/approve", headers=RECORDER)
    assert approved.status_code == 200

    denied = await client.post(f"/v1/vox/conversations/{row['id']}/erase", headers=RECORDER)
    assert denied.status_code == 403  # an approved record is the firm's, not the RM's

    erased = await client.post(f"/v1/vox/conversations/{row['id']}/erase", headers=ADMIN)
    assert erased.status_code == 200, erased.text
    got = (await client.get(f"/v1/vox/conversations/{row['id']}")).json()
    assert got["erased_at"] is not None
    assert got["raw_transcript"] is None and got["structured_report"] is None
    assert got["consent_id"] == consent_id  # the certification outlives the content
    # further edits and pipeline writes are refused
    r = await client.post(f"/v1/vox/conversations/{row['id']}/edits", json={
        "edits": [{"field_path": "lending.remarks",
                   "new_value": {"value": "x", "confidence": "high"}}]}, headers=ADMIN)
    assert r.status_code == 409
    again = await client.post(f"/v1/vox/conversations/{row['id']}/erase", headers=ADMIN)
    assert again.status_code == 200 and again.json()["replayed"] is True


# --------------------------------------------------- proposed lead / draft delete

async def test_a_proposed_lead_materialises_only_on_approve(client: AsyncClient):
    """Field feedback: 'create new lead' used to write the Lead the moment the
    button was tapped. Now the intent rides on the conversation and the register
    gains the lead exactly at approval."""
    row = await _make(client)
    cid = row["id"]
    await _to_ready(client, cid)
    r = await client.post(f"/v1/vox/conversations/{cid}/edits", json={
        "proposed_lead_company": "Adani Power", "proposed_lead_rm": "Chetan Malik",
    }, headers=RECORDER)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["proposed_lead_company"] == "Adani Power"
    assert body["lead_id"] is None
    # no lead exists yet
    leads = (await client.get("/v1/leads", params={"company": "Adani Power"},
                              headers=RECORDER)).json()
    assert not leads["items"]
    # approve births it, numbered, RM'd, sourced
    r = await client.post(f"/v1/vox/conversations/{cid}/approve", headers=RECORDER)
    assert r.status_code == 200, r.text
    approved = r.json()
    assert approved["lead_id"] is not None
    assert approved["proposed_lead_company"] is None
    lead = (await client.get(f"/v1/leads/{approved['lead_id']}", headers=RECORDER)).json()
    assert lead["company"] == "Adani Power"
    assert lead["rm"] == "Chetan Malik"
    assert lead["source_name"] == "VOX conversation"
    assert lead["lead_no"]  # auto-numbered like any lead


async def test_a_pinned_line_wins_over_a_stale_proposal(client: AsyncClient):
    """If the user proposed a lead but then pinned an existing line, approve must
    not create anything."""
    row = await _make(client)
    cid = row["id"]
    await _to_ready(client, cid)
    lead = await client.post("/v1/leads", json={"company": f"Existing {uuid.uuid4()}"},
                             headers=MGMT)
    assert lead.status_code == 201
    r = await client.post(f"/v1/vox/conversations/{cid}/edits", json={
        "proposed_lead_company": "Ghost Co", "lead_id": lead.json()["id"],
    }, headers=RECORDER)
    assert r.status_code == 200
    approved = (await client.post(f"/v1/vox/conversations/{cid}/approve",
                                  headers=RECORDER)).json()
    assert approved["lead_id"] == lead.json()["id"]
    ghosts = (await client.get("/v1/leads", params={"company": "Ghost Co"},
                               headers=RECORDER)).json()
    assert not ghosts["items"]


async def test_recorder_deletes_their_draft_but_not_an_approved_record(client: AsyncClient):
    row = await _make(client)
    cid = row["id"]
    await _to_ready(client, cid)
    # another RM cannot delete someone else's draft
    r = await client.post(f"/v1/vox/conversations/{cid}/erase", headers=OTHER_RM)
    assert r.status_code == 403
    # the recorder can — and it leaves the feeds
    r = await client.post(f"/v1/vox/conversations/{cid}/erase", headers=RECORDER)
    assert r.status_code == 200 and r.json()["erased_at"]
    listed = (await client.get("/v1/vox/conversations", headers=RECORDER)).json()
    assert cid not in {i["id"] for i in listed["items"]}
    listed_all = (await client.get("/v1/vox/conversations",
                                   params={"include_erased": "true"},
                                   headers=RECORDER)).json()
    assert cid in {i["id"] for i in listed_all["items"]}
    # an approved record refuses everyone but Admin
    row2 = await _make(client)
    await _to_ready(client, row2["id"])
    await client.post(f"/v1/vox/conversations/{row2['id']}/approve", headers=RECORDER)
    r = await client.post(f"/v1/vox/conversations/{row2['id']}/erase", headers=RECORDER)
    assert r.status_code == 403
    r = await client.post(f"/v1/vox/conversations/{row2['id']}/erase", headers=MGMT)
    assert r.status_code == 403
    r = await client.post(f"/v1/vox/conversations/{row2['id']}/erase", headers=ADMIN)
    assert r.status_code == 200 and r.json()["erased_at"]


# ------------------------------------------------ corrected transcript / regenerate

async def test_correct_transcript_and_regenerate_preserves_overrides(client: AsyncClient):
    """The Sarvodaya problem: one mis-heard name propagates everywhere. The fix —
    correct the transcript (original preserved, audited), regenerate the report,
    and the reviewer's own confirmed cells survive the rebuild."""
    row = await _make(client)
    cid = row["id"]
    await _to_ready(client, cid)
    # the reviewer overrides a cell, then corrects the transcript
    r = await client.post(f"/v1/vox/conversations/{cid}/edits", json={
        "edits": [{"field_path": "lending.requirement_quantum_cr",
                   "new_value": {"value": 30, "confidence": "high", "user_override": True}}],
        "corrected_transcript": "met SUYODAYA epc in whitefield, forty megawatt",
    }, headers=RECORDER)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["corrected_transcript"].startswith("met SUYODAYA")
    assert body["raw_transcript"] == "met suryodaya at whitefield, forty megawatt"  # evidence untouched

    # regenerate: report cleared, status back to processing, stage structuring
    r = await client.post(f"/v1/vox/conversations/{cid}/regenerate", headers=RECORDER)
    assert r.status_code == 200, r.text
    regen = r.json()
    assert regen["status"] == "processing"
    assert regen["structured_report"] is None
    assert regen["corrected_transcript"]          # the worker will structure THIS

    # the worker lands a fresh report — the override must ride back on top
    fresh = _report(quantum=25)                   # AI re-extracted 25 again
    r = await client.patch(f"/v1/vox/conversations/{cid}/pipeline", json={
        "status": "ready", "structured_report": fresh})
    assert r.status_code == 200, r.text
    after = r.json()
    cell = after["structured_report"]["lending"]["requirement_quantum_cr"]
    assert cell["value"] == 30 and cell["user_override"] is True

    # a second plain pipeline write must NOT re-apply anything (stash consumed)
    r = await client.patch(f"/v1/vox/conversations/{cid}/pipeline", json={
        "structured_report": _report(quantum=40)})
    assert r.json()["structured_report"]["lending"]["requirement_quantum_cr"]["value"] == 40


async def test_reanalysis_of_an_approved_record_returns_it_approved(client: AsyncClient):
    """An approved record whose transcript the desk corrects rebuilds its report
    and COMES BACK approved — with the filed timeline entry re-synced and the
    reviewer's overridden cells surviving the rebuild."""
    ent = await client.post("/v1/entities", json={
        "code": "VOXRSM1", "legal_name": "Resume Co", "entity_type": "Company"},
        headers=MGMT)
    eid = ent.json()["id"]
    itx = await client.post("/v1/interactions", json={
        "subject_type": "Entity", "subject_id": eid,
        "interaction_type": "VOX conversation", "summary": "old summary",
        "transcript": "old transcript", "performed_by": "Ananda H"}, headers=MGMT)
    iid = itx.json()["id"]

    row = await _make(client)
    cid = row["id"]
    await _to_ready(client, cid)
    await client.post(f"/v1/vox/conversations/{cid}/edits",
                      json={"entity_id": eid, "interaction_id": iid}, headers=RECORDER)
    await client.post(f"/v1/vox/conversations/{cid}/approve", headers=RECORDER)

    # the reviewer confirms a cell post-approval — it must survive the rebuild
    r = await client.post(f"/v1/vox/conversations/{cid}/edits", json={
        "edits": [{"field_path": "lending.requirement_quantum_cr",
                   "new_value": {"value": 50, "confidence": "high", "user_override": True}}],
        "corrected_transcript": "met SURYODAYA EPC: 50 crore, 90 megawatt"},
        headers=RECORDER)
    assert r.status_code == 200, r.text

    r = await client.post(f"/v1/vox/conversations/{cid}/regenerate", headers=RECORDER)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "processing"

    # the pipeline lands the fresh report — the row RETURNS approved
    fresh = _report(quantum=99)
    fresh["common"]["meeting_summary"] = {
        "value": "REBUILT: Suryodaya 50 Cr / 90 MW", "confidence": "n/a"}
    done = await client.patch(f"/v1/vox/conversations/{cid}/pipeline", json={
        "status": "ready", "structured_report": fresh})
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["status"] == "submitted"
    # the override outranked the re-extraction
    assert body["structured_report"]["lending"]["requirement_quantum_cr"]["value"] == 50
    # and the timeline entry tells the new story
    synced = (await client.get(f"/v1/interactions/{iid}", headers=MGMT)).json()
    assert synced["summary"] == "REBUILT: Suryodaya 50 Cr / 90 MW"
    assert synced["transcript"] == "met SURYODAYA EPC: 50 crore, 90 megawatt"


async def test_the_picked_line_owns_the_company_pin(client: AsyncClient):
    """Seen live with two same-named Greenpill companies: the reviewer picked
    GREENPILLREN-2's deal while the UI carried GREENPILLREN's entity id, and
    the conversation — with every later filing — landed on the wrong company.
    The register now derives the company FROM the picked line: a deal or lead
    pin whose parent disagrees with the sent entity_id is corrected, audited.
    A standalone lead (no parent yet) keeps the sent entity — the data heal."""
    e1 = (await client.post("/v1/entities", json={
        "code": "GREENPILL1", "legal_name": "Greenpill Renewable Energy Limited",
        "entity_type": "Company"}, headers=MGMT)).json()
    e2 = (await client.post("/v1/entities", json={
        "code": "GREENPILL2", "legal_name": "Greenpill Renewable Energy Limited",
        "entity_type": "Company"}, headers=MGMT)).json()
    deal2 = (await client.post("/v1/deals", json={
        "entity_id": e2["id"], "rm": "CM", "is_lending": True}, headers=MGMT)).json()

    # The wrong pairing the UI could send: e1's company with e2's deal.
    row = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    await _to_ready(client, row["id"])
    r = await client.post(f"/v1/vox/conversations/{row['id']}/edits",
                          json={"entity_id": e1["id"], "deal_id": deal2["id"]},
                          headers=RECORDER)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["entity_id"] == e2["id"], \
        "the deal's own parent outranks the sent entity id"
    assert body["deal_id"] == deal2["id"]

    # The filed interaction FOLLOWS a post-approval re-link: link one at e1,
    # approve, re-pin to e2's deal — the entry must land on e2's timeline
    # (the live miss: the conversation moved, the drawer's interaction did not).
    itx = (await client.post("/v1/interactions", json={
        "subject_type": "Entity", "subject_id": e1["id"],
        "interaction_type": "VOX conversation", "summary": "greenpill note",
        "performed_by": "Ananda H"}, headers=MGMT)).json()
    row3 = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    await _to_ready(client, row3["id"])
    await client.post(f"/v1/vox/conversations/{row3['id']}/edits",
                      json={"entity_id": e1["id"], "interaction_id": itx["id"]},
                      headers=RECORDER)
    assert (await client.post(f"/v1/vox/conversations/{row3['id']}/approve",
                              headers=RECORDER)).status_code == 200
    r3 = await client.post(f"/v1/vox/conversations/{row3['id']}/edits",
                           json={"entity_id": e1["id"], "deal_id": deal2["id"]},
                           headers=RECORDER)
    assert r3.status_code == 200, r3.text
    assert r3.json()["entity_id"] == e2["id"]
    moved = (await client.get(f"/v1/interactions/{itx['id']}", headers=MGMT)).json()
    assert moved["entity_id"] == e2["id"], \
        "the filed interaction follows the re-link to the right company"
    assert moved["deal_id"] == deal2["id"]
    assert moved["subject_type"] == "Deal" and moved["subject_id"] == deal2["id"]

    # A lead is now BORN linked (its company enters the master at creation), so a
    # lead pin derives the company from the lead itself — same rule as a deal's.
    lone = (await client.post("/v1/leads", json={
        "company": f"Standalone {uuid.uuid4()}"}, headers=MGMT)).json()
    assert lone["entity_id"], "a fresh lead carries its client master from birth"
    row2 = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    await _to_ready(client, row2["id"])
    r2 = await client.post(f"/v1/vox/conversations/{row2['id']}/edits",
                           json={"entity_id": e1["id"], "lead_id": lone["id"],
                                 "deal_id": ""},
                           headers=RECORDER)
    assert r2.status_code == 200, r2.text
    assert r2.json()["entity_id"] == lone["entity_id"]
    assert r2.json()["lead_id"] == lone["id"]

    # An UNLINKED lead still exists — same-named siblings leave the link to a
    # human (and the pre-existing book predates birth-linking). THERE the sent
    # entity stands: the heal path, unchanged.
    amb = (await client.post("/v1/leads", json={
        "company": "Greenpill Renewable Energy Limited"}, headers=MGMT)).json()
    assert amb["entity_id"] is None, "two same-named masters: never guessed between"
    row4 = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    await _to_ready(client, row4["id"])
    r4 = await client.post(f"/v1/vox/conversations/{row4['id']}/edits",
                           json={"entity_id": e1["id"], "lead_id": amb["id"],
                                 "deal_id": ""},
                           headers=RECORDER)
    assert r4.status_code == 200, r4.text
    assert r4.json()["entity_id"] == e1["id"]
    assert r4.json()["lead_id"] == amb["id"]


async def test_reanalysis_merges_new_lender_events_into_confirmed_rows(client: AsyncClient):
    """The live miss: the reviewer corrected the lender rows (override), then
    added "also got reply from Canara Bank" to the transcript and re-analyzed —
    and the preserved override swallowed the new event. lender_updates now
    MERGES on regeneration: confirmed rows stay exactly as confirmed, freshly
    spoken events for lenders they don't cover append and file — and the
    already-filed rows do not file twice (the DB ledger)."""
    ent = await client.post("/v1/entities", json={
        "code": "MERGECO", "legal_name": "Merge Co Private Limited",
        "entity_type": "Company"}, headers=MGMT)
    eid = ent.json()["id"]
    deal = (await client.post("/v1/deals", json={
        "entity_id": eid, "rm": "SD", "is_syndication": True}, headers=MGMT)).json()
    tracker = (await client.post("/v1/syndication", json={
        "entity_id": eid, "deal_id": deal["id"]}, headers=MGMT)).json()
    for name in ("Godrej Capital", "Axis Finance - Delhi", "Canara Bank - Delhi"):
        made = await client.post(f"/v1/syndication/{tracker['id']}/lenders", json={
            "lender_name": name, "status": "IM Circulated"}, headers=MGMT)
        assert made.status_code == 201, made.text

    report = _report()
    report["detected_use_cases"] = ["syndication"]
    report["syndication"] = {
        "facility_nature": {"value": "term_loan", "confidence": "medium"},
        "lender_updates": {"value": [
            {"lender": "Godrej Capital", "kind": "chase",
             "note": "Chased for the IM response; follow up Friday."},
            {"lender": "Axis Finance - Delhi", "kind": "reply",
             "note": "Came back with queries on security structures."},
        ], "confidence": "high", "user_override": True}}
    row = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    cid = row["id"]
    await _to_ready(client, cid, report=report)
    await client.post(f"/v1/vox/conversations/{cid}/edits",
                      json={"entity_id": eid, "deal_id": deal["id"]}, headers=RECORDER)
    assert (await client.post(f"/v1/vox/conversations/{cid}/approve",
                              headers=RECORDER)).status_code == 200

    # Transcript corrected to add the Canara reply; regenerate stashes the
    # override; the fresh extraction names the corrected spelling's mangled
    # twin (must NOT resurrect) and the new Canara event (must land).
    r = await client.post(f"/v1/vox/conversations/{cid}/edits", json={
        "corrected_transcript": "chased godrej; axis reverted; "
                                "also got reply from canara bank, can sanction 4 cr"},
        headers=RECORDER)
    assert r.status_code == 200, r.text
    assert (await client.post(f"/v1/vox/conversations/{cid}/regenerate",
                              headers=RECORDER)).status_code == 200
    fresh = _report()
    fresh["detected_use_cases"] = ["syndication"]
    fresh["syndication"] = {
        "facility_nature": {"value": "term_loan", "confidence": "medium"},
        "lender_updates": {"value": [
            {"lender": "Gurdwaj Capital", "kind": "chase",   # the mangled twin
             "note": "Chased about the IM today."},
            {"lender": "Axis Finance", "kind": "reply",
             "note": "Raised queries on security."},
            {"lender": "Canara Bank", "kind": "reply",
             "note": "They can sanction 4 Cr."},
        ], "confidence": "medium"}}
    done = await client.patch(f"/v1/vox/conversations/{cid}/pipeline", json={
        "status": "ready", "structured_report": fresh})
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["status"] == "submitted"
    merged = body["structured_report"]["syndication"]["lender_updates"]
    assert merged.get("user_override") is True, "the next re-analysis merges again"
    rows_ = merged["value"]
    assert [r_["lender"] for r_ in rows_] == \
        ["Godrej Capital", "Axis Finance - Delhi", "Canara Bank"], \
        "confirmed rows stay first and exactly as confirmed; only Canara appends"
    assert rows_[0]["note"] == "Chased for the IM response; follow up Friday."

    lenders = (await client.get(f"/v1/syndication/{tracker['id']}/lenders",
                                headers=MGMT)).json()
    by_name = {ln["lender_name"]: ln for ln in lenders}
    assert by_name["Canara Bank - Delhi"]["response_date"], \
        "the newly spoken reply reached the board on re-analysis"
    assert "sanction 4 Cr" in (by_name["Canara Bank - Delhi"]["last_reply_note"] or "")
    filed = (await client.get("/v1/interactions", params={
        "subject_type": "Syndication", "subject_id": tracker["id"],
        "source": "VOX"}, headers=MGMT)).json()
    assert len(filed["items"]) == 3, \
        "one interaction per event, across approve AND the re-analysis landing"


async def test_list_filters_by_lead_for_the_lead_only_dossier(client: AsyncClient):
    """A company that is still lead-only has no entity — its dossier is keyed by
    the lead, so the list must filter by lead_id."""
    lead = await client.post("/v1/leads", json={"company": f"LeadOnly {uuid.uuid4()}"},
                             headers=MGMT)
    assert lead.status_code == 201
    lid = lead.json()["id"]
    row = await _make(client)
    await _to_ready(client, row["id"])
    await client.post(f"/v1/vox/conversations/{row['id']}/edits",
                      json={"lead_id": lid}, headers=RECORDER)
    await client.post(f"/v1/vox/conversations/{row['id']}/approve", headers=RECORDER)
    got = (await client.get("/v1/vox/conversations",
                            params={"lead_id": lid, "status": "submitted"},
                            headers=RECORDER)).json()
    assert [i["id"] for i in got["items"]] == [row["id"]]


# ------------------------------------------------------------- concurrency races

async def test_parallel_approves_materialise_exactly_one_lead(client: AsyncClient):
    """The 150-user finding: two simultaneous Approve taps both passed the
    is-it-ready check and both created the proposed lead. The row lock makes
    the second serialize behind the first and replay idempotently."""
    import asyncio
    row = await _make(client)
    cid = row["id"]
    await _to_ready(client, cid)
    company = f"Race Co {uuid.uuid4()}"
    r = await client.post(f"/v1/vox/conversations/{cid}/edits", json={
        "proposed_lead_company": company, "proposed_lead_rm": "Chetan Malik",
    }, headers=RECORDER)
    assert r.status_code == 200

    results = await asyncio.gather(
        client.post(f"/v1/vox/conversations/{cid}/approve", headers=RECORDER),
        client.post(f"/v1/vox/conversations/{cid}/approve", headers=MGMT),
    )
    assert {r.status_code for r in results} == {200}
    assert sum(1 for r in results if r.json().get("replayed")) == 1
    leads = (await client.get("/v1/leads", params={"company": company},
                              headers=RECORDER)).json()
    assert len(leads["items"]) == 1        # one lead, not two


async def test_parallel_duplicate_captures_replay_not_500(client: AsyncClient):
    """Two simultaneous retries of the same upload race the existence check;
    the unique constraint keeps the data single and the loser replays."""
    import asyncio
    cap = f"race-{uuid.uuid4()}"
    body = {"recording_mode": "post_meeting", "capture_id": cap}
    results = await asyncio.gather(
        client.post("/v1/vox/conversations", json=body, headers=RECORDER),
        client.post("/v1/vox/conversations", json=body, headers=RECORDER),
    )
    assert all(r.status_code == 201 for r in results), [r.text for r in results]
    ids = {r.json()["id"] for r in results}
    assert len(ids) == 1                   # same conversation for both


async def test_post_approve_edits_resync_the_filed_interaction(client: AsyncClient):
    """The timeline is append-only at its public door, but a post-approval edit of an
    approved conversation must not leave the FILED interaction telling yesterday's
    story — the register owns both tables and re-derives summary/key_intel in the
    same transaction as the audited edit."""
    ent = await client.post("/v1/entities", json={
        "code": "VOXSYNC1", "legal_name": "Sync Co", "entity_type": "Company"},
        headers=MGMT)
    assert ent.status_code == 201, ent.text
    eid = ent.json()["id"]
    itx = await client.post("/v1/interactions", json={
        "subject_type": "Entity", "subject_id": eid,
        "interaction_type": "VOX conversation",
        "summary": "old summary", "key_intel": {"points": ["old point"]},
        "performed_by": "Ananda H"}, headers=MGMT)
    assert itx.status_code == 201, itx.text
    iid = itx.json()["id"]

    row = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    await _to_ready(client, row["id"])
    r = await client.post(f"/v1/vox/conversations/{row['id']}/edits",
                          json={"entity_id": eid, "interaction_id": iid}, headers=RECORDER)
    assert r.status_code == 200, r.text
    assert (await client.post(f"/v1/vox/conversations/{row['id']}/approve",
                              headers=RECORDER)).status_code == 200

    # a content edit AFTER approval — the summary cell changes
    r = await client.post(f"/v1/vox/conversations/{row['id']}/edits", json={
        "edits": [{"field_path": "common.key_discussion_points",
                   "new_value": {"value": ["REVISED: 45 MW, quotes compared"],
                                 "confidence": "high", "user_override": True}}]},
        headers=MGMT)
    assert r.status_code == 200, r.text

    got = await client.get(f"/v1/interactions/{iid}", headers=MGMT)
    assert got.status_code == 200, got.text
    synced = got.json()
    assert synced["summary"] == "REVISED: 45 MW, quotes compared"
    assert synced["key_intel"]["points"] == ["REVISED: 45 MW, quotes compared"]
    assert synced["key_intel"]["use_cases"] == ["lending"]
    # the per-lane geography map rides along, and the location column fills
    # from the meeting venue (falling back to the lane locations)
    assert synced["key_intel"]["locations"] == {"lending": "Karnataka"}
    assert synced["location"] == "Whitefield"

    # a LINK-only edit leaves the interaction content untouched
    lead = await client.post("/v1/leads", json={"entity_id": eid, "company": "Sync Co", "rm": "Ananda H"},
                             headers=MGMT)
    assert lead.status_code == 201, lead.text
    r = await client.post(f"/v1/vox/conversations/{row['id']}/edits",
                          json={"lead_id": lead.json()["id"]}, headers=MGMT)
    assert r.status_code == 200, r.text
    unchanged = (await client.get(f"/v1/interactions/{iid}", headers=MGMT)).json()
    assert unchanged["summary"] == "REVISED: 45 MW, quotes compared"


async def test_malformed_ids_are_the_callers_error_not_a_500(client: AsyncClient):
    """Found by the 90-minute live E2E: a non-UUID consent_id from a corrupted
    manifest crashed conversation creation with an unhandled 500."""
    r = await client.post("/v1/vox/conversations", json={
        "recording_mode": "live", "consent_id": "not-a-uuid"}, headers=RECORDER)
    assert r.status_code == 422, r.text
    row = await _make(client)
    r = await client.post(f"/v1/vox/conversations/{row['id']}/edits",
                          json={"lead_id": "garbage-id"}, headers=RECORDER)
    assert r.status_code == 422, r.text


async def test_maker_never_checks_their_own_stage_request(client: AsyncClient):
    """Maker-checker on the request flow: the requester — approver role or not —
    is refused on their own request; a different authority decides it."""
    ent = await client.post("/v1/entities", json={
        "code": "MKRCHK1", "legal_name": "Maker Checker Co", "entity_type": "Company"},
        headers=MGMT)
    assert ent.status_code == 201, ent.text
    lend = await client.post("/v1/lending", json={
        "entity_id": ent.json()["id"], "stage": "Diligence"}, headers=MGMT)
    assert lend.status_code == 201, lend.text
    # Management MAY raise a request (their choice to route through a second pair
    # of eyes even though they hold direct edit rights)
    req = await client.post("/v1/requests", json={
        "subject_type": "Lending", "subject_id": lend.json()["id"],
        "field": "stage", "to_value": "Note Circulated"}, headers=MGMT)
    assert req.status_code == 201, req.text
    rid = req.json()["id"]
    # ...but the SAME person never decides their own request
    r = await client.post(f"/v1/requests/{rid}/approve", json={}, headers=MGMT)
    assert r.status_code == 403, r.text
    assert "different approver" in r.text
    # a DIFFERENT authority approves it fine
    r = await client.post(f"/v1/requests/{rid}/approve", json={},
                          headers=_as("admin@evamfinance.com", "Admin"))
    assert r.status_code == 200, r.text


async def test_reupload_into_a_slot_supersedes_the_old_file(client: AsyncClient):
    """Found in the field: 'Replace' stacked a second live document in the slot and
    the dialog kept showing the first. Uploading into an occupied slot IS the
    replace — the old row becomes Superseded, chained to the successor."""
    import io
    ent = await client.post("/v1/entities", json={
        "code": "DOCSLOT1", "legal_name": "Doc Slot Co", "entity_type": "Company"},
        headers=MGMT)
    eid = ent.json()["id"]

    async def _up(name: str, content: bytes):
        return await client.post(
            f"/v1/entities/{eid}/documents/upload",
            files={"file": (name, io.BytesIO(content), "application/pdf")},
            data={"section": "fin", "slot_key": "af3",
                  "title": "Audited financials", "is_required": "true"},
            headers=MGMT)

    first = await _up("fy24.pdf", b"old bytes")
    assert first.status_code == 201, first.text
    second = await _up("fy25.pdf", b"new bytes")
    assert second.status_code == 201, second.text

    docs = (await client.get(f"/v1/entities/{eid}/documents", headers=MGMT)).json()
    slot = [d for d in docs if d.get("slot_key") == "af3"]
    live = [d for d in slot if d["status"] != "Superseded"]
    old = [d for d in slot if d["status"] == "Superseded"]
    assert len(live) == 1 and live[0]["original_filename"] == "fy25.pdf"
    assert len(old) == 1 and old[0]["superseded_by"] == live[0]["id"]


async def test_the_recovery_card_can_ask_whether_a_capture_landed(client: AsyncClient):
    """The 'unsent take recovered' card asks the register before it shows: a send
    that completed as the window closed leaves the LOCAL copy behind, and the
    capture_id filter is how the panel learns it is a done deal, not a ghost."""
    cap = f"landed-{uuid.uuid4()}"
    row = await _make(client, capture_id=cap)
    hit = (await client.get("/v1/vox/conversations",
                            params={"capture_id": cap}, headers=RECORDER)).json()
    assert hit["total"] == 1 and hit["items"][0]["id"] == row["id"]
    miss = (await client.get("/v1/vox/conversations",
                             params={"capture_id": f"never-{uuid.uuid4()}"},
                             headers=RECORDER)).json()
    assert miss["total"] == 0 and miss["items"] == []


async def test_the_engine_choice_rides_the_row_and_switches_on_regenerate(client: AsyncClient):
    """The vendor-blind A/B: the recorder's engine choice ("default"|"regional")
    is stored at creation, echoed in every read, and switchable at regenerate —
    same transcript, other engine — with the switch audited. Junk is refused at
    the schema; absence means the box default and stays NULL."""
    row = await _make(client, capture_id=f"cap-{uuid.uuid4()}", engine="regional")
    assert row["engine"] == "regional"

    plain = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    assert plain["engine"] is None

    bad = await client.post("/v1/vox/conversations", json={
        "recording_mode": "post_meeting", "engine": "anthropic"}, headers=RECORDER)
    assert bad.status_code == 422

    # Regenerate with the OTHER engine: the row remembers the new choice.
    await _to_ready(client, row["id"])
    r = await client.post(f"/v1/vox/conversations/{row['id']}/regenerate",
                          json={"engine": "default"}, headers=RECORDER)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["engine"] == "default"
    assert body["processing_stage"] == "structuring"

    # A bodyless regenerate keeps the row's engine untouched.
    await _to_ready(client, row["id"])
    r2 = await client.post(f"/v1/vox/conversations/{row['id']}/regenerate",
                           headers=RECORDER)
    assert r2.status_code == 200, r2.text
    assert r2.json()["engine"] == "default"


# ------------------------------------------------- two readings, one approved

async def test_both_readings_land_and_the_reviewer_picks_by_swapping(client: AsyncClient):
    """Both engines read the same transcript: the second reading lands beside the
    first, choosing the OTHER engine swaps it into structured_report (every
    later path reads only that), the pick is audited, and approval records the
    winner. Filter columns follow the chosen report."""
    row = await _make(client, capture_id=f"cap-{uuid.uuid4()}", engine="default")
    alt = _report(quantum=40)
    alt["common"]["sector"] = {"value": "Infrastructure", "confidence": "high"}
    r = await client.patch(f"/v1/vox/conversations/{row['id']}/pipeline",
                           json={"status": "processing"})
    assert r.status_code == 200, r.text
    r = await client.patch(f"/v1/vox/conversations/{row['id']}/pipeline", json={
        "status": "ready", "structured_report": _report(), "raw_transcript": "forty megawatt",
        "structured_report_alt": alt, "engine_alt": "regional",
        "prompt_version": "v1", "registry_version": "v1"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["engine"] == "default" and body["engine_alt"] == "regional"
    assert body["chosen_engine"] is None
    assert body["structured_report_alt"]["lending"]["requirement_quantum_cr"]["value"] == 40
    assert body["sector"] == "Renewables"

    # The listing row says a second reading exists without carrying it.
    one = (await client.get(f"/v1/vox/conversations/{row['id']}", headers=RECORDER)).json()
    assert one["engine_alt"] == "regional"
    assert "structured_report_alt" in one

    # Pick the regional reading: the reports swap, the filters follow.
    r = await client.post(f"/v1/vox/conversations/{row['id']}/choose",
                          json={"engine": "regional"}, headers=RECORDER)
    assert r.status_code == 200, r.text
    picked = r.json()
    assert picked["chosen_engine"] == "regional"
    assert picked["engine"] == "regional" and picked["engine_alt"] == "default"
    assert picked["structured_report"]["lending"]["requirement_quantum_cr"]["value"] == 40
    assert picked["structured_report_alt"]["lending"]["requirement_quantum_cr"]["value"] == 25
    assert picked["sector"] == "Infrastructure"

    # Change of mind: back to default swaps again.
    r = await client.post(f"/v1/vox/conversations/{row['id']}/choose",
                          json={"engine": "default"}, headers=RECORDER)
    assert r.status_code == 200, r.text
    assert r.json()["engine"] == "default"
    assert r.json()["structured_report"]["lending"]["requirement_quantum_cr"]["value"] == 25
    assert r.json()["sector"] == "Renewables"

    # Approve: the winner is written on the row and in the audit.
    r = await client.post(f"/v1/vox/conversations/{row['id']}/choose",
                          json={"engine": "regional"}, headers=RECORDER)
    approved = await client.post(f"/v1/vox/conversations/{row['id']}/approve", headers=RECORDER)
    assert approved.status_code == 200, approved.text
    assert approved.json()["approved_engine"] == "regional"
    # And no more swapping once approved.
    late = await client.post(f"/v1/vox/conversations/{row['id']}/choose",
                             json={"engine": "default"}, headers=RECORDER)
    assert late.status_code == 409


async def test_choose_refuses_an_engine_that_has_no_reading(client: AsyncClient):
    row = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    await _to_ready(client, row["id"])
    r = await client.post(f"/v1/vox/conversations/{row['id']}/choose",
                          json={"engine": "regional"}, headers=RECORDER)
    assert r.status_code == 409
    # The primary itself is always choosable (a no-op pick).
    r = await client.post(f"/v1/vox/conversations/{row['id']}/choose",
                          json={"engine": "default"}, headers=RECORDER)
    assert r.status_code == 200 and r.json()["chosen_engine"] == "default"


async def test_a_failed_second_engine_is_a_note_not_a_block(client: AsyncClient):
    row = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    await client.patch(f"/v1/vox/conversations/{row['id']}/pipeline", json={"status": "processing"})
    r = await client.patch(f"/v1/vox/conversations/{row['id']}/pipeline", json={
        "status": "ready", "structured_report": _report(), "raw_transcript": "x",
        "engine_alt": "regional", "alt_error": "SarvamError: 429 rate limited"})
    assert r.status_code == 200, r.text
    assert r.json()["alt_error"].startswith("SarvamError")
    assert r.json()["structured_report_alt"] is None
    approved = await client.post(f"/v1/vox/conversations/{row['id']}/approve", headers=RECORDER)
    assert approved.json()["approved_engine"] == "default"


async def test_regenerate_clears_both_readings_and_the_pick(client: AsyncClient):
    row = await _make(client, capture_id=f"cap-{uuid.uuid4()}", engine="default")
    await client.patch(f"/v1/vox/conversations/{row['id']}/pipeline", json={"status": "processing"})
    await client.patch(f"/v1/vox/conversations/{row['id']}/pipeline", json={
        "status": "ready", "structured_report": _report(), "raw_transcript": "x",
        "structured_report_alt": _report(40), "engine_alt": "regional"})
    await client.post(f"/v1/vox/conversations/{row['id']}/choose",
                      json={"engine": "regional"}, headers=RECORDER)
    r = await client.post(f"/v1/vox/conversations/{row['id']}/regenerate", headers=RECORDER)
    assert r.status_code == 200, r.text
    assert r.json()["structured_report_alt"] is None
    assert r.json()["engine_alt"] is None
    assert r.json()["chosen_engine"] is None


async def test_the_scoreboard_counts_only_dual_runs_that_were_approved(client: AsyncClient):
    """Three approved takes: two with both readings (one each way) and one with a
    single reading. The scoreboard counts the two, by engine and by month."""
    async def dual(pick: str) -> None:
        row = await _make(client, capture_id=f"cap-{uuid.uuid4()}", engine="default")
        await client.patch(f"/v1/vox/conversations/{row['id']}/pipeline", json={"status": "processing"})
        await client.patch(f"/v1/vox/conversations/{row['id']}/pipeline", json={
            "status": "ready", "structured_report": _report(), "raw_transcript": "x",
            "structured_report_alt": _report(40), "engine_alt": "regional"})
        await client.post(f"/v1/vox/conversations/{row['id']}/choose",
                          json={"engine": pick}, headers=RECORDER)
        r = await client.post(f"/v1/vox/conversations/{row['id']}/approve", headers=RECORDER)
        assert r.status_code == 200, r.text

    before = (await client.get("/v1/vox/engine-stats", headers=RECORDER)).json()
    await dual("default")
    await dual("regional")
    single = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    await _to_ready(client, single["id"])
    await client.post(f"/v1/vox/conversations/{single['id']}/approve", headers=RECORDER)

    after = (await client.get("/v1/vox/engine-stats", headers=RECORDER)).json()
    assert after["dual_runs_approved"] == before["dual_runs_approved"] + 2
    assert after["approved"]["default"] == before["approved"]["default"] + 1
    assert after["approved"]["regional"] == before["approved"]["regional"] + 1
    assert after["share"]["default"] is not None
    this_month = next(m for m in after["by_month"] if m["month"] == after["by_month"][0]["month"])
    assert this_month["default"] >= 1 and this_month["regional"] >= 1


async def test_a_manual_retry_resets_the_strikes_on_a_permanently_failed_row(client: AsyncClient):
    row = await _make(client, capture_id=f"cap-{uuid.uuid4()}")
    for payload in ({"status": "processing"},
                    {"status": "processing_failed", "processing_error": "STT down", "retry_increment": True},
                    {"status": "failed_permanently"}):
        r = await client.patch(f"/v1/vox/conversations/{row['id']}/pipeline", json=payload)
        assert r.status_code == 200, r.text
    assert r.json()["retry_count"] == 1
    r = await client.patch(f"/v1/vox/conversations/{row['id']}/pipeline",
                           json={"status": "processing", "retry_reset": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "processing"
    assert r.json()["retry_count"] == 0
    assert r.json()["processing_error"] is None
