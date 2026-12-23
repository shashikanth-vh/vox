"""A draft that cannot finish: stopped at once, nothing filed, nothing paid for twice. And
what makes a finished one cheaper without giving the writers less: shared openings first,
the first such call alone, and a part's repairs in one call. Every firm is made up."""

from __future__ import annotations

import asyncio
import os
import re
import time

import pytest
from test_cam_glm_docrag import _fake_http
from test_cam_harness import _docs as _v2_docs
from test_cam_harness import _HarnessFake
from test_cam_staged import LENDING, MASTER, _call, _docs, _Engine, _Fake, _job_app, _poll

from app import cam as cam_mod
from app import cam_run
from app.cam_pipeline import (
    DigestCache,
    draft_staged,
    failure_text,
    match_subs,
    parse_master_prompt,
)
from app.cam_run import OutOfCredit, RunStopped, RunStore, refusal
from app.cam_telemetry import cached_of, metered, record_llm_call

NO_CREDIT = "The drafting engine refused (HTTP 402): No credits available."


def _draft(fake, **kw):  # noqa: ANN001, ANN003, ANN202
    kw.setdefault("docs", _docs())
    return draft_staged(generate=fake, system="S", prompt=parse_master_prompt(MASTER),
                        analyst_notes="", cache=DigestCache(), model_id="m",
                        progress=lambda *a: None, **kw)


# ----------------------------------------------------------------- out of credit
def test_a_refusal_for_want_of_credit_is_told_from_one_a_retry_may_pass():
    assert isinstance(refusal(402, "No credits available."), OutOfCredit)
    assert isinstance(refusal(400, "Your credit balance is too low to access the API"),
                      OutOfCredit)
    assert isinstance(refusal(429, "insufficient_quota"), OutOfCredit)
    busy = refusal(429, "Rate limit reached: quota exceeded for this minute")
    assert not isinstance(busy, OutOfCredit) and "HTTP 429" in str(busy)
    assert str(refusal(402, "No credits available.")) == NO_CREDIT


async def test_the_engine_raises_it():
    eng = cam_mod.OpenAICompatEngine("glm5.3", "https://s/v1", "k")
    with pytest.raises(OutOfCredit, match="HTTP 402"):
        await eng.generate(_fake_http(status=402, ctype="application/json",
                                      body=b'{"error":{"message":"No credits available."}}'),
                           "s", [{"role": "user", "content": "x"}])


class _RunsDry(_Fake):
    """Answers until ``after`` sections are written, then has no credit for anything."""

    def __init__(self, after: int) -> None:
        super().__init__()
        self.after, self.dry, self.asked_when_dry, self.answered = after, False, 0, []

    async def __call__(self, system: str, turns):  # noqa: ANN001
        user = turns[0]["content"]
        if self.dry:
            self.asked_when_dry += 1
            raise OutOfCredit(NO_CREDIT)
        if "Write ONLY this part" in user:
            if self.after <= 0:
                self.dry = True
                raise OutOfCredit(NO_CREDIT)
            self.after -= 1
        out = await super().__call__(system, turns)
        self.answered.append(user)
        return out


async def test_a_run_out_of_credit_stops_at_once_and_writes_nothing_over_it():
    fake = _RunsDry(after=1)
    with pytest.raises(RunStopped) as stop:
        await _draft(fake, concurrency=1)
    # Not one more request after the refusal: before, every later part was asked for,
    # refused, and written into the memo as "could not be drafted".
    assert fake.asked_when_dry == 0
    said = failure_text(stop.value, "Writing sections")
    assert "HTTP 402" in said and "filed nothing" in said and "unchanged" in said
    assert "Writing sections" in said and "internal error" not in said


async def test_the_next_run_takes_what_the_stopped_one_paid_for():
    store = RunStore()
    first = _RunsDry(after=2)
    with pytest.raises(RunStopped) as stop:
        await _draft(first, concurrency=1, resume=store.open("report-1"))
    assert "kept for 3 days" in stop.value.said() and "not paid for again" in stop.value.said()
    paid = set(first.answered)
    assert any("Produce the FACT SHEET" in u for u in paid)

    second = _Fake()
    res = await _draft(second, resume=store.open("report-1"))
    asked = {u for _s, u in second.calls}
    assert not asked & paid and res.resumed == len(paid)         # nothing asked twice
    assert sum("Write ONLY this part" in u for u in asked) == 3  # only what was missing
    assert "could not be drafted" not in res.draft_md
    assert f"{len(paid)} steps of this draft were written in a run that stopped" \
        in res.workpaper_md
    # Another report's run takes nothing from this one.
    other = _Fake()
    assert (await _draft(other, resume=store.open("report-2"))).resumed == 0


