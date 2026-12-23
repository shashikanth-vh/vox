"""A copy of another PRISM's radar runs nothing itself.

The test box receives production's Register and news memory; with PULSE_MIRROR_OF set
it starts none of its loops, its agents' door and every route that would search, file,
mail or spend answer 409 with the reason, and the screen's status says whose copy it is
and how old. Nothing reaches the internet. Run with PULSE_TESTS_NO_REGISTER=1."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.news import agentrun

KEY = "k" * 40
ADMIN = {"X-Tenant-Id": "EVAM", "X-User-Email": "desk@example.com", "X-User-Roles": "Admin"}
SOURCE = "prism.example.com"


def _app(monkeypatch, tmp_path, *, mirror: str, note: dict | None = None):
    for name, value in {
        "PULSE_MONITOR_FILE": tmp_path / "monitor.json",
        "PULSE_SCHEDULE_FILE": tmp_path / "schedules.json",
        "PULSE_PRESENCE_FILE": tmp_path / "presence.json",
        "PULSE_MAIL_FILE": tmp_path / "mail.json",
        "PULSE_MIRROR_FILE": tmp_path / "mirror.json",
        "PULSE_MIRROR_OF": mirror,
        "PULSE_BOT_KEY": KEY,
        "PULSE_CLAUDE_FIRE_URL": "https://api.anthropic.com/v1/claude_code/routines/trig_0T/fire",
        "PULSE_CLAUDE_FIRE_TOKEN": "t" * 30,
        "PULSE_CLAUDE_RESEARCH_FIRE_URL":
            "https://api.anthropic.com/v1/claude_code/routines/trig_0R/fire",
        "PULSE_CLAUDE_RESEARCH_FIRE_TOKEN": "t" * 30,
        # Every loop ON, as Compose defaults them: the copy must hold them back itself.
        "PULSE_MONITOR_ENABLED": "true", "PULSE_LIVE_ENABLED": "true",
        "PULSE_SCHEDULER_ENABLED": "true", "PULSE_MAIL_ENABLED": "true",
        "PULSE_DRIVE_ENABLED": "true",
    }.items():
        monkeypatch.setenv(name, str(value))
    if note is not None:
        (tmp_path / "mirror.json").write_text(json.dumps(note), encoding="utf-8")
    get_settings.cache_clear()
    return create_app()


def test_a_copy_starts_none_of_its_loops_and_refuses_work_with_the_reason(
        monkeypatch, tmp_path):
    fired: list[str] = []

    async def no_fire(*args, **kwargs):          # any trigger call is a failure here
        fired.append("fired")
        raise AssertionError("a copy must not start an agent")

    monkeypatch.setattr(agentrun, "fire", no_fire)
    monkeypatch.setattr(agentrun, "start", no_fire)
    note = {"source": SOURCE, "taken_at": "2026-12-22T00:40:00Z",
            "applied_at": "2026-12-22T00:52:00Z", "revision": "0032"}
    try:
        with TestClient(_app(monkeypatch, tmp_path, mirror=SOURCE, note=note)) as client:
            st = client.app.state
            for task in ("monitor_task", "live_task", "scheduler_task", "mail_task",
                         "drive_task"):
                assert getattr(st, task) is None, f"{task} started on a copy"

            mon = client.get("/v1/news/monitor", headers=ADMIN).json()
            assert mon["mirror"] == {"of": SOURCE, "taken_at": "2026-12-22T00:40:00Z",
                                     "applied_at": "2026-12-22T00:52:00Z",
                                     "revision": "0032"}
            assert client.get("/v1/news/live", headers=ADMIN).json()["mirror"]["of"] == SOURCE
            agents = client.get("/v1/news/agents", headers=ADMIN).json()
            assert agents["mirror"]["of"] == SOURCE
            assert not agents["claude"]["can_start"] and SOURCE in agents["claude"]["why"]

            refused = [
                ("/v1/news/monitor/scan", {}), ("/v1/news/monitor/recheck", None),
                ("/v1/news/sweep", {"terms": ["Acme Solar"]}),
                ("/v1/news/agents/claude/run", {}),
                ("/v1/news/agents/claude/sweep", {"days": 30}),
                ("/v1/news/schedules", {"name": "daily", "to": ["desk@example.com"]}),
                ("/v1/news/schedules/run", {"id": "x"}),
                ("/v1/scan", {"entity_ids": []}),
            ]
            for path, body in refused:
                r = client.post(path, json=body, headers=ADMIN)
                assert r.status_code == 409, (path, r.status_code, r.text)
                assert SOURCE in r.json()["message"], path

            # The agents' door: a stranger still learns nothing (401); the right key is
            # told this box is a copy, and nothing is filed.
            assert client.get("/v1/news/bot/worklist").status_code == 401
            r = client.get("/v1/news/bot/worklist", headers={"X-Bot-Key": KEY})
            assert r.status_code == 409 and SOURCE in r.json()["message"]
            r = client.post("/v1/news/bot/findings", headers={"X-Bot-Key": KEY},
                            json={"firm": "f1", "items": [], "searched": []})
            assert r.status_code == 409

            # A report on this box asking for research gets the reason at once, not a run.
            r = client.post("/v1/research/requests", headers={"X-Tenant-Id": "EVAM"},
                            json={"entity_id": "e1", "name": "Acme Solar Private Limited"})
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["started"] is False and SOURCE in out["why"]
        assert fired == []
    finally:
        get_settings.cache_clear()


def test_a_copy_never_received_says_so_and_does_not_invent_a_time(monkeypatch, tmp_path):
    try:
        with TestClient(_app(monkeypatch, tmp_path, mirror=SOURCE)) as client:
            mirror = client.get("/v1/news/monitor", headers=ADMIN).json()["mirror"]
            assert mirror == {"of": SOURCE, "taken_at": None, "applied_at": None,
                              "revision": None}
        (tmp_path / "mirror.json").write_text("{not json", encoding="utf-8")
        with TestClient(_app(monkeypatch, tmp_path, mirror=SOURCE)) as client:
            assert client.get("/v1/news/monitor",
                              headers=ADMIN).json()["mirror"]["taken_at"] is None
    finally:
        get_settings.cache_clear()


def test_the_box_that_runs_the_radar_is_unchanged(monkeypatch, tmp_path):
    """Without PULSE_MIRROR_OF nothing above applies: the status says mirror null and
    the door and the buttons behave as before."""
    try:
        app = _app(monkeypatch, tmp_path, mirror="")
        for name in ("MONITOR", "LIVE", "MAIL", "DRIVE"):     # no Register in this test
            monkeypatch.setenv(f"PULSE_{name}_ENABLED", "false")
        get_settings.cache_clear()
        app = create_app()
        with TestClient(app) as client:
            assert client.get("/v1/news/monitor", headers=ADMIN).json()["mirror"] is None
            assert client.get("/v1/news/agents", headers=ADMIN).json()["mirror"] is None
            assert client.get("/v1/news/bot/skill", headers={"X-Bot-Key": KEY}).status_code == 200
            assert client.app.state.scheduler_task is not None
    finally:
        get_settings.cache_clear()


def test_only_a_waiting_conversation_or_folder_can_be_ignored(monkeypatch, tmp_path):
    """An id that is not in the queue used to be stored as ignored, by anyone signed in:
    a folder nobody had mapped could be hidden from everyone, with no way back."""
    try:
        app = _app(monkeypatch, tmp_path, mirror="")
        for name in ("MONITOR", "LIVE", "MAIL", "DRIVE", "SCHEDULER"):
            monkeypatch.setenv(f"PULSE_{name}_ENABLED", "false")
        get_settings.cache_clear()
        app = create_app()
        user = {**ADMIN, "X-User-Roles": "Analyst", "X-User-Email": "rm@example.com"}
        with TestClient(app) as client:
            r = client.post("/v1/mail/queue/ignore", json={"key": "nope"}, headers=user)
            assert r.status_code == 404, r.text
            r = client.post("/v1/drive/queue/ignore", json={"folder_id": "nope"}, headers=user)
            assert r.status_code == 404, r.text
            dr = client.app.state.drive_reader
            assert "nope" not in dr._sec("EVAM", "drive_ignored")   # noqa: SLF001
    finally:
        get_settings.cache_clear()


def test_a_batch_longer_than_twenty_calls_is_refused_whole(monkeypatch, tmp_path):
    try:
        app = _app(monkeypatch, tmp_path, mirror="")
        for name in ("MONITOR", "LIVE", "MAIL", "DRIVE", "SCHEDULER"):
            monkeypatch.setenv(f"PULSE_{name}_ENABLED", "false")
        get_settings.cache_clear()
        app = create_app()
        with TestClient(app) as client:
            batch = [{"jsonrpc": "2.0", "id": i, "method": "tools/list"} for i in range(21)]
            r = client.post("/v1/news/bot/mcp", json=batch, headers={"X-Bot-Key": KEY})
            assert r.status_code == 413 and "at most 20" in r.json()["error"]["message"]
            r = client.post("/v1/news/bot/mcp", json=batch[:2], headers={"X-Bot-Key": KEY})
            assert r.status_code == 200
    finally:
        get_settings.cache_clear()
