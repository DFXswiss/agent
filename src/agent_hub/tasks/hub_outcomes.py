"""The outcomes of a task's pull requests from the hub's own state, compared first (ADR-1316 work package P8, first
slice; migration `20261223040233_pr_outcome_compare`).

P8 moves the outcomes and obligations of merged pull requests from the device's reads (`agent_runner.contexts.
outcomes`, a `GET /pulls/{n}` per pull request every 15 minutes, and `obligations`) to the hub's state. Before the hub
books anything from its own state, it compares: while the switch `pr_outcomes_compare` is on (`agent_hub/features.json`),
the job `contexts.pr_outcomes_compare` (`sweep`, every `INTERVAL_SECONDS`) derives the outcome of every covered link and
keeps it beside the outcome the link has booked, with the kind of their difference. It books, closes, notifies and
answers nothing; the device's reports (`agent_hub.tasks.completion.report`) and the watch's bookings
(`completion.settle_watched`) stay exactly as they are.

**Covered** (`_WINDOW`): a link of a session (`hub.pr_link.session_id`) of an open task whose watch row names a core
pull request (`hub.pr_link_watch.repo_id`, `number`, ADR-1316 P3) that the hub's own records tie to the link's task
(`hub.core_pull_task`), in a listed, coordinated core repository whose reader keeps it current (`reader` `ok`, no read
error or failure) - the same conditions under which the watch serves the reader's state (`agent_hub.contexts.watch.
_PULL_STATE`). A link outside them is not compared: there is no device fallback and no read of GitHub (ADR-1316
section 5).

**The hub's outcome** (`hub_outcome`): from `hub.core_pull` - `merged` at GitHub's `merged_at`, `closed` at GitHub's
`closed_at`, open (None) while the pull request is open, also after a reopen.

**The kinds** (`kind_of`, `KINDS`), the hub's outcome against the booked one (`hub.pr_link.outcome`, where `open` - a
reported reopen - counts as open):

- `same`: both open, or both the same end at the same second;
- `hub_ahead`: the hub's state shows an end that is not booked yet (the device reads every `RECHECK`, never while the
  task's agent works);
- `booked_ended`: an end is booked and the hub's state shows the pull request open;
- `differs`: both ended, one `merged` and the other `closed`;
- `time`: the same end at another second (a merge the watch booked at its own time of the read, until the device brings
  GitHub's).

**Kept** (`record`, `hub.pr_outcome_compare`): one row per compared link, written only when its kind, an outcome or a
time changed (`changed_at`); `hub_since` is the first pass that saw the hub's current outcome, `kind_since` the first
pass that saw the current kind. Each pass logs the count of each kind of the links it compared.

**Bounded** (ADR-1191): a pass walks the watch rows in windows of `PAGE` by their primary key, at most `MAX_PAGES`, each
window one read and at most one write in a transaction of its own; it reads no row lock and takes no lock a request
waits for, and the only rows it writes are its own.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db.pool import transaction
from agent_hub.features import PR_OUTCOMES_COMPARE

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.contexts")
INTERVAL_SECONDS = 300.0
"""The interval of the job: the round of the device's outcome reads (`agent_runner.contexts.outcomes.ROUND_S`)."""
PAGE = 500
"""The watch rows one window reads at most."""
MAX_PAGES = 1000
"""The windows of one pass at most; the rest of the watch rows wait for the next pass."""
SAME, HUB_AHEAD, BOOKED_ENDED, DIFFERS, TIME = "same", "hub_ahead", "booked_ended", "differs", "time"
KINDS = (SAME, HUB_AHEAD, BOOKED_ENDED, DIFFERS, TIME)
"""The kinds of a comparison (module docstring, "The kinds"); the check of `hub.pr_outcome_compare.kind`."""
ENDED = ("merged", "closed")
START: tuple[UUID, int, str] = (UUID(int=0), -(2**31), "")
"""The cursor before the first watch row: no row has a smaller primary key."""
Outcome = tuple[str | None, datetime | None]
"""An outcome and its time: `(None, None)` while open."""

