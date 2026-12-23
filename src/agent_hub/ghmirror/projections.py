"""Rebuild of the mirror's fact tables (ADR-027 section 4: `<area>/projections.py:REBUILDERS`; ADR-2032 S3a).

The tables `gh_repo`, `gh_pull`, `gh_label`, `gh_comment` and `gh_a38_review` are of the class `projection`
(`agent_hub.storage.history`): written only from the append-only `hub.github_delivery_raw`. `rebuild(connection)`
empties them (`CLEAR`, `BATCH` rows a statement by the primary key) and replays the stored deliveries up to the
projector's position (`PAGE`, `PAGE_ROWS` deliveries a statement by the primary key) in the order of `seq`, each through
`agent_hub.ghmirror.facts.read` and `agent_hub.ghmirror.store.apply` in a savepoint, as the projector applies it: a
delivery whose content the projector refused (`projector.CONTENT_ERRORS`) is refused again and written nowhere. A row's
`written_at` is its delivery's `received_at`, so the replay writes the very rows the projector wrote, and
`agent-hub rebuild-projections --check` finds no difference while the incremental state is sound.

It writes nothing else: no reason (`gh_sync_reason`), no count (`gh_count`), no position (`gh_position`), no
comparison (`gh_compare`) and no event (`gh_pull_event` is append-only and keeps its rows), inside the caller's
transaction like every rebuilder (`agent_hub.backup.rebuild`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

import psycopg

from agent_hub.ghmirror import facts, projector, store

TABLES = ("gh_a38_review", "gh_comment", "gh_label", "gh_pull", "gh_repo")
"""The mirror's tables of the class `projection`, emptied in this order before the replay."""
BATCH = 2_000
"""Rows one statement of `CLEAR` deletes."""
PAGE_ROWS = 100
"""Stored deliveries one statement of `PAGE` reads (their bodies are held until they are applied)."""
CLEAR = {
    "gh_a38_review": (
        "DELETE FROM hub.gh_a38_review WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_a38_review ORDER BY id LIMIT %s))"
    ),
    "gh_comment": (
        "DELETE FROM hub.gh_comment WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_comment ORDER BY id LIMIT %s))"
    ),
    "gh_label": "DELETE FROM hub.gh_label WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_label ORDER BY id LIMIT %s))",
    "gh_pull": "DELETE FROM hub.gh_pull WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_pull ORDER BY id LIMIT %s))",
    "gh_repo": "DELETE FROM hub.gh_repo WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_repo ORDER BY id LIMIT %s))",
}
"""One batch of each table, written out, so the scan of the hub's deletes (`tests/platform/hub/storage/test_history.py`)
reads each table."""
PAGE = (
    "SELECT r.seq, r.event, r.body, r.received_at, CASE WHEN h.kind = 'owner' THEN h.owner END"
    " FROM hub.github_delivery_raw r"
    " LEFT JOIN hub.github_hook h ON h.id = r.hook_id"
    " WHERE r.seq > %s AND r.seq <= (SELECT seq FROM hub.gh_position WHERE name = 'projector') ORDER BY r.seq LIMIT %s"
)
STATEMENTS = (*CLEAR.values(), PAGE)
"""The rebuilder's own statements beside those of `store.STATEMENTS`; `tests/platform/hub/ghmirror/test_timing.py`
times each of them."""


def _clear(connection: psycopg.Connection[Any]) -> None:
    for table in TABLES:
        while connection.execute(CLEAR[table], (BATCH,)).rowcount == BATCH:
            pass


def _replay(connection: psycopg.Connection[Any], row: tuple[Any, ...]) -> None:
    seq, event, body, received_at, owner = row
    payload = projector.payload_of(bytes(body))
    if payload is None:
        return
    delivery = store.Delivery(int(seq), received_at, None if owner is None else str(owner))
    try:
        with connection.transaction():
            store.apply(connection, facts.read(str(event), payload), delivery, received_at, record=False)
    except projector.CONTENT_ERRORS:
        return


def rebuild(connection: psycopg.Connection[Any]) -> int:
    """Empty the mirror's tables of the class `projection` and replay the stored deliveries up to the projector's
    position into them (module docstring); the number of deliveries replayed."""
    _clear(connection)
    after, replayed = 0, 0
    while rows := connection.execute(PAGE, (after, PAGE_ROWS)).fetchall():
        for row in rows:
            _replay(connection, tuple(row))
        replayed += len(rows)
        after = int(rows[-1][0])
    return replayed


REBUILDERS: Mapping[str, Callable[[psycopg.Connection[Any]], int]] = {"ghmirror": rebuild}
