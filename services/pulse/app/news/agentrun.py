"""Start the Claude search agent from the PULSE screen.

The agent is a Claude Code scheduled task (claude.ai/code/routines) that works the same
worklist as the Grok Bot. Besides its own schedule it has an API trigger: a per-task
token, made by a person in claude.ai, that can start that one task and nothing else.
PULSE keeps the token as a secret and presses the trigger for an Admin; the run then
calls PULSE back like any scheduled run. The trigger answers with the run's address and
nothing more: Claude's service reports no tokens or cost per run, so PULSE counts what
it can see itself (``Monitor.agent_runs``).
"""
from __future__ import annotations

from typing import Any

# The only place the token may go: Anthropic's trigger endpoint for a task (trig_…).
FIRE_PREFIX = "https://api.anthropic.com/v1/claude_code/routines/trig_"
FIRE_BETA = "experimental-cc-routine-2026-04-01"
_TIMEOUT_S = 30.0


class FireError(Exception):
    """The trigger refused or failed; the message says why, for the screen."""


def ready(url: str, token: str, setting: str = "PULSE_CLAUDE_FIRE") -> tuple[bool, str]:
    """Whether a task can be started (``setting``: whose trigger it is), and if not, the
    reason in words."""
    if not url.strip() or not token.strip():
        return False, (f"Not set up: the task's API trigger ({setting}_URL and "
                       f"{setting}_TOKEN) is not configured on this server.")
    if not (url.strip().startswith(FIRE_PREFIX) and url.strip().endswith("/fire")):
        return False, f"{setting}_URL is not a Claude task trigger address."
    return True, ""


def run_text(cap: int) -> str:
    """What the run is told about itself. PULSE enforces the limit; this only explains
    an early 'done'."""
    return (f"Started from the PULSE screen. This run may search at most {cap} firms: "
            "PULSE stops handing out firms at that limit and the worklist then says so. "
            "Work exactly as your saved instructions say.")


async def fire(client: Any, url: str, token: str, cap: int) -> dict[str, str]:
    """Start one news run. Answers its session id and address; raises ``FireError``."""
    return await start(client, url, token, run_text(cap))


async def start(client: Any, url: str, token: str, text: str,
                setting: str = "PULSE_CLAUDE_FIRE") -> dict[str, str]:
    """Start one run of a task, telling it ``text``."""
    ok, why = ready(url, token, setting)
    if not ok:
        raise FireError(why)
    try:
        r = await client.post(url.strip(), timeout=_TIMEOUT_S, json={"text": text},
                              headers={"Authorization": f"Bearer {token.strip()}",
                                       "anthropic-version": "2023-06-01",
                                       "anthropic-beta": FIRE_BETA})
    except Exception as exc:  # noqa: BLE001 — any transport failure is said as such
        raise FireError(f"Could not reach Claude's trigger: {type(exc).__name__}.") from exc
    if r.status_code == 200:
        body = r.json() if r.content else {}
        return {"session_id": str(body.get("claude_code_session_id") or ""),
                "session_url": str(body.get("claude_code_session_url") or "")}
    why = {401: "the trigger token is wrong or was regenerated — make a new one and "
                f"set {setting}_TOKEN",
           404: f"the task was not found — check {setting}_URL",
           429: "too many starts this hour (Claude allows 30 an hour per task)",
           400: "the task is paused, or the request was refused"}.get(
        r.status_code, "Claude's service did not start it")
    raise FireError(f"Claude did not start the run (HTTP {r.status_code}): {why}.")