_WINDOW = (
    "SELECT w.wg_id, w.epoch, w.tag, l.task_id, cp.state, cp.merged_at, cp.closed_at, l.outcome, l.outcome_at"
    " FROM (SELECT wg_id, epoch, tag, repo_id, number FROM hub.pr_link_watch"
    " WHERE (wg_id, epoch, tag) > (%(wg)s, %(epoch)s, %(tag)s) ORDER BY wg_id, epoch, tag LIMIT %(page)s) w"
    " LEFT JOIN hub.pr_link l ON l.wg_id = w.wg_id AND l.epoch = w.epoch AND l.tag = w.tag"
    " AND l.session_id IS NOT NULL AND w.repo_id IS NOT NULL"
    " AND EXISTS (SELECT 1 FROM hub.task t WHERE t.id = l.task_id AND t.state <> 'closed')"
    " AND EXISTS (SELECT 1 FROM hub.core_pull_task x WHERE x.repo_id = w.repo_id AND x.number = w.number"
    " AND x.task_id = l.task_id)"
    " LEFT JOIN hub.core_repo cr ON cr.id = w.repo_id AND l.task_id IS NOT NULL AND cr.unlisted_at IS NULL"
    " AND cr.coordinated AND cr.reader = 'ok' AND cr.read_error IS NULL AND cr.read_failure IS NULL"
    " LEFT JOIN hub.core_pull cp ON cp.repo_id = cr.id AND cp.number = w.number"
    " ORDER BY w.wg_id, w.epoch, w.tag"
)
"""One window of watch rows after the cursor (module docstring, "Covered" and "Bounded"): every row of the window, so
the last one is the next cursor; the reader's row (`cp.state`) only for a covered link, else NULL."""
_RECORD = (
    "INSERT INTO hub.pr_outcome_compare AS c (wg_id, epoch, tag, task_id, kind, hub_outcome, hub_at, booked_outcome,"
    " booked_at, hub_since, kind_since, changed_at)"
    " SELECT k.wg_id, k.epoch, k.tag, k.task_id, k.kind, k.hub_outcome, k.hub_at, k.booked_outcome, k.booked_at,"
    " %(now)s, %(now)s, %(now)s FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[], %(tasks)s::uuid[],"
    " %(kinds)s::text[], %(hub_outcomes)s::text[], %(hub_ats)s::timestamptz[], %(booked_outcomes)s::text[],"
    " %(booked_ats)s::timestamptz[]) AS k(wg_id, epoch, tag, task_id, kind, hub_outcome, hub_at, booked_outcome,"
    " booked_at)"
    " ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET task_id = EXCLUDED.task_id, kind = EXCLUDED.kind,"
    " hub_outcome = EXCLUDED.hub_outcome, hub_at = EXCLUDED.hub_at, booked_outcome = EXCLUDED.booked_outcome,"
    " booked_at = EXCLUDED.booked_at,"
    " hub_since = CASE WHEN c.hub_outcome IS NOT DISTINCT FROM EXCLUDED.hub_outcome THEN c.hub_since"
    " ELSE EXCLUDED.hub_since END,"
    " kind_since = CASE WHEN c.kind = EXCLUDED.kind THEN c.kind_since ELSE EXCLUDED.kind_since END,"
    " changed_at = EXCLUDED.changed_at"
    " WHERE (c.task_id, c.kind, c.hub_outcome, c.hub_at, c.booked_outcome, c.booked_at) IS DISTINCT FROM"
    " (EXCLUDED.task_id, EXCLUDED.kind, EXCLUDED.hub_outcome, EXCLUDED.hub_at, EXCLUDED.booked_outcome,"
    " EXCLUDED.booked_at)"
)
"""The rows of a window's compared links in one statement (module docstring, "Kept"): a new link inserted, a known one
updated only when something changed."""


