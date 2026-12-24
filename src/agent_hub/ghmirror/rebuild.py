"""The rebuild of the mirror's fact tables by its own projector (ADR-2032 S3a, section 3.10 amendment of 2026-12-23).

The tables `gh_repo`, `gh_pull`, `gh_label`, `gh_comment` and `gh_a38_review`, the reviews' `gh_review` and
`gh_review_thread`, and S4's `gh_check_run`, `gh_status` and `gh_workflow_run` (`TABLES`), are written only from the
append-only `hub.github_delivery_raw`, each row naming its delivery in `seq` and written at its delivery's
`received_at`. They are
not rebuilt by `agent-hub rebuild-projections`, whose one transaction holds an EXCLUSIVE lock on every mutable table
while it runs: a replay of every stored delivery there would hold every hub write for a time that grows without bound.
Their projector rebuilds them instead, in its normal bounded steps:

1. `agent-hub ghmirror rebuild` (`agent_hub.ghmirror.cli`) sets the marker `rebuild_requested_at` on the projector's
   row of `hub.gh_position` (`REQUEST`), audited `ghmirror.rebuild`;
2. the projector's next step takes the marker (`START`): it remembers the position reached as `replay_until` and starts
   clearing;
3. each further step deletes one batch, at most `BATCH` rows, of the first table that still holds rows (`CLEAR`, by
   the whole primary key forward from the last cleared key, which the position row keeps in `clear_table`,
   `cleared_through`, `cleared_attempt` and `cleared_owner`, `CLEARED_THROUGH`), in a transaction of its own - S4's
   three tables only while the switch `github_mirror_checks_model` is on (`clear_step`); when all are empty
   (`CLEARED`) the position goes back to 0;
4. the projector then takes the stored deliveries from the start, one per transaction as always, and up to
   `replay_until` it writes their rows and their events (`agent_hub.ghmirror.store.apply` without `record`). What a
   replay writes besides the rows:
   - `gh_pull_event`: the event of each pull request delivery, with `ON CONFLICT DO NOTHING` on the unique index
     `gh_pull_event_once` (NULLS NOT DISTINCT), so an event the first projection wrote is not written twice - also not
     over two hooks or by a second rebuild - and an event a failed first projection never wrote is written now;
   - `gh_sync_reason`: no reason of a tie or of a fact from the future (but of S4's kinds, below), and a reason of
     kind `delivery` (recorded closed) is not recorded again; a delivery that fails again for an object keeps its
     reason open or opens one when the object has none of that cause (`store.note_reason`; the reason names the newest
     failing delivery), and gets a reason of its own where the open one names a later delivery the replay has not
     reached (`store.SUPERSEDE`), so that one's repair of itself leaves the earlier failure its reason and the later
     delivery keeps its own until its replay settles it. When a
     replayed delivery applies without error for an object - its fact new or newer, or a `label` `created` that
     inserts its label -
     it closes the object's open `failed` and `field_missing` reasons up to its own `seq`, which a failed first
     projection left (`store.REPAIR`); never on a tie and never a later delivery's reason: an open tie stays open
     through a rebuild. A replayed fact that changes nothing (a skip, a held status, a `label` `created` whose label
     is held) closes only the reasons of its
     own delivery (`store.REPAIR_OWN`): it is no newer fact, so another delivery that still fails keeps its reason.
     S4's kinds (`store.CHECK_KINDS`) are the exception: their deliveries stored while the switch
     `github_mirror_checks_model` was off have their first projection here, so the replay opens their `tie` and
     `future` reasons once, as a first projection does, and a fact of them written as new or newer closes the object's
     open reasons of its own and earlier deliveries (`store.REPLAY_CLOSE`), never a later one's; so do the reviews'
     kinds, whose deliveries an earlier version skipped (`store.FIRST_IN_REPLAY`), except that a review's
     `field_missing` and `failed` reasons close only by a dismissal and a thread's by nothing
     (`agent_hub.ghmirror.reviewstore`). A review delivery whose object cannot be read names no commit, so its replay
     records no reason of kind `delivery` (`projector._failed`): one an earlier version skipped gets none. A
     repository's fact written as new or newer marks the rows of its ID `moved` as at the first projection
     (`store._moved`, opened only where the row has none open) and closes its own row's `moved` reason up to its `seq`
     (`store.REPAIRED_MOVED`), so the rebuild the binding's migration requests opens the `moved` reasons of the
     deliveries stored before it;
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
    "gh_review",
    "gh_review_thread",
    "gh_check_run",
    "gh_status",
    "gh_workflow_run",
)
"""The mirror's tables the projector rebuilds, emptied in this order; `gh_review` and `gh_review_thread` are the
reviews' (`REVIEW_TABLES`), the last three S4's (`CHECK_TABLES`). S4's tables come last, so a step that reaches them
with the switch off ends the clearing at once (`CLEARED`) and no table follows that a later step with it on would
clear without them."""
CHECK_TABLES = frozenset({"gh_check_run", "gh_status", "gh_workflow_run"})
"""S4's tables, cleared only while the switch `github_mirror_checks_model` is on (`clear_step`)."""
REVIEW_TABLES = frozenset({"gh_review", "gh_review_thread"})
"""The tables of the reviews and review threads (`agent_hub.ghmirror.reviewstore`), cleared like S3a's: their events are
projected while the switch `github_mirror` is on."""
BATCH = 2_000
"""The rows one step of the clearing deletes at most (`CLEAR`), each step a transaction of its own."""
CLEAR = {
    "gh_a38_review": (
        "WITH s AS (SELECT id, owner FROM hub.gh_a38_review WHERE (id, owner) > (%(id)s, %(owner)s)"
        " ORDER BY id, owner LIMIT %(batch)s), d AS (DELETE FROM hub.gh_a38_review WHERE id = ANY(ARRAY(SELECT id"
        " FROM s)) AND (id, owner) > (%(id)s, %(owner)s) AND (id, owner) <= (SELECT id, owner FROM s"
        " ORDER BY id DESC, owner DESC LIMIT 1) RETURNING id, owner)"
        " SELECT count(*) OVER (), id, 0, owner FROM d ORDER BY id DESC, owner DESC LIMIT 1"
    ),
    "gh_comment": (
        "WITH s AS (SELECT id, owner FROM hub.gh_comment WHERE (id, owner) > (%(id)s, %(owner)s)"
        " ORDER BY id, owner LIMIT %(batch)s), d AS (DELETE FROM hub.gh_comment WHERE id = ANY(ARRAY(SELECT id"
        " FROM s)) AND (id, owner) > (%(id)s, %(owner)s) AND (id, owner) <= (SELECT id, owner FROM s"
        " ORDER BY id DESC, owner DESC LIMIT 1) RETURNING id, owner)"
        " SELECT count(*) OVER (), id, 0, owner FROM d ORDER BY id DESC, owner DESC LIMIT 1"
    ),
    "gh_label": (
        "WITH s AS (SELECT id, owner FROM hub.gh_label WHERE (id, owner) > (%(id)s, %(owner)s)"
        " ORDER BY id, owner LIMIT %(batch)s), d AS (DELETE FROM hub.gh_label WHERE id = ANY(ARRAY(SELECT id"
        " FROM s)) AND (id, owner) > (%(id)s, %(owner)s) AND (id, owner) <= (SELECT id, owner FROM s"
        " ORDER BY id DESC, owner DESC LIMIT 1) RETURNING id, owner)"
        " SELECT count(*) OVER (), id, 0, owner FROM d ORDER BY id DESC, owner DESC LIMIT 1"
    ),
    "gh_pull": (
        "WITH s AS (SELECT id, owner FROM hub.gh_pull WHERE (id, owner) > (%(id)s, %(owner)s)"
        " ORDER BY id, owner LIMIT %(batch)s), d AS (DELETE FROM hub.gh_pull WHERE id = ANY(ARRAY(SELECT id"
        " FROM s)) AND (id, owner) > (%(id)s, %(owner)s) AND (id, owner) <= (SELECT id, owner FROM s"
        " ORDER BY id DESC, owner DESC LIMIT 1) RETURNING id, owner)"
        " SELECT count(*) OVER (), id, 0, owner FROM d ORDER BY id DESC, owner DESC LIMIT 1"
    ),
    "gh_repo": (
        "WITH s AS (SELECT id, owner FROM hub.gh_repo WHERE (id, owner) > (%(id)s, %(owner)s)"
        " ORDER BY id, owner LIMIT %(batch)s), d AS (DELETE FROM hub.gh_repo WHERE id = ANY(ARRAY(SELECT id"
        " FROM s)) AND (id, owner) > (%(id)s, %(owner)s) AND (id, owner) <= (SELECT id, owner FROM s"
        " ORDER BY id DESC, owner DESC LIMIT 1) RETURNING id, owner)"
        " SELECT count(*) OVER (), id, 0, owner FROM d ORDER BY id DESC, owner DESC LIMIT 1"
    ),
    "gh_check_run": (
        "WITH s AS (SELECT id, owner FROM hub.gh_check_run WHERE (id, owner) > (%(id)s, %(owner)s)"
        " ORDER BY id, owner LIMIT %(batch)s), d AS (DELETE FROM hub.gh_check_run WHERE id = ANY(ARRAY(SELECT id"
        " FROM s)) AND (id, owner) > (%(id)s, %(owner)s) AND (id, owner) <= (SELECT id, owner FROM s"
        " ORDER BY id DESC, owner DESC LIMIT 1) RETURNING id, owner)"
        " SELECT count(*) OVER (), id, 0, owner FROM d ORDER BY id DESC, owner DESC LIMIT 1"
    ),
    "gh_status": (
        "WITH s AS (SELECT id, owner FROM hub.gh_status WHERE (id, owner) > (%(id)s, %(owner)s)"
        " ORDER BY id, owner LIMIT %(batch)s), d AS (DELETE FROM hub.gh_status WHERE id = ANY(ARRAY(SELECT id"
        " FROM s)) AND (id, owner) > (%(id)s, %(owner)s) AND (id, owner) <= (SELECT id, owner FROM s"
        " ORDER BY id DESC, owner DESC LIMIT 1) RETURNING id, owner)"
        " SELECT count(*) OVER (), id, 0, owner FROM d ORDER BY id DESC, owner DESC LIMIT 1"
    ),
    "gh_workflow_run": (
        "WITH s AS (SELECT id, attempt, owner FROM hub.gh_workflow_run WHERE (id, attempt, owner) > (%(id)s,"
        " %(attempt)s, %(owner)s) ORDER BY id, attempt, owner LIMIT %(batch)s), d AS (DELETE FROM hub.gh_workflow_run"
        " WHERE id = ANY(ARRAY(SELECT id FROM s)) AND (id, attempt, owner) > (%(id)s, %(attempt)s, %(owner)s)"
        " AND (id, attempt, owner) <= (SELECT id, attempt, owner FROM s ORDER BY id DESC, attempt DESC, owner DESC"
        " LIMIT 1) RETURNING id, attempt, owner) SELECT count(*) OVER (), id, attempt, owner FROM d"
        " ORDER BY id DESC, attempt DESC, owner DESC LIMIT 1"
    ),
    "gh_review": (
        "WITH s AS (SELECT id, owner FROM hub.gh_review WHERE (id, owner) > (%(id)s, %(owner)s)"
        " ORDER BY id, owner LIMIT %(batch)s), d AS (DELETE FROM hub.gh_review WHERE id = ANY(ARRAY(SELECT id"
        " FROM s)) AND (id, owner) > (%(id)s, %(owner)s) AND (id, owner) <= (SELECT id, owner FROM s"
        " ORDER BY id DESC, owner DESC LIMIT 1) RETURNING id, owner)"
        " SELECT count(*) OVER (), id, 0, owner FROM d ORDER BY id DESC, owner DESC LIMIT 1"
    ),
    "gh_review_thread": (
        "WITH s AS (SELECT id, owner FROM hub.gh_review_thread WHERE (id, owner) > (%(id)s, %(owner)s)"
        " ORDER BY id, owner LIMIT %(batch)s), d AS (DELETE FROM hub.gh_review_thread WHERE id = ANY(ARRAY("
        "SELECT id FROM s)) AND (id, owner) > (%(id)s, %(owner)s) AND (id, owner) <= (SELECT id, owner FROM s"
        " ORDER BY id DESC, owner DESC LIMIT 1) RETURNING id, owner)"
        " SELECT count(*) OVER (), id, 0, owner FROM d ORDER BY id DESC, owner DESC LIMIT 1"
    ),
}
"""One batch of each table forward from the last cleared key, written out, so the scan of the hub's deletes
(`tests/platform/hub/storage/test_history.py`) reads each table. Forward by key, the batch starts behind the rows
deleted before and never passes over them, also while another transaction's snapshot keeps them in the index. The key
is each table's whole primary key - (`id`, `owner`), and (`id`, `attempt`, `owner`) of `gh_workflow_run` (S3b binds
every row to its owner, `20261223224127_github_mirror_owner`) -, so a batch deletes at most `BATCH` rows however many
owners or attempts hold one ID: the first `BATCH` keys behind the cursor (`s`), each row of their IDs by the primary key
within that range of keys. It answers the rows it deleted with its last key (`id`, `attempt` - 0 for a table without
one -, `owner`), and no row when the table holds none behind the cursor."""
START_KEY = (0, 0, "")
"""The cursor before the first key of a table (`id`, `attempt`, `owner`): every ID is positive, every attempt at least 1
and every owner a login."""
REQUEST = (
    "UPDATE hub.gh_position SET rebuild_requested_at = %s WHERE name = 'projector'"
    " RETURNING seq, replay_until, clearing"
)
START = (
    "UPDATE hub.gh_position SET clearing = true, clear_table = 'gh_a38_review', cleared_through = 0,"
    " cleared_attempt = 0, cleared_owner = '', replay_until = GREATEST(COALESCE(replay_until, 0), seq),"
    " rebuild_requested_at = NULL, moved_at = %s, checks_since = NULL, checks_through = NULL, checks_cleared = false,"
    " checks_rebuilds = checks_rebuilds + 1 WHERE name = 'projector'"
)
"""The start of a rebuild; it also ends the range S4's events were projected over (`projector.ADVANCE_CHECKS`), so the
range starts at 0 again only when the clearing emptied S4's tables (`CLEARED`) and the first step after the position
returned to 0 runs with the switch on, and any step with the switch off during the replay breaks it; and it counts the
rebuild (`checks_rebuilds`), so a consumer whose reads a rebuild began between answers `unknown` (`ci.AGAIN`)."""
CLEARED_THROUGH = (
    "UPDATE hub.gh_position SET clear_table = %s, cleared_through = %s, cleared_attempt = %s, cleared_owner = %s,"
    " moved_at = %s WHERE name = 'projector'"
)
"""The cursor of the clearing after a batch: its table and the last key the batch deleted (`CLEAR`)."""
CLEARED = (
    "UPDATE hub.gh_position SET clearing = false, clear_table = NULL, cleared_through = NULL, cleared_attempt = 0,"
    " cleared_owner = '', seq = 0, replay_until = NULLIF(replay_until, 0), moved_at = %s, checks_cleared = %s"
    " WHERE name = 'projector'"
)
"""The end of the clearing; `checks_cleared` records whether it emptied S4's tables, which is so exactly when this
step runs with the switch on: S4's tables are the last of `TABLES`, so a step with it off skips them and ends here at
once, and the clearing passes a table of S4 only once a step with the switch on found it empty (no delivery is
projected while it clears)."""
STATEMENTS = (*CLEAR.values(), REQUEST, START, CLEARED_THROUGH, CLEARED)
"""The statements of the rebuild beside the projector's; `tests/platform/hub/ghmirror/test_timing.py` times each."""


