"""When the hub led the pull requests of a workgroup, read from the rows it kept (ADR-1661 section 6 step 3).

Whether it leads is a setting of each workgroup, off without a row, which an admin changes at any moment
(`agent_hub.coordinator.hubleads`, since 2026-12-28); every decision reads it anew. Until then it was a switch of the
hub's image, the same for every workgroup and for all of a process. Nothing here asks what holds now: only kept rows say
what held at a time.

- **The setting**: each change has a row `workgroup.hub_leads` in the audit. The hub leads the workgroup from a row that
  switches it on until the next row, and never by its setting before the first one.
- **The switch**: some reasons of a wait only a hub that leads writes (`PROOFS`): the coordinator names them in no other
  case, and a test asks its machine for it. Such a row (`task.mode_driver`) of the default workgroup from before that
  one's first change of the setting proves that the process that wrote it had the switch on, and so led every
  workgroup, each until its own first change. A process that knows the setting writes none before that change, since the
  setting is off until then.

One hub process runs per database, and `hub.hub_start` has a row at the start and at the orderly stop of each
(`agent_hub.health.restarts`). Nobody leads while none runs, so each of those times counts for the processes alone:

- One with a stop led from its start to its stop: by the switch where one proof lies between them, by the setting
  without one. The one that still runs is this one; it knows the setting.
- One without a stop, which crashed, led between its first and its last proof alone: a process that ended before it
  recorded its start leaves no row, so nobody knows whose the time around them was.
- A proof counts from a pass of the coordinator after the start or the change on, so it is of no other process and of no
  older state.
- Two led times of two processes with at most a pass between them are one: nobody decided anything in between. A change
  of the setting always parts them.
- Any other led time begins a pass later, when the coordinator has named each wait anew; one shorter than a pass is
  none.

What no row proves counts as not led. Each statement reads at most a page of rows by an index, and a proof is looked for
in at most `PAGES` pages.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

from agent_hub.coordinator import hubleads, machine

from .parity_waits import EVER, PASS, Led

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
        machine.BASE_RED,
        machine.ROUNDS_PAUSE,
        machine.SESSION_ASKED,
        machine.REVIEW_WAITS_DEVICE,
        machine.REVIEW_REFUSED,
    }
)
"""The reasons only `machine.decide` of a hub that leads names (`machine._named`). Not among them: `work_running` and
`turn_open`, which the coordinator names in either case, `other_job`, which follows a stored job, `heavy_queue`, which
`coordinator.heavyqueue` names after the machine decided, and `quick_running`, which nothing names any more."""
STARTS_MOST = 1_000
"""The most starts and stops one statement reads; with more of them no time is proven."""
CHANGES_MOST = 1_000
"""The most changes of a workgroup's setting one statement reads, the newest ones; what was before them is unknown."""
ROWS = 1_000
"""The rows of the coordinators one statement reads."""
PAGES = 20
"""The most pages in which a proof of one process is looked for, from each end."""

CHANGES = (
    "SELECT a.at, (a.detail ->> 'enabled')::boolean FROM hub.audit a"
    f" WHERE a.org_id = %s AND a.wg_id = %s AND a.action = '{hubleads.AUDIT}' AND a.result = 'ok'"
    " ORDER BY a.seq DESC LIMIT %s"
)
"""The changes of a workgroup's setting, the newest first, by the index `audit_wg_action`, whose key begins with the
organization. The caller names it: a workgroup may have rows here and none in `hub.wg`."""
PROCESSES = (
    "SELECT s.kind, s.at FROM hub.hub_start s WHERE s.at >= coalesce((SELECT b.at FROM hub.hub_start b"
    " WHERE b.kind = 'start' AND b.at <= %s ORDER BY b.at DESC LIMIT 1), %s) ORDER BY s.at LIMIT %s"
)
"""The starts and stops from the newest start before a time on, by the index `hub_start_at`."""
POSITION = "SELECT a.seq FROM hub.audit a WHERE a.org_id = %s AND a.at <= %s ORDER BY a.at DESC LIMIT 1"
"""The position of the audit at a time, by the index `audit_org_at`."""
_PROOF = (
    "SELECT count(*), {far}(p.seq), min(p.at), max(p.at), {near}(p.at) FILTER (WHERE p.proof AND p.at >= %s"
    " AND p.at <= %s) FROM (SELECT r.seq, r.at, r.actor_kind = 'hub' AND r.reason = ANY(%s) AS proof"
    " FROM (SELECT a.seq, a.at, a.actor_kind, a.detail ->> 'reason' AS reason FROM hub.audit a"
    " WHERE a.org_id = %s AND a.wg_id = %s AND a.action = 'task.mode_driver' AND a.seq {beyond} %s"
    " ORDER BY a.seq {order} LIMIT %s) r) p"
)
NEWEST_PROOF = _PROOF.format(far="min", near="max", beyond="<", order="DESC")
OLDEST_PROOF = _PROOF.format(far="max", near="min", beyond=">", order="ASC")
"""A page of the coordinators' rows of the workgroup before (after) a position, by the index `audit_wg_action`: how
many, where it ends, its first and last time, and its newest (oldest) proof within a time."""
STATEMENTS = (CHANGES, PROCESSES, POSITION, NEWEST_PROOF, OLDEST_PROOF)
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
        params = (since, until, sorted(PROOFS), org_id, wg_id, position, ROWS)
        count, end, first, last, proof = connection.execute(statement, params).fetchone()
        if proof is not None:
            return cast(datetime, proof)
        if count < ROWS or (last < since if newest else first > until):
            return None
        position = int(end)
    return None


