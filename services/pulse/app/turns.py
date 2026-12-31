"""One at a time per thing. Every colleague's mailbox holds its own copy of a
conversation and every colleague's Drive shows the same shared files; their passes run
side by side (each starts the moment its owner connects). Whoever reaches a
conversation or a file first takes its turn; the others wait, then find it filed."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator


class Turns:
    def __init__(self) -> None:
        self._held: dict[str, tuple[asyncio.Lock, int]] = {}

    @contextlib.asynccontextmanager
    async def of(self, key: str) -> AsyncIterator[None]:
        lock, waiting = self._held.get(key) or (asyncio.Lock(), 0)
        self._held[key] = (lock, waiting + 1)
        try:
            async with lock:
                yield
        finally:
            lock, waiting = self._held[key]
            if waiting <= 1:
                del self._held[key]          # nobody else is waiting: nothing is kept
            else:
                self._held[key] = (lock, waiting - 1)
