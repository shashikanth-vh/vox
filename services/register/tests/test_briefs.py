"""Release 427: the brief of everything logged against a company. PULSE writes it with
Sarvam; the Register keeps it, says what it covers, and hands PULSE the log to read."""

from __future__ import annotations

from httpx import AsyncClient

from app.repositories import briefs
from tests.test_duplicates import ADMIN, _entity

BRIEF = {"brief": "Inframat is  raising ₹30 Cr; IndusInd has issued a revised sanction.",
         "parties": [{"party": "IndusInd Bank", "status": "Revised sanction, 14 Dec"},
                     {"party": "", "status": "x"}],
         "open": ["Send AU details on letterhead", "  "], "watch": "CEO's past defaults", "extra": "dropped"}


async def _log(client: AsyncClient, eid: str, summary: str, *, at: str = "2026-12-20T09:00:00Z",
               typ: str = "Email / Written Correspondence", source: str = "Email", **more) -> None:
    r = await client.post("/v1/interactions", headers=ADMIN, json={
        "subject_type": "Entity", "subject_id": eid, "interaction_type": typ, "source": source,
        "summary": summary, "occurred_at": at, **more})
    assert r.status_code == 201, r.text


def test_each_entry_has_a_kind():
    from types import SimpleNamespace as E

    kinds = [briefs.kind_of(E(interaction_type=t, source=s)) for t, s in (
        ("Email / Written Correspondence", "Email"), ("VOX conversation", "VOX"), ("Phone Call", "Manual"),
        ("Virtual Meeting / Video Call", "Manual"), ("Site Visit / Due Diligence", None),
        ("WhatsApp / Text Message", None), ("Meeting", "VOX"), ("Something else", None))]
    assert kinds == ["email", "vox", "call", "meeting", "meeting", "message", "vox", "note"]


def test_the_writers_answer_is_cut_to_what_the_screen_shows():
    out = briefs.clean(BRIEF)
    assert out == {"brief": "Inframat is raising ₹30 Cr; IndusInd has issued a revised sanction.",
                   "parties": [{"party": "IndusInd Bank", "status": "Revised sanction, 14 Dec"}],
                   "open": [{"what": "Send AU details on letterhead"}], "watch": ["CEO's past defaults"],
                   "timeline": []}
    assert briefs.clean({"brief": " "}) is None and briefs.clean("text") is None
    # 430: a lender's stage, and who owes each step by when
    out = briefs.clean({"brief": "x", "parties": [
        {"party": "IndusInd Bank", "stage": "sanctioned", "status": "Revised sanction, 14 Dec"},
        {"party": "Credlix", "stage": "Almost there", "status": "Waiting on GST data"}],
        "open": [{"who": "Evam Finance", "what": "Send the signed KFS", "by": "5 Jan 2027"},
                 {"who": "The company", "what": " "}, "Chase HDFC"]})
    assert out["parties"] == [
        {"party": "IndusInd Bank", "status": "Revised sanction, 14 Dec", "stage": "Sanctioned"},
        {"party": "Credlix", "status": "Waiting on GST data"}]
    assert out["open"] == [{"what": "Send the signed KFS", "who": "Evam Finance", "by": "5 Jan 2027"},
                           {"what": "Chase HDFC"}]
    # 435: when a lender was first and last heard of, which entry a step is from, the timeline —
    # a date is a whole date or it is left out
    out = briefs.clean({"brief": "x", "parties": [
        {"party": "IndusInd Bank", "status": "s", "since": "2026-04-02", "as_of": "2026-12-29"},
        {"party": "Kotak", "status": "s", "since": "March", "as_of": 20260310}],
        "open": [{"what": "Send the KFS", "since": "2026-12-29"}, {"what": "Chase", "since": "last week"}],
        "timeline": [{"at": "2026-04-03", "what": "The IM went out"}, {"at": "Sept 2026", "what": "Dropped"},
                     {"at": "2026-05-01"}, "a string", {"what": "no date"}]})
    assert out["parties"] == [
        {"party": "IndusInd Bank", "status": "s", "since": "2026-04-02", "as_of": "2026-12-29"},
        {"party": "Kotak", "status": "s"}]
    assert out["open"] == [{"what": "Send the KFS", "since": "2026-12-29"}, {"what": "Chase"}]
    assert out["timeline"] == [{"at": "2026-04-03", "what": "The IM went out"},
                               {"at": "Sept 2026", "what": "Dropped"}]