def request(connection: Any, now: datetime) -> dict[str, Any]:
    """Set the marker of a rebuild (module docstring, step 1); what the projector's row held."""
    seq, replay_until, clearing = connection.execute(REQUEST, (now,)).fetchone()  # the row is seeded by the migration
    return {"position": int(seq), "rebuilding": replay_until is not None or bool(clearing)}


def clear_params(after: tuple[int, int, str], batch: int) -> dict[str, Any]:
    """The parameters of `CLEAR` for a batch of at most `batch` rows behind the key `after` (`id`, `attempt`, `owner`);
    a table without `attempt` leaves it unread."""
    return {"id": after[0], "attempt": after[1], "owner": after[2], "batch": batch}


def clear_step(
    connection: Any, now: datetime, table: str, after: tuple[int, int, str], *, checks_on: bool = False
) -> str:
    """One step of the clearing (module docstring, step 3) from the table `table` on, behind its key `after` (`id`,
    `attempt`, `owner`: the position row's `cleared_through`, `cleared_attempt` and `cleared_owner`): the table it
    deleted rows of, or `cleared` when every table is empty and the position went back to 0. S4's tables
    (`CHECK_TABLES`) are cleared only while the switch `github_mirror_checks_model` is on (`checks_on`): with it off the
    replay skips their events, so their rows stay as they were, and the projector marks the range as not projected
    (`projector.ADVANCE_CHECKS`). The cursor `after` belongs to `table` alone: every further table, also behind a
    skipped one, is cleared from its first key."""
    for name in TABLES[TABLES.index(table) :]:
        if name in CHECK_TABLES and not checks_on:
            after = START_KEY
            continue
        found = connection.execute(CLEAR[name], clear_params(after, BATCH)).fetchone()
        if found is not None:
            connection.execute(CLEARED_THROUGH, (name, found[1], found[2], found[3], now))
            return name
        after = START_KEY
    connection.execute(CLEARED, (now, checks_on))
    return "cleared"
