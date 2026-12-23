"""Open a search-agent sweep from the command line, for an operator without a sign-in
to the screen: ``python -m app.news.sweep_cli --agent claude --days 30 [--deep]``.

The monitor keeps its memory in one file that the running service holds in memory and
rewrites, so this edits the file only with PULSE stopped — run it as a one-off container
(``docker compose run --rm --no-deps pulse python -m app.news.sweep_cli …``) between
``stop pulse`` and ``up -d pulse``. The screen's sweep button does the same live."""
from __future__ import annotations

import argparse
import os
import sys

from app.news import monitor as mon


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--agent", choices=("claude", "grok"), default="claude")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--tenant", default=os.environ.get("PULSE_BOT_TENANT", "EVAM"))
    ap.add_argument("--file", default=os.environ.get("PULSE_MONITOR_FILE",
                                                     "/data/pulse/monitor.json"))
    ap.add_argument("--by", default="operator")
    ap.add_argument("--deep", action="store_true",
                    help="every firm at the deep depth, covered only when its deep check passes")
    a = ap.parse_args(argv)
    if not os.path.exists(a.file):
        print(f"no monitor file at {a.file}", file=sys.stderr)
        return 1
    store = mon.MonitorStore(a.file)
    sweep = mon.open_sweep(store, a.tenant, a.agent, a.days, by=a.by, deep=a.deep)
    store.save()
    print(f"{a.agent} {'deep ' if a.deep else ''}sweep open for {a.tenant.upper()}: the last "
          f"{sweep['days']} days, every watched firm"
          + (f" ({len(sweep['done'])} deep-checked in the last day already covered)"
             if a.deep else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
