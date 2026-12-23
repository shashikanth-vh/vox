"""A draft that cannot finish is not paid for twice, and never replaces a finished one.

On 27 Oct and again on 20 Dec the engine's account ran out of credit in the middle of a
CAM. Every call after that was refused, the job wrote "could not be drafted" over the parts
it had lost and saved the result over the complete memo before it; the next run paid for
every part again. Three things answer that:

* ``OutOfCredit`` — the engine's refusal for want of money, told apart from a refusal a
  retry may get past. ``RunStopped`` — what the drafter raises on it: nothing more is asked
  of the engine and nothing is filed.
* ``RunStore`` — every answer a run paid for, kept by what was asked. The run after an
  interrupted one takes those answers instead of asking again; a run that finishes clears
  them. Only an EARLIER run's answers are taken: a step that asks the same thing twice in
  one run wants a second answer, not the first again.
* ``lead`` — the opening of a prompt, by which calls that open alike are told. The first of
  them goes alone, so the provider has the opening on record (at a fraction of the price)
  when the rest arrive.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import time
from pathlib import Path
from typing import Any

from evam_backend_core.logging import get_logger

log = get_logger("cam.run")

# Money, not a rate limit: "quota exceeded" alone is a busy minute and is retried.
_NO_CREDIT = re.compile(r"no credits?\b|insufficient[ _](?:credits?|balance|funds|quota)"
                        r"|credit balance is too low|payment required", re.I)
# Calls that open with the same text this long share what the provider keeps of it.
LEAD_CHARS = 8_000


class OutOfCredit(RuntimeError):
    """The engine refused because its account has no credit. Asking again changes nothing."""


class RunStopped(Exception):
    """The draft was stopped part-way and nothing was filed. Not a RuntimeError: the
    drafter's own handlers turn those into a part marked "could not be drafted"."""

    def __init__(self, why: str, kept_days: int = 0) -> None:
        super().__init__(why)
        self.why, self.kept_days = why, kept_days

    def said(self, where: str = "") -> str:
        """As the analyst should read it."""
        at = f" at \"{where}\"" if where else ""
        kept = (f" What was already written is kept for {self.kept_days} days and is not "
                "paid for again: add credit, then generate again on the same documents."
                if self.kept_days else " Add credit, then generate again.")
        return (f"{self.why} PRISM stopped{at} and filed nothing: the memo saved before "
                f"this run is unchanged.{kept}")


def refusal(status: int, detail: str) -> RuntimeError:
    """An engine's HTTP refusal as the error to raise."""
    text = f"The drafting engine refused (HTTP {status})" + (f": {detail}" if detail else ".")
    if status == 402 or _NO_CREDIT.search(detail or ""):
        return OutOfCredit(text)
    return RuntimeError(text)


def lead(system: str, user: Any) -> str:
    """What a call opens with, or "" when it is too short to be worth a wait."""
    if not isinstance(user, str) or len(user) < LEAD_CHARS:
        return ""
    return hashlib.sha256(f"{system}\x00{user[:LEAD_CHARS]}".encode()).hexdigest()


class Run:
    """One draft's answers: an earlier, interrupted run's to take, this run's to keep."""

    def __init__(self, store: RunStore, name: str, prior: dict[str, str]) -> None:
        self._store, self._name, self._prior = store, name, prior
        self.reused = 0
        self.days = store.days

    @staticmethod
    def key(*parts: Any) -> str:
        h = hashlib.sha256()
        for p in parts:
            h.update(repr(p).encode() if not isinstance(p, str) else p.encode())
            h.update(b"\x00")
        return h.hexdigest()

    def take(self, key: str) -> str | None:
        """The earlier run's answer to this exact request, once."""
        got = self._prior.pop(key, None)
        if got is not None:
            self.reused += 1
        return got

    def keep(self, key: str, text: str) -> None:
        self._store._put(self._name, key, text)

    def held(self, name: str, fresh: str) -> str:
        """What the run is given as context (the deal, the public record), as the run it
        resumes was given it. Every answer is kept by the whole prompt it was asked with, and
        that context prints today's date and a rolling window and grows whenever PULSE files
        something: taken fresh, a run resumed the next morning matched nothing it had paid
        for. Kept under a fixed key until the run finishes."""
        key = self.key("context", name)
        earlier = self._prior.get(key)
        if earlier is not None:
            return earlier
        self.keep(key, fresh)
        return fresh

    def finish(self) -> None:
        """The draft is filed: nothing is left to resume."""
        self._prior.clear()
        self._store._drop(self._name)


class RunStore:
    """Where interrupted runs wait. With a ``directory`` (the fact sheets' volume) they
    survive a restart; without, they live as long as the service does."""

    def __init__(self, directory: str | None = None, days: int = 3) -> None:
        self.days = days
        self._mem: dict[str, dict[str, tuple[float, str]]] = {}
        self.dir: Path | None = None
        if directory:
            try:
                root = Path(directory) / "runs"
                root.mkdir(parents=True, exist_ok=True)
                probe = root / ".probe"
                probe.write_text("ok")
                probe.unlink()
                self.dir = root
            except OSError as exc:
                log.warning("cam_run_store_unwritable dir=%s error=%s — interrupted runs "
                            "kept in memory only", directory, exc)

    def open(self, run_id: str) -> Run:
        """The run for this report: what an earlier run left, if it is recent enough."""
        name = hashlib.sha256(run_id.encode()).hexdigest()[:32]
        since = time.time() - self.days * 86_400
        self._sweep(since)
        prior = {k: text for k, (at, text) in self._mem.get(name, {}).items() if at >= since}
        if self.dir is not None and (self.dir / name).is_dir():
            for f in (self.dir / name).glob("*.txt"):
                try:
                    if f.stat().st_mtime >= since:
                        prior[f.stem] = f.read_text(encoding="utf-8")
                except OSError:
                    continue
        if prior:
            log.info("cam_run_resumed answers=%d", len(prior),
                     extra={"event": "cam_run_resumed", "answers": len(prior)})
        return Run(self, name, prior)

    def _put(self, name: str, key: str, text: str) -> None:
        self._mem.setdefault(name, {})[key] = (time.time(), text)
        if self.dir is None:
            return
        try:
            (self.dir / name).mkdir(exist_ok=True)
            tmp = self.dir / name / f".{key}.tmp"
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(self.dir / name / f"{key}.txt")     # atomic: never half an answer
        except OSError as exc:
            log.warning("cam_run_store_write_failed error=%s", exc)

    def _drop(self, name: str) -> None:
        self._mem.pop(name, None)
        if self.dir is not None:
            shutil.rmtree(self.dir / name, ignore_errors=True)

    def _sweep(self, since: float) -> None:
        """Runs nobody came back to: their text is the borrower's, and is not kept."""
        for name in [n for n, held in self._mem.items()
                     if all(at < since for at, _t in held.values())]:
            self._mem.pop(name, None)
        if self.dir is None:
            return
        try:
            for d in self.dir.iterdir():
                if d.is_dir() and all(f.stat().st_mtime < since for f in d.iterdir()):
                    shutil.rmtree(d, ignore_errors=True)
        except OSError:
            return
