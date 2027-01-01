"""The job `measuring.waits` (ADR-2852, "The renewal between the nights"): it stores the rows of develop that need a
person as the pages show them (`hub.measuring_setting.given_up`), so that a request only reads them (E-101). Which rows
these are says `agent_hub.measuring.renewal.waiting`.

- An event wakes it after its commit (`agent_hub.measuring.told`), and the pass derives the rows of that organization
  alone. Every `SWEEP_SECONDS` a pass derives those of every organization with a setting, because rows enter the lead
  time without any event (E-105). This holds in every environment.
- **Locks.** One transaction per organization holds the lock of its derivation, which no other code takes, reads, and
  writes the one row of the setting last. So a request or an event never waits for a derivation, and holds nothing the
  job waits for while it waits itself. Of two hubs at once the later one sees what the first one stored. What an event
  changes meanwhile wakes the next pass.
- An unchanged answer writes nothing but the time of a sweep. A changed one sends the open pages one frame.
- **The sweep is a net**: what it stores although an event should have brought it, it logs as a defect of that event's
  path. It compares with what the same data gave when this process last looked (`Look`), so the passing of time is none.
  The first look of a process logs nothing, as the events before it were lost with the last one. An event may still be
  on its way: a find is dropped when the organization is announced within `QUEUED`.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from datetime import datetime, timedelta
from typing import Any, NamedTuple
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.db.pool import transaction
from agent_hub.measuring import plan, renewal, rules, store, told
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.measuring")
SWEEP_SECONDS = 300.0
"""The lead time of a renewal is hours, so a row that enters it may be shown a few minutes later."""
QUEUED = timedelta(seconds=10)
"""How long an event may follow its commit before the sweep's find counts as missed."""
_ORGS = "SELECT org_id FROM hub.measuring_setting ORDER BY org_id"
_RESTS = (
    "SELECT EXISTS (SELECT FROM hub.measuring_run WHERE repo_id = %(repo)s AND number = %(number)s)"
    " OR EXISTS (SELECT FROM hub.entry_repair WHERE repo_id = %(repo)s AND number = %(number)s)"
)
"""Whether a pull request is one of a measuring run or the named repair of a row."""
_NAMED = (
    "SELECT EXISTS (SELECT FROM hub.measuring_setting WHERE org_id = %s AND jsonb_path_exists(given_up,"
    " '$.rows[*].reason ? (@ == $one || @ == $other)',"
    " jsonb_build_object('one', %s::text, 'other', %s::text)))"
)
"""Whether a stored row has one of two reasons."""


class Look(NamedTuple):
    """When this process last derived the rows of an organization, and the repositories with due rows whose lists the
    hub did not hold then."""

    at: datetime
    unheld: frozenset[UUID]


class Kept(NamedTuple):
    """What a derivation gave: whether other rows are stored, how many of them no event brought, and the look."""

    changed: bool
    missed: int
    look: Look


def _named(rows: Sequence[Any]) -> dict[tuple[Any, ...], Any]:
    return {(row["repo"], row["alias"], row["list"], row["entry"]): row for row in rows}


def _missed(kept: Sequence[Any], rows: Sequence[Any], earlier: Sequence[Any], unread: Collection[Any]) -> int:
    """How many rows changed since they were stored for another reason than the time: what is known now already gave
    another answer when the hub last looked (`earlier`) than the one stored, however long ago that was. A row that waits
    for the lists of one of the repositories `unread`, which the hub still held then, is none of them: the push that
    took them away brings no event, as the hub reads them again at once. Nor is one whose VM is not there: that begins
    with the time alone (`renewal.PATIENT`), also when a device gave the VM back."""
    before, after, then = _named(kept), _named(rows), _named(earlier)
    begun = {
        row
        for row, said in after.items()
        if said["reason"] == rules.NOT_PLACED or (said["reason"] == plan.LISTS_NOT_READ and row[:2] in unread)
    }
    changed = [row for row in (before.keys() | after.keys()) - begun if before.get(row) != after.get(row)]
    return sum(then.get(row) != before.get(row) for row in changed)