Window = tuple[datetime, datetime | None]
"""A time that may be led; None: until today."""


def _joined(found: Iterable[Window]) -> list[Window]:
    """The led times out of those of each process, in their order (module docstring)."""
    joined: list[Window] = []
    for since, until in found:
        before = joined[-1][1] if joined else None
        if before is not None and since - before <= PASS:
            joined[-1] = (joined[-1][0], until)
        else:
            joined.append((since + PASS, until))
    return [(since, until) for since, until in joined if until is None or until - since >= PASS]


def _until(windows: Iterable[Window], end: datetime | None) -> list[Window]:
    """The `windows` cut at `end`."""
    if end is None:
        return list(windows)
    cut = [(since, end if until is None else min(until, end)) for since, until in windows]
    return [(since, until) for since, until in cut if until - since >= PASS]


class Leading:
    """When the hub led the workgroups whose coordinators drive the pull requests of a repository, from `since` to
    `now`; `org_id` and `wg_id` are the repository's organization and its default workgroup, whose rows prove the switch
    (module docstring)."""

    def __init__(self, org_id: UUID, wg_id: UUID, since: datetime, now: datetime) -> None:
        self.default, self.since, self.now = (org_id, wg_id), since, now
        self._processes: list[tuple[str, datetime]] | None = None
        self._switched: list[Window] | None = None
        self._found: dict[UUID, Led] = {}

    def of(self, connection: Any, org_id: UUID, wg_id: UUID) -> Led:
        """The times the hub led the workgroup, as far as the kept rows prove it."""
        if wg_id not in self._found:
            self._found[wg_id] = self._led(connection, org_id, wg_id)
        return self._found[wg_id]

    def _led(self, connection: Any, org_id: UUID, wg_id: UUID) -> Led:
        first, windows = _windows(connection, org_id, wg_id)
        found = _until(self._switch(connection), first)
        for window in windows:
            found += _joined(self._times(connection, (org_id, wg_id), window, setting=True))
        return tuple(found)

    def _switch(self, connection: Any) -> list[Window]:
        """The times the switch was on, for every workgroup."""
        if self._switched is None:
            first, _ = _windows(connection, *self.default)
            times = self._times(connection, self.default, (EVER, first), setting=False)
            self._switched = _joined(times)
        return self._switched

    def _started(self, connection: Any) -> list[tuple[str, datetime]]:
        """The starts and stops of the hub's processes; none where there are more than a statement reads."""
        if self._processes is None:
            rows = connection.execute(PROCESSES, (self.since, self.since, STARTS_MOST + 1)).fetchall()
            self._processes = [] if len(rows) > STARTS_MOST else [(row[0], row[1]) for row in rows]
        return self._processes

    def _times(self, connection: Any, proving: tuple[UUID, UUID], window: Window, *, setting: bool) -> list[Window]:
        """What each process proves of `window`: by the rows of the workgroup `proving`, and by its start and stop
        alone where the `setting` was on for all of it."""
        rows, found = self._started(connection), list[Window]()
        for n, (kind, at) in enumerate(rows, 1):
            after = rows[n] if n < len(rows) else None
            begin, over = max(at, window[0]), self.now if after is None else after[1]
            end = over if window[1] is None else min(over, window[1])
            if kind != "start" or end <= begin + PASS:
                continue
            stopped = after is not None and after[0] == "stop"
            if setting and (stopped or after is None):
                found.append((begin, None if after is None and window[1] is None else end))
                continue
            newest = _proof(connection, *proving, begin + PASS, end, newest=True)
            if newest is not None:
                oldest = _proof(connection, *proving, begin + PASS, newest, newest=False) or newest
                found.append((begin, end) if stopped else (oldest, newest))
        return found


def _windows(connection: Any, org_id: UUID, wg_id: UUID) -> tuple[datetime | None, list[Window]]:
    """The first kept change of the workgroup's setting (None without one; `EVER` where not every one was read), and the
    times it was on."""
    rows = connection.execute(CHANGES, (org_id, wg_id, CHANGES_MOST + 1)).fetchall()
    changes = [(row[0], bool(row[1])) for row in rows[:CHANGES_MOST]][::-1]
    ends = [*(at for at, _ in changes[1:]), None]
    on = [(at, end) for (at, enabled), end in zip(changes, ends, strict=False) if enabled]
    return EVER if len(rows) > CHANGES_MOST else changes[0][0] if changes else None, on


def seconds(led: Led, since: datetime, until: datetime) -> int:
    """How many whole seconds of `[since, until)` are led."""
    parts = (min(end or until, until) - max(begin, since) for begin, end in led)
    return int(sum((part for part in parts if part > timedelta()), timedelta()).total_seconds())
