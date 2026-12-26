"""One pass over the pending starts of the light checks: the hub's only place that sends them.

A pass reads the pending starts from the oldest on, page by page, and ends after `LIMIT` outcomes, so one run of the
job sends at most `LIMIT` starts, or after `PAGES` full pages. A start whose organization holds its writes is `held`: it
claims nothing, so it is no outcome that ends a pass.
"""

from __future__ import annotations

import logging
from typing import Any

LOG = logging.getLogger("hub.starts")
LIMIT = 3
PAGES = 2


def _one(store: Any, sender: Any, start: Any) -> str:
    """Carry out one start; the name of its outcome."""
    held = sender.held(start.org)
    if held is not None:
        return f"held:{held}"
    workflows = store.workflows(start.repo)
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
    after = None
    handled = 0
    for _ in range(PAGES):
        rows = store.pending(after, LIMIT)
        for start in rows:
            name = _one(store, sender, start)
            counted[name] = counted.get(name, 0) + 1
            handled += name != "locked" and not name.startswith("held:")
        if len(rows) < LIMIT or handled >= LIMIT:
            break
        after = rows[-1].position
    if counted:
        LOG.info("starts %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted
