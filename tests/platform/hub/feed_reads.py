"""The read-log rows of one reader of one feed (ADR-063 section 3, addendum of 2026-12-14): a feed route declares its
position parameters (`read_cursor`), so the polls of one reader with a moving position are one row and a count."""

from __future__ import annotations

from typing import Any


def feed_reads(hub: Any, actor_id: str, action: str) -> tuple[int, list[int]]:
    """Flush the read log, then the number of `action` rows of the reader and the `repeats` of its `audit.repeat`
    rows of that action, in the order written."""
    hub.flush_read_log()
    with hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT action, detail FROM hub.audit WHERE actor_id = %s::uuid"
            " AND (action = %s OR (action = 'audit.repeat' AND detail->>'action' = %s)) ORDER BY seq",
            (actor_id, action, action),
        ).fetchall()
    firsts = sum(1 for row_action, _ in found if row_action == action)
    repeats = [int(detail["repeats"]) for row_action, detail in found if row_action == "audit.repeat"]
    return firsts, repeats