def test_only_an_earlier_run_is_taken_from_and_a_finished_run_leaves_nothing(tmp_path):
    store = RunStore(str(tmp_path))
    run = store.open("r")
    key = run.key("m", "", "section", "", "SYS", "the question")
    run.keep(key, "answer")
    # The same question twice in ONE run is asked twice (a review that could not be read).
    assert run.take(key) is None
    # A new service start still has it (it is on the volume), once.
    later = RunStore(str(tmp_path)).open("r")
    assert later.take(key) == "answer" and later.take(key) is None and later.reused == 1
    assert RunStore(str(tmp_path)).open("someone else's").take(key) is None
    later.finish()
    assert RunStore(str(tmp_path)).open("r").take(key) is None
    assert not any(p.is_file() for p in tmp_path.rglob("*.txt"))


def test_a_run_nobody_came_back_to_is_not_kept(tmp_path):
    store = RunStore(str(tmp_path), days=3)
    run = store.open("r")
    key = run.key("q")
    run.keep(key, "the borrower's figures")
    old = time.time() - 4 * 86_400
    for f in tmp_path.rglob("*.txt"):
        os.utime(f, (old, old))
    fresh = RunStore(str(tmp_path), days=3)
    assert fresh.open("r").take(key) is None
    assert not list(tmp_path.rglob("*.txt"))                    # swept, not only passed over


# ------------------------------------------------------------------ the job
class _DryEngine(_Engine):
    def __init__(self, after: int | None) -> None:
        super().__init__()
        if after is not None:
            self.fake = _RunsDry(after)


async def _generate(app) -> dict:  # noqa: ANN001
    start = await _call(app, "POST", f"/v1/cam/{LENDING}/draft", json={
        "prompt_doc_id": "master", "source_doc_ids": ["fin-1", "fin-2"]})
    assert start.status_code == 202, start.text
    return {**await _poll(app, start.json()["job_id"]), "report_id": start.json()["report_id"]}


async def test_a_stopped_job_fails_keeps_the_memo_on_file_and_resumes(monkeypatch):
    engine = _DryEngine(None)
    app, stub = _job_app(monkeypatch, engine)
    done = await _generate(app)
    assert done["status"] == "done" and not done.get("resumed")
    on_file = stub.reports[done["report_id"]]["draft_md"]
    assert on_file == done["draft_md"]

    engine.fake = _RunsDry(after=1)
    stopped = await _generate(app)
    assert stopped["status"] == "failed" and "draft_md" not in stopped
    assert "No credits available" in stopped["error"] and "filed nothing" in stopped["error"]
    assert "kept for 3 days" in stopped["error"]
    assert stub.reports[done["report_id"]]["draft_md"] == on_file    # not written over

    paid = set(engine.fake.answered)
    engine.fake = _Fake()
    again = await _generate(app)
    assert again["status"] == "done" and again["resumed"] >= 2
    assert not {u for _s, u in engine.fake.calls} & (paid - {"Reply: ready"})
    assert "could not be drafted" not in again["draft_md"]
    # Filed, so nothing is left to take: the run after that writes afresh.
    engine.fake = _Fake()
    assert not (await _generate(app)).get("resumed")


async def test_an_account_with_no_credit_is_said_before_anything_is_read(monkeypatch):
    engine = _DryEngine(None)
    engine.fake = _RunsDry(after=0)
    engine.fake.dry = True
    app, stub = _job_app(monkeypatch, engine)
    job = await _generate(app)
    assert job["status"] == "failed" and "No credits available" in job["error"]
    assert engine.fake.asked_when_dry == 1                       # the one word, nothing more
    assert not stub.reports[job["report_id"]].get("draft_md")


