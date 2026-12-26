"""One pass over the pending starts of the light checks: the hub's only place that sends them.

A pass reads the pending starts from the oldest on, page by page, and ends after `LIMIT` outcomes, so one run of the
job sends at most `LIMIT` starts, or after `PAGES` full pages. A start whose organization holds its writes is `held`: it
claims nothing, so it is no outcome that ends a pass.

One start never ends the pass. When the hold or the trusted workflows of a start cannot be read, that start is
`read_failed`: logged, without a record, tried again by a later pass and, like a held one, no outcome that ends a pass. A
failure after the claim stays `error` and counts, since the start may have been sent.

A pass that stops before the last pending start leaves its position (`RESUME`), and the next one goes on after it; a pass
that read to the end lets the next one begin with the oldest again. So starts held or failing at the front never hide the
newer ones.
"""

from __future__ import annotations

import logging
from typing import Any

LOG = logging.getLogger("hub.starts")
LIMIT = 3
PAGES = 2
READ_FAILED = "read_failed"
RESUME: list[int | None] = [None]
"""The position after which the next pass of this process reads; None: from the oldest (module docstring)."""


def _one(store: Any, sender: Any, start: Any) -> str:
    """Carry out one start; the name of its outcome."""
    try:
        held = sender.held(start.org)
        if held is not None:
            return f"held:{held}"
        workflows = store.workflows(start.repo)
    except Exception:
        LOG.exception("start key=%s: the read before the claim failed", start.key)
        return READ_FAILED
    if not store.claim(start.key):
        return "locked"
    try:
        sender.send(start, workflows)
    except Exception:
        LOG.exception("start key=%s: the sending failed", start.key)
        store.finish(start.key, "error")
        return "error"
    store.finish(start.key, "done")
    return "done"


def run_pass(store: Any, sender: Any) -> dict[str, int]:
    """One pass (module docstring); the count of each outcome."""
    counted: dict[str, int] = {}
    after = RESUME[0]
    handled = 0
    for _ in range(PAGES):
        rows = store.pending(after, LIMIT)
        for start in rows:
            name = _one(store, sender, start)
            counted[name] = counted.get(name, 0) + 1
            handled += name not in ("locked", READ_FAILED) and not name.startswith("held:")
        if len(rows) < LIMIT:
            RESUME[0] = None
            break
        after = RESUME[0] = rows[-1].position
        if handled >= LIMIT:
            break
    if counted:
        LOG.info("starts %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted
