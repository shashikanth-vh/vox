"""Studio → CAM: one zip of a borrower's papers in, a CAM by the credit team's rules out.

What must hold: zips inside the dropped zip are opened several levels down (still within
the archive's budget), and the Register's readers keep their one level; every file is
listed as read or not read with the reason, a duplicate is read once; the CAM is written by
the pipeline's own staged drafter with the master prompt, from the pack's documents, told
there is no deal record; only a sectioned prompt is taken; the draft stays with the Admin
who made it; and it renders as Word.
"""

from __future__ import annotations

import asyncio
import base64
import io
import zipfile

from test_cam_staged import MASTER, _Engine
from test_studio import _app, _call, _Sarvam

from app.archive import unpack_zip


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def _folder() -> bytes:
    """A borrower's folder as it arrives: zips inside zips, three levels down."""
    deepest = _zip({"GST/April.txt": b"GSTR-3B April: outward supplies Rs 41.2 lakh."})
    banks = _zip({"Kotak/Statement.txt": b"Kotak statement: credits Rs 98.0 lakh.",
                  "GST.zip": deepest})
    return _zip({"Audited FS FY25.txt": b"[page 1]\nRevenue 120.0 Rs lakh, PAT 9.1.",
                 "Banks.zip": banks,
                 "copy of FS.txt": b"[page 1]\nRevenue 120.0 Rs lakh, PAT 9.1.",
                 "photo.bin": b"\x00\x01\x02 not a document"})


def test_zips_inside_zips_open_to_the_depth_asked_and_no_further():
    files, skips = unpack_zip(_folder(), "File.zip", max_depth=5)
    names = {f.name for f in files}
    assert "Banks.zip / GST.zip / GST/April.txt" in names
    assert "Banks.zip / Kotak/Statement.txt" in names
    # The Register's readers keep one level: the third is named, not opened.
    files1, skips1 = unpack_zip(_folder(), "File.zip")
    assert not any("April" in f.name for f in files1)
    assert any("GST.zip" in s["file"] and "zip inside a zip" in s["reason"] for s in skips1)
    # Past the depth asked, the reason says how deep it went.
    _f, skips2 = unpack_zip(_folder(), "File.zip", max_depth=1)
    assert skips2 and not skips


async def _pack(app, blob: bytes, name: str = "Borrower.zip") -> dict:
    r = await _call(app, "POST", "/v1/studio/cam/packs", json={
        "name": name, "data_b64": base64.b64encode(blob).decode()})
    assert r.status_code == 201, r.text
    for _ in range(200):
        body = (await _call(app, "GET", f"/v1/studio/cam/packs/{r.json()['id']}")).json()
        if body["status"] != "reading":
            return body
        await asyncio.sleep(0.01)
    raise AssertionError("pack never finished reading")


