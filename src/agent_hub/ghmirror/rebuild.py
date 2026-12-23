"""The rebuild of the mirror's fact tables by its own projector (ADR-2032 S3a, section 3.10 amendment of 2026-12-23).

The tables `gh_repo`, `gh_pull`, `gh_label`, `gh_comment` and `gh_a38_review` are written only from the append-only
`hub.github_delivery_raw`, each row naming its delivery in `seq` and written at its delivery's `received_at`. They are
not rebuilt by `agent-hub rebuild-projections`, whose one transaction holds an EXCLUSIVE lock on every mutable table
while it runs: a replay of every stored delivery there would hold every hub write for a time that grows without bound.
Their projector rebuilds them instead, in its normal bounded steps:

1. `agent-hub ghmirror rebuild` (`agent_hub.ghmirror.cli`) sets the marker `rebuild_requested_at` on the projector's
   row of `hub.gh_position` (`REQUEST`), audited `ghmirror.rebuild`;
2. the projector's next step takes the marker (`START`): it remembers the position reached as `replay_until` and starts
   clearing;
3. each further step deletes one batch of `BATCH` rows of the first table that still holds rows (`CLEAR`, by the
   primary key forward from the last cleared ID, which the position row keeps in `clear_table` and `cleared_through`,
   `CLEARED_THROUGH`), in a transaction of its own; when all five are empty (`CLEARED`) the position goes back to 0;
4. the projector then takes the stored deliveries from the start, one per transaction as always, and up to
   `replay_until` it writes their rows and their events (`agent_hub.ghmirror.store.apply` without `record`). What a
   replay writes besides the rows:
   - `gh_pull_event`: the event of each pull request delivery, with `ON CONFLICT DO NOTHING` on the unique index
     `gh_pull_event_once` (NULLS NOT DISTINCT), so an event the first projection wrote is not written twice - also not
     over two hooks or by a second rebuild - and an event a failed first projection never wrote is written now;
   - `gh_sync_reason`: no reason of a tie or of a fact from the future, and a reason of kind `delivery` (recorded
     closed) is not recorded again; a delivery that fails again for an object keeps its reason open or opens one when
     the object has none of that cause (`store.note_reason`; the reason names the newest failing delivery). When a
     replayed delivery applies without error for an object - its fact new, newer or no change, or a `label` `created` -
     it closes the object's open `failed` and `field_missing` reasons up to its own `seq`, which a failed first
     projection left (`store.REPAIR`); never on a tie and never a later delivery's reason: an open tie stays open
     through a rebuild;
   - `gh_count`: nothing - each delivery stays counted once, as its first projection counted it (also as `failed`).

   A rebuild is so idempotent: two in a row end in the same rows, events, open reasons and counts;
5. the step that reaches `replay_until` ends the rebuild (`replay_until` back to NULL); deliveries after it are
   projected as new ones.

The comparison (`agent_hub.ghmirror.compare`) pauses while a rebuild is requested, clears or replays. A request while a
rebuild runs starts it again and keeps the furthest position as `replay_until`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

TABLES = (
    "gh_a38_review",
    "gh_comment",
    "gh_label",
    "gh_pull",
    "gh_repo",
    "gh_check_suite",
    "gh_check_run",
    "gh_status",
    "gh_workflow_run",
    "gh_workflow_job",
)
"""The mirror's tables the projector rebuilds, emptied in this order; the last five are S4's, and `gh_ci_head` is
emptied with them: each batch of runs or statuses deletes the CI state of the commits it held, since every row of
`gh_ci_head` was derived from at least one run or status of its commit."""
BATCH = 2_000
"""Rows one step of the clearing deletes, each step a transaction of its own."""
CLEAR = {
    "gh_a38_review": (
        "WITH d AS (DELETE FROM hub.gh_a38_review WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_a38_review WHERE id > %s"
        " ORDER BY id LIMIT %s)) RETURNING id) SELECT count(*), max(id) FROM d"
    ),
    "gh_comment": (
        "WITH d AS (DELETE FROM hub.gh_comment WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_comment WHERE id > %s"
        " ORDER BY id LIMIT %s)) RETURNING id) SELECT count(*), max(id) FROM d"
    ),
    "gh_label": (
        "WITH d AS (DELETE FROM hub.gh_label WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_label WHERE id > %s"
        " ORDER BY id LIMIT %s)) RETURNING id) SELECT count(*), max(id) FROM d"
    ),
    "gh_pull": (
        "WITH d AS (DELETE FROM hub.gh_pull WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_pull WHERE id > %s"
        " ORDER BY id LIMIT %s)) RETURNING id) SELECT count(*), max(id) FROM d"
    ),
    "gh_repo": (
        "WITH d AS (DELETE FROM hub.gh_repo WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_repo WHERE id > %s"
        " ORDER BY id LIMIT %s)) RETURNING id) SELECT count(*), max(id) FROM d"
    ),
    "gh_check_suite": (
        "WITH d AS (DELETE FROM hub.gh_check_suite WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_check_suite WHERE id > %s"
        " ORDER BY id LIMIT %s)) RETURNING id) SELECT count(*), max(id) FROM d"
    ),
    "gh_check_run": (
        "WITH d AS (DELETE FROM hub.gh_check_run WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_check_run WHERE id > %s"
        " ORDER BY id LIMIT %s)) RETURNING id, repository_id, head_sha AS sha),"
        " h AS (DELETE FROM hub.gh_ci_head c USING (SELECT DISTINCT repository_id, sha FROM d) x"
        " WHERE c.repository_id = x.repository_id AND c.head_sha = x.sha) SELECT count(*), max(id) FROM d"
    ),
    # a status's ID is unique (gh_status_id), so the clearing goes forward by it
    "gh_status": (
        "WITH d AS (DELETE FROM hub.gh_status WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_status WHERE id > %s"
        " ORDER BY id LIMIT %s)) RETURNING id, repository_id, sha),"
        " h AS (DELETE FROM hub.gh_ci_head c USING (SELECT DISTINCT repository_id, sha FROM d) x"
        " WHERE c.repository_id = x.repository_id AND c.head_sha = x.sha) SELECT count(*), max(id) FROM d"
    ),
    # every attempt of a run with its run: a batch takes whole run IDs, so the next one starts behind them
    "gh_workflow_run": (
        "WITH d AS (DELETE FROM hub.gh_workflow_run WHERE id = ANY(ARRAY(SELECT DISTINCT id FROM hub.gh_workflow_run"
        " WHERE id > %s ORDER BY id LIMIT %s)) RETURNING id) SELECT count(*), max(id) FROM d"
    ),
    "gh_workflow_job": (
        "WITH d AS (DELETE FROM hub.gh_workflow_job WHERE id = ANY(ARRAY(SELECT id FROM hub.gh_workflow_job"
        " WHERE id > %s ORDER BY id LIMIT %s)) RETURNING id) SELECT count(*), max(id) FROM d"
    ),
}
"""One batch of each table forward from the last cleared ID, written out (the runs' and the statuses' with the CI
states of their commits), so the scan of the hub's deletes
(`tests/platform/hub/storage/test_history.py`) reads each table. Forward by key, the batch starts behind the rows
deleted before and never passes over them, also while another transaction's snapshot keeps them in the index."""
REQUEST = (
    "UPDATE hub.gh_position SET rebuild_requested_at = %s WHERE name = 'projector'"
    " RETURNING seq, replay_until, clearing"
)
START = (
    "UPDATE hub.gh_position SET clearing = true, clear_table = 'gh_a38_review', cleared_through = 0,"
    " replay_until = GREATEST(COALESCE(replay_until, 0), seq), rebuild_requested_at = NULL, moved_at = %s"
    " WHERE name = 'projector'"
)
CLEARED_THROUGH = (
    "UPDATE hub.gh_position SET clear_table = %s, cleared_through = %s, moved_at = %s WHERE name = 'projector'"
)
CLEARED = (
    "UPDATE hub.gh_position SET clearing = false, clear_table = NULL, cleared_through = NULL, seq = 0,"
    " replay_until = NULLIF(replay_until, 0), moved_at = %s WHERE name = 'projector'"
)
STATEMENTS = (*CLEAR.values(), REQUEST, START, CLEARED_THROUGH, CLEARED)
"""The statements of the rebuild beside the projector's; `tests/platform/hub/ghmirror/test_timing.py` times each."""


def request(connection: Any, now: datetime) -> dict[str, Any]:
    """Set the marker of a rebuild (module docstring, step 1); what the projector's row held."""
    seq, replay_until, clearing = connection.execute(REQUEST, (now,)).fetchone()  # the row is seeded by the migration
    return {"position": int(seq), "rebuilding": replay_until is not None or bool(clearing)}


def clear_step(connection: Any, now: datetime, table: str, after: int) -> str:
    """One step of the clearing (module docstring, step 3) from the table `table` on, behind its ID `after` (the
    position row's `clear_table` and `cleared_through`): the table it deleted rows of, or `cleared` when every table is
    empty and the position went back to 0."""
    for name in TABLES[TABLES.index(table) :]:
        deleted, last = connection.execute(CLEAR[name], (after, BATCH)).fetchone()
        if deleted:
            connection.execute(CLEARED_THROUGH, (name, last, now))
            return name
        after = 0
    connection.execute(CLEARED, (now,))
    return "cleared"