def keep(connection: store.Connection, org_id: UUID, now: datetime, last: Look | None, *, sweep: bool) -> Kept | None:
    """Derive and store the rows of one organization (module docstring); None without a setting. Only a `sweep` with the
    look before it (`last`) counts what no event brought."""
    store.lock(connection, org_id)  # the key space of the measuring runs; the ID of an organization is no repository's
    held = connection.execute(
        "SELECT renew_hours, given_up, given_up_at FROM hub.measuring_setting WHERE org_id = %s", (org_id,)
    ).fetchone()
    if held is None:
        return None
    lead, kept, looked = timedelta(hours=held[0]), held[1], held[2]
    unheld: dict[UUID, tuple[str | None, str | None]] = {}
    rows = renewal.waiting(connection, org_id, lead, now, unheld=unheld)
    look = Look(now, frozenset(unheld))
    answer = {"total": len(rows), "rows": rows}
    if answer == kept:
        if sweep:
            connection.execute("UPDATE hub.measuring_setting SET given_up_at = %s WHERE org_id = %s", (now, org_id))
        return Kept(changed=False, missed=0, look=look)
    missed = 0
    if sweep and last is not None and kept is not None:
        at = last.at if looked is None else max(last.at, looked)  # another hub may have looked since
        unread = {name for repo, name in unheld.items() if repo not in last.unheld}
        missed = _missed(kept["rows"], rows, renewal.waiting(connection, org_id, lead, at), unread)
    connection.execute(  # last: a request that writes the setting waits for no derivation
        "UPDATE hub.measuring_setting SET given_up = %s, given_up_at = %s WHERE org_id = %s",
        (Jsonb(answer), now, org_id),
    )
    return Kept(changed=bool(kept or rows), missed=missed, look=look)  # no rows and none stored yet look alike


def _counts(connection: store.Connection, event: told.Event) -> bool:
    """Whether the rows of its organization may be others by this event (`told.Event`)."""
    if event.number is not None:
        found = connection.execute(_RESTS, {"repo": event.repo_id, "number": event.number}).fetchone()
    elif event.unread:
        found = connection.execute(_NAMED, (event.org_id, plan.LISTS_NOT_READ, plan.LISTS_REFUSED)).fetchone()
    elif event.vm:
        found = connection.execute(_NAMED, (event.org_id, rules.NOT_PLACED, rules.NOT_PLACED)).fetchone()
    else:
        return True
    assert found is not None
    return bool(found[0])


class Passes:
    """The passes of the hub process, with what it remembers between them."""

    def __init__(self) -> None:
        self.swept_at: datetime | None = None
        self.looks: dict[UUID, Look] = {}
        self.finds: dict[UUID, tuple[int, datetime]] = {}

    def run(self, context: Any) -> int:
        """One pass (module docstring); the number of organizations whose rows it derived."""
        events = told.TOLD.take()
        now = context.clock()
        sweep = self.swept_at is None or now - self.swept_at >= timedelta(seconds=SWEEP_SECONDS)
        try:
            with transaction(context.pool) as connection:
                whole = sweep or any(event.org_id is None for event in events)
                every = {row[0] for row in connection.execute(_ORGS).fetchall()} if whole else set()
                told_of = {event.org_id for event in events if event.org_id and _counts(connection, event)}
        except Exception:
            told.TOLD.tell(events)  # the next pass takes them
            raise
        if sweep:
            self.swept_at = now
        # a sweep may have stored what a VM changed before its event came, which then finds no such row any more
        self._report(told_of | {event.org_id for event in events if event.org_id and event.vm}, now)
        for org_id in sorted(every | told_of):
            self._derive(context, org_id, sweep=sweep, announced=org_id in told_of)
        return len(every | told_of)

    def _derive(self, context: Any, org_id: UUID, *, sweep: bool, announced: bool) -> None:
        now = context.clock()
        try:
            with transaction(context.pool) as connection:
                kept = keep(connection, org_id, now, self.looks.get(org_id), sweep=sweep)
        except Exception:  # the other organizations have theirs, and the next sweep stores these
            LOG.exception("measuring.waits organization=%s: the rows that wait are not stored", org_id)
            return
        if kept is None:
            return
        self.looks[org_id] = kept.look
        if kept.missed and not announced:
            self.finds[org_id] = kept.missed, now
        if kept.changed:
            effects = Effects()
            told.shown(effects, org_id)
            effects.flush()

    def _report(self, announced: Collection[UUID], now: datetime) -> None:
        """Log what a sweep stored and no event announced since; an announcement in time clears its organization."""
        for org_id, (rows, at) in list(self.finds.items()):
            if now - at > QUEUED:
                LOG.warning("measuring.waits organization=%s: no event brought %d of the rows that wait", org_id, rows)
            elif org_id not in announced:
                continue
            del self.finds[org_id]


PASSES = Passes()


def moved(context: Any, job: UUID) -> None:
    """The VM of a job is there, ended or was lost, and that is committed (`agent_hub.measuring.signals`): the next pass
    takes the rows off the page that waited for it."""
    with transaction(context.pool) as connection:
        found = connection.execute("SELECT org_id FROM hub.measuring_job WHERE id = %s", (job,)).fetchone()
    if found is not None:
        told.announce([told.Event(found[0], vm=True)])


def run_job(context: Any) -> int:
    return PASSES.run(context)
