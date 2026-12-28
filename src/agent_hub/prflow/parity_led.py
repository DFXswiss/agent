"""When the hub led every pull request (`hub_leads_pulls`), read from the rows it kept (ADR-1661 section 6 step 3).

No row keeps the switch. It comes with the hub's image and one process reads it once, at its start, so it is the same
for all of a process; and one hub process runs per database. So two kinds of rows together say when the hub led:

- `hub.hub_start` has a row at the start and at the orderly stop of each process (`agent_hub.health.restarts`).
- Some reasons of a wait only a hub that leads writes (`PROOFS`): the coordinator names them in no other case, and a
  test asks its machine for it. One such row (`task.mode_driver`) proves that the process that wrote it led.

What they do not prove counts as not led:

- A process with a stop led from its start to its stop where one proof lies between them. One without a stop, which
  crashed, led between its first and its last proof alone: a process that ended before it recorded its start leaves no
  row, so nobody knows whose the time around them was. The one that still runs is this one, whose switch is known: it
  led from its first proof on.
- A proof counts from a pass of the coordinator after the start on, so it is of no other process and of no older state.
- Two led times with at most a pass between them are one: nobody decided anything in between.
- Any other led time begins a pass later, when the coordinator has named each wait anew; one shorter than a pass is
  none.

The rows are those of the default workgroup, whose coordinator drives the pull requests; a task of another one proves
nothing. Each statement reads at most a page of rows by an index, and a proof is looked for in at most `PAGES` pages.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

from agent_hub.coordinator import machine

from .parity_waits import PASS, Led

PROOFS = frozenset(
    {
        machine.FIX_RUNNING,
        machine.PERSON_ASKED,
        machine.PERSON_WAIT,
        machine.READY_PENDING,
        machine.MERGE_PENDING,
        machine.CHANGE_UNREAD,
        machine.CARRY_PENDING,
        machine.REVIEW2_UNREAD,
        machine.SILENT,
        machine.PERSON_MERGE,
        machine.EARLIER_OPEN,
    }
)
"""The reasons only `machine.decide` of a hub that leads names (`machine._named`). Not among them: `work_running` and
`turn_open`, which the coordinator names in either case, `other_job`, which follows a stored job, and `quick_running`,
which nothing names any more."""
STARTS_MOST = 1_000
"""The most starts and stops one statement reads; with more of them no time is proven."""
ROWS = 1_000
"""The rows of the coordinators one statement reads."""
PAGES = 20
"""The most pages in which a proof of one process is looked for, from each end."""

PROCESSES = (
    "SELECT s.kind, s.at FROM hub.hub_start s WHERE s.at >= coalesce((SELECT b.at FROM hub.hub_start b"
    " WHERE b.kind = 'start' AND b.at <= %s ORDER BY b.at DESC LIMIT 1), %s) ORDER BY s.at LIMIT %s"
)
"""The starts and stops from the newest start before a time on, by the index `hub_start_at`."""
POSITION = "SELECT a.seq FROM hub.audit a WHERE a.org_id = %s AND a.at <= %s ORDER BY a.at DESC LIMIT 1"
"""The position of the audit at a time, by the index `audit_org_at`."""
_PROOF = (
    "SELECT count(*), {far}(p.seq), min(p.at), max(p.at), {near}(p.at) FILTER (WHERE p.proof AND p.at >= %s"
    " AND p.at <= %s) FROM (SELECT a.seq, a.at, a.actor_kind = 'hub' AND a.detail ->> 'reason' = ANY(%s) AS proof"
    " FROM hub.audit a WHERE a.wg_id = %s AND a.action = 'task.mode_driver' AND a.seq {beyond} %s"
    " ORDER BY a.seq {order} LIMIT %s) p"
)
NEWEST_PROOF = _PROOF.format(far="min", near="max", beyond="<", order="DESC")
OLDEST_PROOF = _PROOF.format(far="max", near="min", beyond=">", order="ASC")
"""A page of the coordinators' rows of the workgroup before (after) a position, by the index `audit_wg_action`: how
many, where it ends, its first and last time, and its newest (oldest) proof within a time."""
STATEMENTS = (PROCESSES, POSITION, NEWEST_PROOF, OLDEST_PROOF)
"""Every statement of this module; `tests/platform/hub/prflow/test_parity_timing.py` times each."""


def _proof(
    connection: Any, org_id: UUID, wg_id: UUID, since: datetime, until: datetime, *, newest: bool
) -> datetime | None:
    """The newest proof in `[since, until]`, or the oldest one; None where none was found."""
    # a row has the time its pass began, so one of the time may stand a little behind the position of its end
    found = connection.execute(POSITION, (org_id, until + PASS if newest else since)).fetchone()
    if found is None and newest:
        return None
    position = 0 if found is None else int(found[0]) + newest
    statement = NEWEST_PROOF if newest else OLDEST_PROOF
    for _ in range(PAGES):
        params = (since, until, sorted(PROOFS), wg_id, position, ROWS)
        count, end, first, last, proof = connection.execute(statement, params).fetchone()
        if proof is not None:
            return cast(datetime, proof)
        if count < ROWS or (last < since if newest else first > until):
            return None
        position = int(end)
    return None


def _joined(found: Iterable[tuple[datetime, datetime | None]]) -> Led:
    """The led times out of those of each process, in their order (module docstring)."""
    joined: list[tuple[datetime, datetime | None]] = []
    for since, until in found:
        before = joined[-1][1] if joined else None
        if before is not None and since - before <= PASS:
            joined[-1] = (joined[-1][0], until)
        else:
            joined.append((since + PASS, until))
    return tuple((since, until) for since, until in joined if until is None or until - since >= PASS)


def led(connection: Any, org_id: UUID, wg_id: UUID, since: datetime, now: datetime, *, leads: bool) -> Led:
    """The times from `since` to `now` in which the hub led, as far as the kept rows prove it (module docstring);
    `leads`: this process does, at `now`."""
    rows = connection.execute(PROCESSES, (since, since, STARTS_MOST + 1)).fetchall()
    if len(rows) > STARTS_MOST:
        return ()
    found: list[tuple[datetime, datetime | None]] = []
    for n, (kind, at) in enumerate(rows, 1):
        after = rows[n] if n < len(rows) else None
        begin, end = at + PASS, now if after is None else after[1]
        if kind != "start" or end <= begin:
            continue
        newest = _proof(connection, org_id, wg_id, begin, end, newest=True)
        if newest is None:
            continue
        if after is not None and after[0] == "stop":
            found.append((at, end))
            continue
        oldest = _proof(connection, org_id, wg_id, begin, newest, newest=False) or newest
        found.append((oldest, None if after is None and leads else newest))
    return _joined(found)


def seconds(led: Led, since: datetime, until: datetime) -> int:
    """How many whole seconds of `[since, until)` are led."""
    parts = (min(end or until, until) - max(begin, since) for begin, end in led)
    return int(sum((part for part in parts if part > timedelta()), timedelta()).total_seconds())