@dataclass(frozen=True)
class Compared:
    """One covered link with the hub's outcome, the booked one and the kind of their difference."""

    wg_id: UUID
    epoch: int
    tag: str
    task_id: UUID
    hub: Outcome
    booked: Outcome
    kind: str


def hub_outcome(state: str, merged_at: datetime | None, closed_at: datetime | None) -> Outcome:
    """The hub's outcome of a core pull request (module docstring, "The hub's outcome")."""
    if state == "merged":
        return ("merged", merged_at)
    if state == "closed":
        return ("closed", closed_at)
    return (None, None)


def _second(value: datetime | None) -> datetime | None:
    return None if value is None else value.replace(microsecond=0)


def kind_of(hub: Outcome, booked: Outcome) -> str:
    """The kind of the difference of the hub's outcome and the booked one (module docstring, "The kinds")."""
    booked_end = booked[0] if booked[0] in ENDED else None
    if hub[0] is None:
        return SAME if booked_end is None else BOOKED_ENDED
    if booked_end is None:
        return HUB_AHEAD
    if booked_end != hub[0]:
        return DIFFERS
    same_second = hub[1] is not None and _second(hub[1]) == _second(booked[1])
    return SAME if same_second else TIME


def compared(row: Sequence[Any]) -> Compared | None:
    """The comparison of one row of `_WINDOW`; None for a link that is not covered."""
    wg_id, epoch, tag, task_id, state, merged_at, closed_at, booked, booked_at = row
    if state is None:
        return None
    hub = hub_outcome(str(state), merged_at, closed_at)
    found: Outcome = (booked, booked_at)
    return Compared(wg_id, int(epoch), str(tag), task_id, hub, found, kind_of(hub, found))


def window(connection: Connection, cursor: tuple[UUID, int, str]) -> list[Any]:
    """The rows of `_WINDOW` after `cursor`, in the order of the primary key."""
    params = {"wg": cursor[0], "epoch": cursor[1], "tag": cursor[2], "page": PAGE}
    return list(connection.execute(_WINDOW, params).fetchall())


def record(connection: Connection, found: Sequence[Compared], now: datetime) -> None:
    """Keep the comparisons of a window (`_RECORD`); nothing without one."""
    if not found:
        return
    connection.execute(
        _RECORD,
        {
            "now": now,
            "wgs": [item.wg_id for item in found],
            "epochs": [item.epoch for item in found],
            "tags": [item.tag for item in found],
            "tasks": [item.task_id for item in found],
            "kinds": [item.kind for item in found],
            "hub_outcomes": [item.hub[0] for item in found],
            "hub_ats": [item.hub[1] for item in found],
            "booked_outcomes": [item.booked[0] for item in found],
            "booked_ats": [item.booked[1] for item in found],
        },
    )


def sweep(context: Any) -> dict[str, int]:
    """One pass of the job `contexts.pr_outcomes_compare` (module docstring): the count of each kind of the links it
    compared (logged when there were some); nothing while the switch is off."""
    if not context.config.features.enabled(PR_OUTCOMES_COMPARE):
        return {}
    now = context.clock()
    cursor = START
    counts: Counter[str] = Counter()
    for _ in range(MAX_PAGES):
        with transaction(context.pool) as connection:
            rows = window(connection, cursor)
            found = [item for item in map(compared, rows) if item is not None]
            record(connection, found, now)
        counts.update(item.kind for item in found)
        if len(rows) < PAGE:
            break
        last = rows[-1]
        cursor = (last[0], int(last[1]), str(last[2]))
    if counts:
        LOG.info("contexts.pr_outcomes_compare %s", " ".join(f"{kind}={counts[kind]}" for kind in KINDS))
    return {kind: counts[kind] for kind in KINDS if counts[kind]}
