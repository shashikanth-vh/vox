"""Bake the Whisper models into the image (run at BUILD time only).

STT_MODEL_SIZE is the default model; STT_EXTRA_MODELS (comma/space list) adds others
selectable per request. huggingface.co drops a download now and then (anonymous rate
limits, a slow CDN), so each model is tried five times with a growing pause before the
build gives up — one hiccup no longer fails a whole deployment.
"""

from __future__ import annotations

import os
import sys
import time

from faster_whisper.utils import download_model

TRIES = 5


def main() -> None:
    sizes = {os.environ["STT_MODEL_SIZE"],
             *os.environ.get("STT_EXTRA_MODELS", "").replace(",", " ").split()}
    for size in sorted(s for s in sizes if s):
        for n in range(1, TRIES + 1):
            try:
                download_model(size, cache_dir="/opt/models")
                print(f"model {size}: ok", flush=True)
                break
            except Exception as exc:  # noqa: BLE001 - network faults come in many types
                print(f"model {size}: attempt {n} of {TRIES} failed: {type(exc).__name__}: {exc}",
                      file=sys.stderr, flush=True)
                if n == TRIES:
                    raise
                time.sleep(20 * n)


if __name__ == "__main__":
    main()