# ------------------------------------------------------- shared openings, first
async def test_what_every_call_shares_opens_the_prompt():
    fake = _HarnessFake()
    await _draft(fake, docs=_v2_docs(), harness="v2")
    plans = [u for u in fake.calls if "PLAN (do not write)" in u]
    subs = [u for u in fake.calls if "Write ONLY the sub-section" in u]
    whole = [u for u in fake.calls if re.search(r"Write ONLY this part of the CAM: ANNEXURE", u)]
    finals = [u for u in fake.calls if "THE CAM BODY AS WRITTEN" in u]
    assert plans and subs and whole and finals
    for u in (*plans, *subs, *whole):
        # The locked dataset stood after the fact sheets in a plan and in a whole part, so
        # two calls shared no more than the manifest.
        assert u.startswith("DOCUMENT MANIFEST")
        if "===== FACT SHEET:" in u:
            assert u.index("QUALITY BAR") < u.index("===== FACT SHEET:")
    plans = [u for u in plans if "===== FACT SHEET:" in u]         # the body's plans
    assert plans and any("===== FACT SHEET:" in u for u in whole)
    for u in finals:
        assert u.index("QUALITY BAR") < u.index("THE CAM BODY AS WRITTEN")
    # A plan, a sub-section of another part, an annexure and a final part all open alike.
    shared = os.path.commonprefix([plans[0], next(u for u in subs if "FINANCIAL" in u),
                                   whole[0], finals[0]])
    assert "LOCKED FINANCIAL DATASET" in shared and "TABLES PRISM RENDERS" in shared
    assert len(shared) > 0.4 * len(plans[0])


async def test_the_first_of_calls_that_open_alike_goes_alone(monkeypatch):
    # Past the manifest, into what follows it: the writers' opening, not the dataset's.
    monkeypatch.setattr(cam_run, "LEAD_CHARS", 260)
    log: list[tuple[str, str]] = []

    class _Slow(_Fake):
        async def __call__(self, system: str, turns):  # noqa: ANN001
            user = turns[0]["content"]
            if "Write ONLY this part of the CAM: SECTION" in user and "CAM BODY" not in user:
                name = re.search(r"this part of the CAM: (SECTION \d)", user).group(1)
                log.append(("start", name))
                await asyncio.sleep(0.02)
                log.append(("end", name))
            return await super().__call__(system, turns)

    await _draft(_Slow(), concurrency=8)
    # Two body sections, started together before: neither found the other's opening held.
    assert [k for k, _n in log] == ["start", "end", "start", "end"]
    assert cam_run.lead("S", "x" * 259) == "" and cam_run.lead("S", "x" * 260)


# ------------------------------------------------------ a part's repairs, together
class _Together(_HarnessFake):
    """Rewrites every sub-section it is sent in one answer; ``drop`` leaves one out once."""

    def __init__(self, drop: str = "", reword: bool = False) -> None:
        super().__init__()
        self.drop, self.reword = drop, reword

    async def __call__(self, system: str, turns, **kw):  # noqa: ANN001, ANN003
        user = turns[0]["content"]
        if "were reviewed and are given below" not in user:
            return await super().__call__(system, turns, **kw)
        self.calls.append(user)
        heads = re.findall(r"===== SUB-SECTION: (.+?) =====", user)
        if self.drop in heads and len(heads) > 1:
            heads.remove(self.drop)
        return "\n\n".join(
            f"### {h + ' (revised)' if self.reword else h}\n\nCoverage is comfortable under "
            "the revenue stress test." for h in heads)


async def _critic(system, turns, **_kw):  # noqa: ANN001, ANN003, ANN202
    return ('{"issues": [{"subsection": "Revenue and margins", "problem": "states the '
            'trend without its exposure", "fix": "lead with the business"}]}')


async def test_a_part_s_sub_sections_are_repaired_in_one_call():
    fake = _Together()
    res = await _draft(fake, docs=_v2_docs(), harness="v2", critic=_critic,
                       repair_together=True)
    one, each = ([u for u in fake.calls if "were reviewed and are given below" in u],
                 [u for u in fake.calls if "Your sub-section below was reviewed" in u])
    plans = [u for u in fake.calls if "PLAN (do not write)" in u]
    assert len(one) == len(plans) and not each          # one a part; it was one a sub-section
    for u in one:
        # Both sub-sections, each with its own points and its text as it stands.
        assert "===== SUB-SECTION: Revenue and margins =====" in u and "lead with the" in u
        assert "===== SUB-SECTION: Leverage =====" in u and "internal code or tool talk" in u
        assert "Under the A3.6 stress, leverage holds." in u
        assert u.startswith("DOCUMENT MANIFEST") and "THE PART'S RULES" in u
    fin = res.draft_md.split("## SECTION 3: FINANCIAL ANALYSIS")[1].split("\n## ")[0]
    assert "A3.6" not in fin and fin.count("revenue stress test") == 2
    assert "{{table:" not in res.draft_md               # the table the rewrite left out is kept