def test_a_next_step_that_says_there_is_none_is_not_one():
    """Staging: "next: None stated; data already shared via Fixed Asset Excel attachment"
    stood in the log as a next step and was counted among the entries that have one."""
    from types import SimpleNamespace as E

    for said in ("None stated; data already shared via Fixed Asset Excel attachment", "N/A", "nil",
                 "No further action", "Nothing pending", " none ", "", None):
        assert briefs.next_step(said) == "", said
    for said in ("Send AU details", "Nonetheless, chase HDFC", "Note the margin and revert",
                 "No reply yet: chase"):
        assert briefs.next_step(said) == said
    from datetime import UTC, datetime

    rows = [E(interaction_type="Phone Call", source="Manual", direction="Inbound", next_action=n,
              occurred_at=datetime(2026, 12, 1, tzinfo=UTC)) for n in ("None stated", "Send the KFS", None)]
    assert briefs.facts(rows)["open"] == 1


async def test_a_brief_is_asked_for_written_and_goes_stale_with_the_log(client: AsyncClient):
    eid = await _entity(client)
    url = f"/v1/entities/{eid}/interactions/brief"

    # nothing logged: nothing to brief, and asking does not queue anything
    view = (await client.get(url, headers=ADMIN)).json()
    assert view["brief"] is None and view["total"] == 0 and not view["stale"] and not view["writing"]
    assert (await client.post(url, headers=ADMIN)).json()["writing"] is False

    await _log(client, eid, "IndusInd sent the revised sanction", at="2026-12-14T09:00:00Z",
               direction="Inbound", contact_name="Praveen Moses", next_action="Send AU details",
               key_intel={"decisions": ["Margin stays at 25%"], "amounts": ["₹30.00 Cr"], "signal": "AMBER",
                          "signal_reason": "Guarantee not yet released"})
    await _log(client, eid, "Spoke with Siemens on the ₹10 Cr term loan", at="2026-09-22T09:00:00Z",
               typ="VOX conversation", source="VOX", performed_by="Prateek Seth")
    view = (await client.get(url, headers=ADMIN)).json()
    assert view["stale"] and view["new_since"] == 2 and not view["writing"]
    assert view["facts"]["total"] == 2 and view["facts"]["open"] == 1 and view["facts"]["inbound"] == 1
    assert [(k["kind"], k["count"]) for k in view["facts"]["kinds"]] == [("email", 1), ("vox", 1)]
    assert view["facts"]["first"].startswith("2026-09-22") and view["facts"]["last"].startswith("2026-12-14")

    # somebody opens the folder: the company joins the waiting list (once)
    assert (await client.post(url, headers=ADMIN)).json()["writing"] is True
    assert (await client.post(url, headers=ADMIN)).json()["writing"] is True
    owed = (await client.get("/v1/interactions/briefs/owed", headers=ADMIN, params={"limit": 10})).json()
    mine = [i for i in owed["items"] if i["entity_id"] == eid]
    assert len(mine) == 1 and mine[0]["total"] == 2 and mine[0]["left_out"] == 0
    first, last = mine[0]["entries"]                         # oldest first, as the writer reads it
    assert first == {"at": "2026-09-22", "kind": "VOCX conversation", "by": "Prateek Seth",
                     "summary": "Spoke with Siemens on the ₹10 Cr term loan"}
    assert last["decisions"] == ["Margin stays at 25%"] and last["amounts"] == ["₹30.00 Cr"]
    assert last["signal"] == "AMBER: Guarantee not yet released" and last["next"] == "Send AU details"
    assert last["with"] == "Praveen Moses" and last["direction"] == "Inbound"

    # PULSE hands the brief back
    r = await client.post("/v1/interactions/briefs/written", headers=ADMIN, json={
        "entity_id": eid, "fingerprint": mine[0]["fingerprint"], "covers": 2, "brief": BRIEF,
        "engine": "sarvam:sarvam-105b-conversations"})
    assert r.status_code == 200 and r.json() == {"ok": True, "kept": True}, r.text
    view = (await client.get(url, headers=ADMIN)).json()
    assert view["brief"]["parties"] == [{"party": "IndusInd Bank", "status": "Revised sanction, 14 Dec"}]
    assert view["covers"] == 2 and not view["stale"] and not view["writing"] and view["new_since"] == 0
    assert view["engine"].startswith("sarvam:") and view["written_at"] and view["error"] is None
    owed = (await client.get("/v1/interactions/briefs/owed", headers=ADMIN, params={"limit": 10})).json()
    assert not [i for i in owed["items"] if i["entity_id"] == eid]

    # a new e-mail: the brief is kept and marked as behind by one
    await _log(client, eid, "IndusInd asked for AU details on letterhead", at="2026-12-18T09:00:00Z")
    view = (await client.get(url, headers=ADMIN)).json()
    assert view["brief"] and view["stale"] and view["new_since"] == 1 and view["total"] == 3

    # the writer fails: the old brief stays, the reason shows, nobody waits
    await client.post(url, headers=ADMIN)
    r = await client.post("/v1/interactions/briefs/written", headers=ADMIN, json={
        "entity_id": eid, "fingerprint": "3:x", "covers": 3,
        "error": "Sarvam is not available to PULSE: SARVAM_API_KEY is not set for the mail engine"})
    assert r.json() == {"ok": True, "kept": False}, r.text
    view = (await client.get(url, headers=ADMIN)).json()
    assert view["brief"]["brief"].startswith("Inframat") and view["covers"] == 2 and view["stale"]
    assert view["error"].startswith("Sarvam is not available") and not view["writing"]
    # asking again clears the reason
    assert (await client.post(url, headers=ADMIN)).json()["error"] is None


