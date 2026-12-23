"""Studio chats on the server, with versions.

What must hold: a chat survives the browser (saved, listed, read back); every change is a
new version and an identical save is not; the newest N versions are kept; any version can
be read again; one Admin never sees another's chats; a delete moves the chat aside rather
than destroying it; and a deployment without a folder says the chats stay in the browser.
"""

from __future__ import annotations

from test_studio import _app, _call, _Sarvam


def _conv(cid: str = "chat0001", turns: int = 1, title: str = "DSCR question") -> dict:
    return {"id": cid, "title": title, "model": "glm5.3", "effort": "low", "system": "",
            "updated": f"2026-11-23T10:0{turns}:00Z",
            "turns": [{"role": "user", "content": f"q{n}", "at": "t"} for n in range(turns)]}


def _store_app(monkeypatch, tmp_path, keep: int = 50):
    monkeypatch.setenv("WORKFLOWS_STUDIO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("WORKFLOWS_STUDIO_CHAT_VERSIONS", str(keep))
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    return app


async def test_a_chat_is_kept_with_a_version_per_change(monkeypatch, tmp_path):
    app = _store_app(monkeypatch, tmp_path)
    for n in (1, 2, 2, 3):       # the repeated save is identical: not a new version
        r = await _call(app, "PUT", "/v1/studio/conversations/chat0001",
                        json={"conversation": _conv(turns=n), "reason": "answer"})
        assert r.status_code == 200, r.text
    assert r.json() == {"id": "chat0001", "version": 3, "versions": 3, "saved": True}
    listed = (await _call(app, "GET", "/v1/studio/conversations")).json()["conversations"]
    assert [c["id"] for c in listed] == ["chat0001"] and listed[0]["version"] == 3
    assert "turns" not in listed[0]                      # the list is light
    latest = (await _call(app, "GET", "/v1/studio/conversations/chat0001")).json()
    assert len(latest["conversation"]["turns"]) == 3
    vs = (await _call(app, "GET", "/v1/studio/conversations/chat0001/versions")).json()
    assert [v["version"] for v in vs["versions"]] == [3, 2, 1]
    first = (await _call(app, "GET", "/v1/studio/conversations/chat0001?version=1")).json()
    assert len(first["conversation"]["turns"]) == 1


async def test_only_the_newest_versions_are_kept(monkeypatch, tmp_path):
    app = _store_app(monkeypatch, tmp_path, keep=3)
    for n in range(1, 6):
        await _call(app, "PUT", "/v1/studio/conversations/chat0001",
                    json={"conversation": _conv(turns=n)})
    vs = (await _call(app, "GET", "/v1/studio/conversations/chat0001/versions")).json()
    assert [v["version"] for v in vs["versions"]] == [5, 4, 3]


async def test_one_admin_never_sees_anothers_chats(monkeypatch, tmp_path):
    app = _store_app(monkeypatch, tmp_path)
    await _call(app, "PUT", "/v1/studio/conversations/chat0001", json={"conversation": _conv()})
    import httpx

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://orch") as c:
        other = {"X-API-Key": "k", "X-User-Email": "someone@evamfinance.com",
                 "X-User-Roles": "Admin"}
        assert (await c.get("/v1/studio/conversations", headers=other)).json()[
            "conversations"] == []
        assert (await c.get("/v1/studio/conversations/chat0001", headers=other)).status_code == 404
    assert (await _call(app, "GET", "/v1/studio/conversations", roles="BDRM")).status_code == 403


async def test_a_deleted_chat_is_moved_aside_not_destroyed(monkeypatch, tmp_path):
    app = _store_app(monkeypatch, tmp_path)
    await _call(app, "PUT", "/v1/studio/conversations/chat0001", json={"conversation": _conv()})
    r = await _call(app, "DELETE", "/v1/studio/conversations/chat0001")
    assert r.json() == {"deleted": True}
    assert (await _call(app, "GET", "/v1/studio/conversations")).json()["conversations"] == []
    kept = [p.name for p in tmp_path.rglob(".deleted-*")]
    assert kept and kept[0].endswith("chat0001")


async def test_a_save_that_is_not_this_chat_or_too_large_is_refused(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKFLOWS_STUDIO_CHAT_MAX_MB", "1")
    app = _store_app(monkeypatch, tmp_path)
    wrong = await _call(app, "PUT", "/v1/studio/conversations/chat0001",
                        json={"conversation": _conv(cid="chat0002")})
    assert wrong.status_code == 422
    big = _conv()
    big["turns"][0]["content"] = "x" * (2 * 1024 * 1024)
    r = await _call(app, "PUT", "/v1/studio/conversations/chat0001", json={"conversation": big})
    assert r.status_code == 413 and "new chat" in r.text
    bad = await _call(app, "GET", "/v1/studio/conversations/..%2Fetc")
    assert bad.status_code in (404, 422)


async def test_without_a_folder_chats_stay_in_the_browser_and_it_says_so(monkeypatch):
    app = _app(monkeypatch)
    app.state.http = _Sarvam()
    r = await _call(app, "GET", "/v1/studio/conversations")
    assert r.status_code == 404 and "browser only" in r.text
    cfg = (await _call(app, "GET", "/v1/studio/config")).json()
    assert cfg["chats_on_server"] is False


def test_usage_is_kept_across_a_restart(tmp_path):
    from app.studio import UsageLedger

    first = UsageLedger(folder=str(tmp_path / "usage"))
    first.record("a@x", "chat", "glm5.3", ok=True, seconds=1.0,
                 usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
    first.record("a@x", "translate", "mayura:v1", ok=False, seconds=0.5, characters=40,
                 error="refused")
    with open(next((tmp_path / "usage").glob("*.jsonl")), "ab") as f:
        f.write(b'{"cut short')                     # a crash mid-line: skipped, not fatal
    again = UsageLedger(folder=str(tmp_path / "usage"))
    snap = again.snapshot("a@x")
    assert snap["kept"] is True and snap["you"]["total_tokens"] == 15
    assert snap["you"]["calls"] == 2 and snap["you"]["failed"] == 1
    assert snap["you"]["by_model"]["glm5.3"]["calls"] == 1
    assert snap["recent"][0]["api"] == "translate" and snap["since"] == first.recent[-1]["at"]
    # Without a folder: memory only, as before, and the screen is told so.
    assert UsageLedger().snapshot("a@x")["kept"] is False