async def test_one_that_did_not_come_back_is_asked_for_again_and_off_by_default():
    fake = _Together(drop="Leverage")
    res = await _draft(fake, docs=_v2_docs(), harness="v2", critic=_critic,
                       repair_together=True)
    asks = [u for u in fake.calls if "were reviewed and are given below" in u]
    second = [u for u in asks if "===== SUB-SECTION: Revenue and margins" not in u]
    assert second and all("===== SUB-SECTION: Leverage =====" in u for u in second)
    assert "A3.6" not in res.draft_md
    plain = _HarnessFake()
    await _draft(plain, docs=_v2_docs(), harness="v2", critic=_critic)
    assert not any("were reviewed and are given below" in u for u in plain.calls)
    assert any("Your sub-section below was reviewed" in u for u in plain.calls)


def test_an_answer_s_sub_sections_are_placed_by_their_headings():
    two = "### Leverage\n\nB.\n\n#### a note\n\n### Revenue and margins\n\nA."
    got = match_subs(two, ["Revenue and margins", "Leverage"])
    assert got[0].startswith("### Revenue and margins") and got[1].endswith("#### a note")
    # Reworded headings: by order when every one came back, left out when one did not.
    assert match_subs("### Revenues\n\nA.\n\n### Debt\n\nB.", ["Revenue and margins", "Leverage"]) \
        == {0: "### Revenues\n\nA.", 1: "### Debt\n\nB."}
    assert match_subs("### Debt\n\nB.", ["Revenue and margins", "Leverage"]) == {}
    assert match_subs("Sorry, nothing.", ["Leverage"]) == {}


# ------------------------------------------------------------- what was reused
def test_the_input_the_provider_already_held_is_counted():
    assert cached_of({"prompt_tokens": 900, "prompt_tokens_details": {"cached_tokens": 600}}) == 600
    assert cached_of({"input_tokens": 50, "cache_read_input_tokens": 40}) == 40
    assert cached_of({"prompt_tokens": 9, "cached_tokens": "7"}) == 7
    assert cached_of({"prompt_tokens": 9, "prompt_tokens_details": None}) == 0
    with metered() as meter:
        for _ in range(2):
            record_llm_call(engine="sarvam:x", ok=True, started=0.0, usage={
                "prompt_tokens": 900, "completion_tokens": 10,
                "prompt_tokens_details": {"cached_tokens": 600}})
    llm = meter.summary()["llm"]
    assert (llm["input_tokens"], llm["cached_tokens"]) == (1800, 1200)
    assert llm["by_stage"]["request"]["cached_tokens"] == 1200


async def test_a_draft_with_a_part_not_drafted_keeps_what_it_paid_for_and_says_so(monkeypatch):
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda s: real_sleep(min(s, 0.01)))  # the 10 s retry
    engine = _DryEngine(None)
    app, stub = _job_app(monkeypatch, engine)
    assert (await _generate(app))["status"] == "done"          # a complete memo on file

    engine.fake = _Fake(fail_section="MANAGEMENT")              # 5xx twice on one part
    gapped = await _generate(app)
    assert gapped["status"] == "done"
    assert gapped["undrafted"] == ["SECTION 2: MANAGEMENT PROFILE"]
    assert "replaced the memo saved before it" in gapped["warning"]
    assert "only these parts are asked again" in gapped["warning"]
    row = next(c for c in gapped["qa"]["checks"] if c["check"] == "Every section drafted")
    assert row["status"] == "fail" and "SECTION 2: MANAGEMENT PROFILE" in row["detail"]
    assert "kept for 3 days" in row["detail"]
    paid = {u for _s, u in engine.fake.calls} - {"Reply: ready"}

    engine.fake = _Fake()
    again = await _generate(app)
    asked = {u for _s, u in engine.fake.calls}
    assert again["status"] == "done" and again["resumed"] >= 1 and not again.get("undrafted")
    assert any("Write ONLY this part of the CAM: SECTION 2" in u for u in asked)
    # Only the part that was missing (and what reads it) is asked again.
    assert all("SECTION 2" in u for u in asked & paid)
    assert "could not be drafted" not in again["draft_md"]