async def test_only_the_writer_reads_the_waiting_list(client: AsyncClient):
    eid = await _entity(client)
    rm = {"X-User-Email": "rm@evamfinance.com", "X-User-Roles": "BD RM"}
    assert (await client.get("/v1/interactions/briefs/owed", headers=rm)).status_code in (401, 403)
    r = await client.post("/v1/interactions/briefs/written", headers=rm, json={
        "entity_id": eid, "fingerprint": "1:x", "brief": BRIEF})
    assert r.status_code in (401, 403), r.text
    # a brief nobody asked for is not taken
    r = await client.post("/v1/interactions/briefs/written", headers=ADMIN, json={
        "entity_id": eid, "fingerprint": "1:x", "brief": BRIEF})
    assert r.status_code == 404, r.text
    assert (await client.post("/v1/entities/00000000-0000-0000-0000-00000000dead/interactions/brief",
                              headers=ADMIN)).status_code == 404


async def test_pulses_own_key_opens_the_waiting_list_and_nothing_else_of_the_company(client: AsyncClient):
    """PULSE reads a company's log only through the waiting list, on the write_briefs
    grant; the company's timeline and its brief stay closed to it, and another service
    that may log interactions may not read the list."""
    from app.core.config import get_settings

    eid = await _entity(client)
    await _log(client, eid, "IndusInd sent the revised sanction")
    assert (await client.post(f"/v1/entities/{eid}/interactions/brief", headers=ADMIN)).json()["writing"]
    s = get_settings()
    s.service_api_keys = {"svc-pulse-key-briefs": "svc_pulse", "svc-vox-key-briefs": "svc_vox"}
    try:
        pulse, vox = {"X-API-Key": "svc-pulse-key-briefs"}, {"X-API-Key": "svc-vox-key-briefs"}
        owed = await client.get("/v1/interactions/briefs/owed", headers=pulse, params={"limit": 10})
        assert owed.status_code == 200, owed.text
        mine = [i for i in owed.json()["items"] if i["entity_id"] == eid]
        assert len(mine) == 1 and mine[0]["entries"][0]["summary"] == "IndusInd sent the revised sanction"
        r = await client.post("/v1/interactions/briefs/written", headers=pulse, json={
            "entity_id": eid, "fingerprint": mine[0]["fingerprint"], "covers": 1, "brief": BRIEF,
            "engine": "sarvam:sarvam-105b-conversations"})
        assert r.status_code == 200, r.text
        assert (await client.get(f"/v1/entities/{eid}/interactions/brief", headers=pulse)).status_code == 403
        assert (await client.get(f"/v1/entities/{eid}/interactions", headers=pulse)).status_code == 403
        assert (await client.get("/v1/interactions/briefs/owed", headers=vox)).status_code == 403
    finally:
        s.service_api_keys = {}
    assert (await client.get(f"/v1/entities/{eid}/interactions/brief", headers=ADMIN)).json()["covers"] == 1