async def test_a_dropped_zip_is_read_deeply_and_every_file_is_accounted_for(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    pack = await _pack(app, _folder())
    assert pack["status"] == "ready"
    read = [d["name"] for d in pack["documents"]]
    assert "Borrower.zip / Banks.zip / GST.zip / GST/April.txt" in read
    assert "Borrower.zip / Audited FS FY25.txt" in read
    why = {s["file"]: s["reason"] for s in pack["skipped"]}
    # The copy is the same bytes: read once, and said so. The binary is named.
    assert "read once" in why["Borrower.zip / copy of FS.txt"]
    assert why["Borrower.zip / photo.bin"]
    assert "text" not in pack["documents"][0]          # the text stays on the server
    # Only the Admin who dropped it sees it.
    other = await _call(app, "GET", f"/v1/studio/cam/packs/{pack['id']}", roles="BDRM")
    assert other.status_code == 403


async def test_the_cam_is_written_by_the_staged_pipeline_with_the_master_prompt(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    engine = _Engine()
    app.state.studio_cam["engine"] = engine
    pack = await _pack(app, _folder())
    r = await _call(app, "POST", f"/v1/studio/cam/packs/{pack['id']}/draft", json={
        "prompt_text": MASTER, "instruction": "Focus on DSCR."})
    assert r.status_code == 202, r.text
    job = r.json()
    for _ in range(300):
        job = (await _call(app, "GET", f"/v1/studio/cam/jobs/{job['id']}")).json()
        if job["status"] != "running":
            break
        await asyncio.sleep(0.01)
    assert job["status"] == "done", job.get("error")
    heads = [ln for ln in job["draft_md"].splitlines() if ln.startswith("## SECTION")]
    assert heads[0] == "## SECTION 1: EXECUTIVE SUMMARY" and len(heads) == 4
    sent = "\n".join(u for _s, u in engine.fake.calls)
    # Every read document got a fact sheet; the drafter was told there is no deal record.
    assert sent.count("Produce the FACT SHEET") == len(pack["documents"]) == 3
    assert "No deal record" in sent and "Focus on DSCR." in sent
    row = app.state.studio_ledger.recent[0]
    assert row["api"] == "cam" and row["ok"] is True

    word = await _call(app, "POST", "/v1/studio/cam/docx",
                       json={"markdown": job["draft_md"], "title": "Borrower CAM"})
    assert word.status_code == 200 and word.content[:2] == b"PK"
    assert "Borrower CAM - draft.docx" in word.headers["content-disposition"]


async def test_only_a_sectioned_master_prompt_is_taken(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    app.state.studio_cam["engine"] = _Engine()
    pack = await _pack(app, _folder())
    r = await _call(app, "POST", f"/v1/studio/cam/packs/{pack['id']}/draft",
                    json={"prompt_text": "Write a CAM."})
    assert r.status_code == 422 and "SECTION 1:" in r.text
    none = await _call(app, "POST", f"/v1/studio/cam/packs/{pack['id']}/draft", json={})
    assert none.status_code == 422


async def test_an_unreadable_upload_and_a_missing_pack_are_named(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    pack = await _pack(app, b"\x00\x01 junk", name="junk.bin")
    assert pack["status"] == "failed" and pack["skipped"][0]["file"] == "junk.bin"
    gone = await _call(app, "GET", "/v1/studio/cam/packs/nope")
    assert gone.status_code == 404 and "drop the files again" in gone.text
    empty = await _call(app, "POST", "/v1/studio/cam/packs", json={"name": "x.zip"})
    assert empty.status_code == 422 and "empty" in empty.text


async def _run(app, pack_id: str) -> dict:
    r = await _call(app, "POST", f"/v1/studio/cam/packs/{pack_id}/draft",
                    json={"prompt_text": MASTER})
    assert r.status_code == 202, r.text
    job = r.json()
    for _ in range(300):
        job = (await _call(app, "GET", f"/v1/studio/cam/jobs/{job['id']}")).json()
        if job["status"] != "running":
            return job
        await asyncio.sleep(0.01)
    raise AssertionError("draft never finished")


async def test_the_cam_reads_exactly_what_the_admin_reviewed(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    engine = _Engine()
    app.state.studio_cam["engine"] = engine
    pack = await _pack(app, _folder())
    docs = {d["name"].split(" / ")[-1]: d["key"] for d in pack["documents"]}
    base = f"/v1/studio/cam/packs/{pack['id']}/documents"
    fs = (await _call(app, "GET", f"{base}/{docs['Audited FS FY25.txt']}")).json()
    assert "Revenue 120.0" in fs["text"] and fs["edited"] is False
    # The Admin corrects one figure and leaves the GST return out.
    edited = await _call(app, "PUT", f"{base}/{docs['Audited FS FY25.txt']}",
                         json={"text": fs["text"].replace("120.0", "125.5")})
    assert edited.json()["edited"] is True
    await _call(app, "PUT", f"{base}/{docs['GST/April.txt']}", json={"excluded": True})
    view = (await _call(app, "GET", f"/v1/studio/cam/packs/{pack['id']}")).json()
    assert (view["included"], view["edited"]) == (2, 1)

    job = await _run(app, pack["id"])
    assert job["status"] == "done" and (job["documents"], job["left_out"], job["edited"]) == (2, 1, 1)
    sent = "\n".join(u for _s, u in engine.fake.calls)
    assert "Revenue 125.5" in sent and "Revenue 120.0" not in sent
    assert "GSTR-3B" not in sent and sent.count("Produce the FACT SHEET") == 2

    # Reset brings back what was read; nothing can be emptied, and not everything left out.
    back = await _call(app, "PUT", f"{base}/{docs['Audited FS FY25.txt']}", json={"reset": True})
    assert "Revenue 120.0" in back.json()["text"] and back.json()["edited"] is False
    blank = await _call(app, "PUT", f"{base}/{docs['Audited FS FY25.txt']}", json={"text": "  "})
    assert blank.status_code == 422 and "leave it out" in blank.text
    for key in docs.values():
        await _call(app, "PUT", f"{base}/{key}", json={"excluded": True})
    none = await _call(app, "POST", f"/v1/studio/cam/packs/{pack['id']}/draft",
                       json={"prompt_text": MASTER})
    assert none.status_code == 422 and "left out" in none.text
    assert (await _call(app, "GET", f"{base}/nope")).status_code == 404


def test_a_cam_splits_into_parts_and_a_rewrite_keeps_its_place():
    from app.studio_cam import fit_part, join_parts, split_parts

    md = "# CAM\nTitle\n\n## SECTION 1: SUMMARY\nOld.\n\n## SECTION 2: RISKS\nR."
    parts = split_parts(md)
    assert [p["heading"] for p in parts] == ["", "SECTION 1: SUMMARY", "SECTION 2: RISKS"]
    assert join_parts(parts).strip() == md
    # A model that drops the heading, adds its own '##' or wraps in a fence still fits.
    assert fit_part("New text.", "SECTION 1: SUMMARY") == "## SECTION 1: SUMMARY\n\nNew text."
    fitted = fit_part("```markdown\n## Summary!\nA.\n## Extra\nB.\n```", "SECTION 1: SUMMARY")
    assert fitted.splitlines()[0] == "## SECTION 1: SUMMARY" and "### Extra" in fitted


async def _written(app, monkeypatch=None) -> tuple[dict, dict]:
    engine = _Engine()
    app.state.studio_cam["engine"] = engine
    pack = await _pack(app, _folder())
    return pack, await _run(app, pack["id"])


async def test_a_part_is_rewritten_by_a_studio_model_with_the_rules_and_sources(monkeypatch):
    from test_studio import _lines, _sse, _Stream

    app = _app(monkeypatch)
    sarvam = _Sarvam(_Stream(200, _sse(
        {"choices": [{"delta": {"content": "## SECTION 3: FINANCIAL ANALYSIS\nBetter."},
                      "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 900, "completion_tokens": 40, "total_tokens": 940}})))
    app.state.http = sarvam
    _pack_, job = await _written(app)
    secs = (await _call(app, "GET", f"/v1/studio/cam/jobs/{job['id']}/sections")).json()
    idx = next(s["index"] for s in secs["sections"] if s["heading"].startswith("SECTION 3"))
    r = await _call(app, "POST", f"/v1/studio/cam/jobs/{job['id']}/sections/{idx}/rewrite",
                    json={"model": "glm5.3", "suggestion": "Explain the DSCR trend."})
    assert r.status_code == 200, r.text
    events = _lines(r)
    assert "".join(e["text"] for e in events if e["type"] == "text").endswith("Better.")
    sent = sarvam.sent[-1][1]
    system, user = sent["messages"][0]["content"], sent["messages"][1]["content"]
    assert "Locked formulas" in system                       # the credit team's Block A
    assert "Explain the DSCR trend." in user and "Write ONLY this part of the CAM" in user
    assert "LOCKED FINANCIAL DATASET" in user and "Revenue 120.0" in user   # the documents
    assert "THE REST OF THE CAM" in user and "SECTION 1: EXECUTIVE SUMMARY" in user
    assert app.state.studio_ledger.recent[0]["api"] == "cam-section"


async def test_a_small_model_is_told_what_was_cut_to_fit(monkeypatch):
    from test_studio import _lines, _sse, _Stream

    app = _app(monkeypatch)
    app.state.http = _Sarvam(_Stream(200, _sse(
        {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})))
    engine = _Engine()
    app.state.studio_cam["engine"] = engine
    big = _zip({"Ledger.txt": ("[page 1]\nRevenue 120.0 Rs lakh. " * 12_000).encode()})
    pack = await _pack(app, big)
    job = await _run(app, pack["id"])
    r = await _call(app, "POST", f"/v1/studio/cam/jobs/{job['id']}/sections/1/rewrite",
                    json={"model": "sarvam-105b-conversations"})
    notice = next(e for e in _lines(r) if e["type"] == "notice")
    assert "the documents" in notice["message"] and "%" in notice["message"]


async def test_a_kept_rewrite_is_a_version_and_survives_a_restart(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOWS_STUDIO_DATA_DIR", str(tmp_path))
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    _p, job = await _written(app)
    assert job["version"] == 1
    secs = (await _call(app, "GET", f"/v1/studio/cam/jobs/{job['id']}/sections")).json()["sections"]
    idx = next(s["index"] for s in secs if s["heading"].startswith("SECTION 2"))
    kept = await _call(app, "PUT", f"/v1/studio/cam/jobs/{job['id']}/sections/{idx}", json={
        "text": "Promoters bring 12 years.\n## Stray heading\nMore.", "model": "glm5.3-flash",
        "suggestion": "Add the promoters' experience."})
    body = kept.json()
    assert body["version"] == 2 and body["changes"][0]["by"] == "GLM 5.3 Flash"
    assert "## SECTION 2: MANAGEMENT PROFILE\n\nPromoters bring 12 years." in body["draft_md"]
    assert "### Stray heading" in body["draft_md"]
    count = len([p for p in body["draft_md"].split("\n## ")])

    # A restart: the same folder, a new process — the CAM reopens, and can be reworked.
    again = _app(monkeypatch)
    again.state.http = _Sarvam()
    listed = (await _call(again, "GET", "/v1/studio/cam/saved")).json()["cams"]
    assert [c["id"] for c in listed] == [job["id"]]
    back = (await _call(again, "GET", f"/v1/studio/cam/jobs/{job['id']}")).json()
    assert back["status"] == "done" and "Promoters bring 12 years." in back["draft_md"]
    assert len(back["draft_md"].split("\n## ")) == count
    secs2 = (await _call(again, "GET", f"/v1/studio/cam/jobs/{job['id']}/sections")).json()
    assert secs2["rewritable"] is True
    vs = (await _call(again, "GET", f"/v1/studio/cam/jobs/{job['id']}/versions")).json()
    assert [v["version"] for v in vs["versions"]] == [2, 1]
    old = await _call(again, "POST", f"/v1/studio/cam/jobs/{job['id']}/restore",
                      json={"version": 1})
    assert old.json()["version"] == 3 and "Promoters bring" not in old.json()["draft_md"]


async def test_a_cam_being_written_can_be_stopped(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()

    class _Slow(_Engine):
        async def generate(self, http, system, turns):  # noqa: ANN001
            await asyncio.sleep(5)          # far longer than the test waits
            return await super().generate(http, system, turns)

    app.state.studio_cam["engine"] = _Slow()
    pack = await _pack(app, _folder())
    r = await _call(app, "POST", f"/v1/studio/cam/packs/{pack['id']}/draft",
                    json={"prompt_text": MASTER})
    jid = r.json()["id"]
    await asyncio.sleep(0.05)
    stopped = await _call(app, "POST", f"/v1/studio/cam/jobs/{jid}/stop")
    assert stopped.status_code == 200, stopped.text
    body = stopped.json()
    assert body["status"] == "stopped" and "nothing was kept" in body["error"]
    assert not body.get("draft_md")
    row = app.state.studio_ledger.recent[0]
    assert row["api"] == "cam" and row["ok"] is False      # still counted
    again = await _call(app, "POST", f"/v1/studio/cam/jobs/{jid}/stop")
    assert again.status_code == 409


async def test_several_models_each_write_a_full_cam_side_by_side(monkeypatch):
    from app.studio_cam import cam_budgets
    from app.config import get_settings

    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    made: dict[str, _Engine] = {}

    def engine_for(model: str, effort: str) -> _Engine:
        e = _Engine()
        e.name = f"fake:{model}:{effort or '-'}"
        made[model] = e
        return e

    app.state.studio_cam["engine_for"] = engine_for
    pack = await _pack(app, _folder())
    r = await _call(app, "POST", f"/v1/studio/cam/packs/{pack['id']}/draft", json={
        "prompt_text": MASTER, "title": "Sunrise", "reasoning_effort": "high",
        "models": ["glm5.3", "deepseekv4.1-flash-1017"], "shared_groundwork": False})
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["group"] and len(body["jobs"]) == 2
    for j in body["jobs"]:
        for _ in range(300):
            j = (await _call(app, "GET", f"/v1/studio/cam/jobs/{j['id']}")).json()
            if j["status"] != "running":
                break
            await asyncio.sleep(0.01)
        assert j["status"] == "done" and "## SECTION 1" in j["draft_md"]
    titles = sorted(j["title"] for j in body["jobs"])
    assert titles == ["Sunrise — DeepSeek V4.1 Flash", "Sunrise — GLM 5.3"]
    # Each model wrote its own CAM, at the effort it offers ("high" for both here).
    assert made["glm5.3"].name.endswith(":high") and made["glm5.3"].fake.calls
    assert made["deepseekv4.1-flash-1017"].fake.calls

    small = await _call(app, "POST", f"/v1/studio/cam/packs/{pack['id']}/draft", json={
        "prompt_text": MASTER, "models": ["sarvam-105b-conversations"],
        "shared_groundwork": False})
    assert small.status_code == 422 and "rewrite a part" in small.text
    beta = await _call(app, "POST", f"/v1/studio/cam/packs/{pack['id']}/draft", json={
        "prompt_text": MASTER, "models": ["kimi-k3"], "shared_groundwork": False})
    assert beta.status_code == 409
    # A 128k model gets per-call budgets that fit it; a 1M one keeps the deployment's.
    s = get_settings()
    assert cam_budgets(s, 128_000, 16_000)["call_budget"] < 360_000
    assert cam_budgets(s, 1_048_576, 32_000)["call_budget"] == 360_000


async def test_a_long_step_shows_its_calls_while_it_runs(monkeypatch):
    # 23 Nov: a dataset continued past the output cap took 15 minutes of calls while the
    # screen said "0 of 1" with frozen counts. The view now carries them live.
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    gate = asyncio.Event()

    class _Held(_Engine):
        async def generate(self, http, system, turns):  # noqa: ANN001
            from app.cam_telemetry import record_llm_call

            user = turns[0]["content"]
            if "FACT SHEET" not in str(user):
                await gate.wait()            # hold the dataset step open
            record_llm_call(engine=self.name, ok=True, started=0.0,
                            usage={"prompt_tokens": 100, "completion_tokens": 10},
                            finish="length")
            return await super().generate(http, system, turns)

    app.state.studio_cam["engine"] = _Held()
    pack = await _pack(app, _folder())
    r = await _call(app, "POST", f"/v1/studio/cam/packs/{pack['id']}/draft",
                    json={"prompt_text": MASTER})
    jid = r.json()["id"]
    for _ in range(200):
        view = (await _call(app, "GET", f"/v1/studio/cam/jobs/{jid}")).json()
        if (view.get("usage") or {}).get("llm", {}).get("calls", 0) >= 3:
            break
        await asyncio.sleep(0.01)
    llm = view["usage"]["llm"]
    assert view["status"] == "running" and llm["calls"] >= 3
    assert llm["last_stage"] in ("digest", "dataset", "public_checks") and llm["last_finish"] == "length"
    assert view["now"] >= llm["last_at"] > 0
    gate.set()
    await _call(app, "POST", f"/v1/studio/cam/jobs/{jid}/stop")


def test_a_studio_picked_model_that_takes_low_gets_the_low_fallback(monkeypatch):
    app = _app(monkeypatch)
    make = app.state.studio_cam["engine_for"]
    assert make("deepseekv4.1-flash-1017", "").fallback_effort == "low"
    assert make("glm5.3", "high").fallback_effort == "low"
    assert make("sarvam-105b", "").fallback_effort == ""      # takes no "low"



async def test_compared_models_share_one_groundwork_and_each_writes_from_it(monkeypatch):
    # 23 Nov: two models each read 64 documents into fact sheets — twice the tokens, and
    # two different sets of "facts". Now the CAM engine does the groundwork once.
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    ground = _Engine()
    ground.name = "fake:cam-engine"
    app.state.studio_cam["engine"] = ground
    writers: dict[str, _Engine] = {}

    def engine_for(model: str, effort: str) -> _Engine:
        writers[model] = e = _Engine()
        e.name = f"fake:{model}"
        return e

    app.state.studio_cam["engine_for"] = engine_for
    pack = await _pack(app, _folder())
    body = (await _call(app, "POST", f"/v1/studio/cam/packs/{pack['id']}/draft", json={
        "prompt_text": MASTER, "models": ["glm5.3-flash", "deepseekv4.1-flash-1017"]})).json()
    done = []
    for j in body["jobs"]:
        for _ in range(300):
            j = (await _call(app, "GET", f"/v1/studio/cam/jobs/{j['id']}")).json()
            if j["status"] != "running":
                break
            await asyncio.sleep(0.01)
        done.append(j)
    assert all(j["status"] == "done" for j in done), [j.get("error") for j in done]
    sheets = [u for _s, u in ground.fake.calls if "Produce the FACT SHEET" in u]
    assert len(sheets) == len(pack["documents"]) == 3        # once, for both models
    for w in writers.values():
        sent = "\n".join(u for _s, u in w.fake.calls)
        assert "Produce the FACT SHEET" not in sent           # no reading of their own
        assert "Write ONLY this part of the CAM" in sent      # each writes the sections
    assert done[0]["groundwork"]["engine"] == "fake:cam-engine"
    assert done[0]["groundwork_by"] == "fake:cam-engine"
    rows = [r for r in app.state.studio_ledger.recent if r["api"] == "cam groundwork"]
    assert len(rows) == 1

    # Written again with another model: the groundwork is already cached, nothing re-read.
    before = len(ground.fake.calls)
    again = (await _call(app, "POST", f"/v1/studio/cam/packs/{pack['id']}/draft", json={
        "prompt_text": MASTER, "models": ["glm5.3"]})).json()
    for _ in range(300):
        again = (await _call(app, "GET", f"/v1/studio/cam/jobs/{again['id']}")).json()
        if again["status"] != "running":
            break
        await asyncio.sleep(0.01)
    assert again["status"] == "done"
    assert not [u for _s, u in ground.fake.calls[before:] if "Produce the FACT SHEET" in u]