def test_a_sub_section_not_drafted_fails_qa_too():
    from app.cam_pipeline import machine_qa
    md = ("## SECTION 1: EXECUTIVE SUMMARY\n\nText.\n\n## SECTION 2: MANAGEMENT PROFILE\n\n"
          "### Promoters\n\n> This sub-section could not be drafted (HTTP 503). Regenerate.")
    qa = machine_qa(parse_master_prompt(MASTER), md, "")
    row = next(c for c in qa["checks"] if c["check"] == "Every section drafted")
    assert row["status"] == "fail" and "SECTION 2: MANAGEMENT PROFILE" in row["detail"]


async def test_a_run_resumed_the_next_day_takes_what_it_paid_for(monkeypatch):
    # The public record prints today's date and grows when PULSE files something; every
    # answer is kept by the whole prompt, so a next-morning resume matched nothing.
    from app import digital_presence as dp
    today = ["as of 05-Mar-2030, 3 headlines"]
    monkeypatch.setattr(dp, "context_lines", lambda _p: [f"PULSE (live news search) {today[0]}"])
    engine = _DryEngine(None)
    engine.fake = _RunsDry(after=1)
    app, _stub = _job_app(monkeypatch, engine)
    stopped = await _generate(app)
    assert stopped["status"] == "failed"
    paid = set(engine.fake.answered) - {"Reply: ready"}
    assert any("as of 05-Mar-2030" in u for u in paid)

    today[0] = "as of 06-Mar-2030, 4 headlines"
    engine.fake = _Fake()
    again = await _generate(app)
    asked = {u for _s, u in engine.fake.calls}
    assert again["status"] == "done" and again["resumed"] >= 2
    assert not asked & paid and not any("06-Mar-2030" in u for u in asked)
    # Finished, so the next run reads the record as it stands that day.
    engine.fake = _Fake()
    await _generate(app)
    assert any("06-Mar-2030" in u for _s, u in engine.fake.calls)


class _Broken:
    """An endpoint that times out, drops the line, or answers 200 with no JSON."""

    def __init__(self, how: str) -> None:
        self.how = how

    def stream(self, *_a, **_k):  # noqa: ANN002, ANN003, ANN202
        import httpx
        if self.how in ("html", "list"):
            return _fake_http(status=200, ctype="application/json",
                              body=b"<html>Bad gateway</html>" if self.how == "html" else b"[]"
                              ).stream("POST", "x")
        error = (httpx.ReadTimeout("timed out") if self.how == "timeout"
                 else httpx.ConnectError("connection refused"))

        class _Ctx:
            async def __aenter__(self):  # noqa: ANN204
                raise error

            async def __aexit__(self, *exc):  # noqa: ANN002, ANN204
                return False
        return _Ctx()


@pytest.mark.parametrize("how", ["timeout", "connect", "html", "list"])
async def test_a_network_blip_or_a_page_that_is_not_json_is_a_retryable_error(how):
    eng = cam_mod.OpenAICompatEngine("sarvam-m", "https://s/v1", "k", streaming=False)
    with pytest.raises(RuntimeError) as got:
        await eng.generate(_Broken(how), "s", [{"role": "user", "content": "x"}])
    assert not isinstance(got.value, OutOfCredit)
    assert "drafting engine" in str(got.value)


async def test_one_blip_is_retried_not_the_end_of_the_job(monkeypatch):
    import httpx
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda s: real_sleep(min(s, 0.01)))
    eng = cam_mod.OpenAICompatEngine("sarvam-m", "https://s/v1", "k", streaming=False)
    fake, blips = _Fake(), {"preflight": 1, "section": 1}

    async def request(_http, messages, _extra=None):  # noqa: ANN001, ANN202
        user = messages[-1]["content"]
        for what, mark in (("preflight", "Reply: ready"), ("section", "Write ONLY this part")):
            if mark in user and blips[what]:
                blips[what] -= 1
                raise httpx.ReadTimeout("timed out")
        return await fake(messages[0]["content"], [{"role": "user", "content": user}]), "stop", None
    monkeypatch.setattr(eng, "_request", request)
    app, _stub = _job_app(monkeypatch, eng)
    job = await _generate(app)
    assert job["status"] == "done", job.get("error")
    assert "could not be drafted" not in job["draft_md"] and blips == {"preflight": 0, "section": 0}
