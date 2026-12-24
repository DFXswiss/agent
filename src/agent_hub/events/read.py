"""Reading the events of one scope (03-api.md sections 1 and 4.4, 02-data-model.md section 3).

`scope_of` tells whether an ID is an org scope (`hub.org`) or a workgroup scope (`hub.wg`); the routes check the right
on it (browsers, `agent_hub.events.routes`; devices, HUB-08). `read_events` returns the stored events of one scope
in ascending `scope_seq` after a cursor, with the optional filters `kinds`, `task`, `session` and `ref`:

- a watched kind (`agent_hub.events.watched`: `browser.action`) is returned only when `kinds` lists it (ADR-085: the
  browser record is read on demand);
- `limit` events at most, at most `max_bytes` (default `PAGE_BYTES`) of stored event bytes (header text, `ct` and
  `sig`) and no further segment (below) once `PAGE_SECONDS` have passed - but always the first matching event -, so
  the call stays within 100 ms (ADR-1191) and an answer well below the 8 MiB the signed clients accept, however large
  the events are (HOT-29) and wherever they lie; `next_after` is the `scope_seq` of the last returned event when
  further matching events exist, else None, so a page that ends early loses nothing: the reader goes on behind it;
  a page that ended before `limit` events although more exist says so with `short`: true (else the field is absent);
  `head` is the scope's current `scope_seq` (0 while it has no event, and 0 for a caller that asks for no head,
  `with_head`);
- newest first (`before`, KOR-44; instead of `after`): the `limit` matching events below `before` in descending
  `scope_seq`, and `next_before` the smallest returned `scope_seq` when older matching events exist, else None (a
  long record such as a browser's is read page by page from its end);
- `min_epoch` (the device pull, `agent_hub.device.pull`): only events sealed with that epoch or a later one, and the
  events of `any_epoch_kinds` of every epoch. `first_seq` finds the first of the held epochs after a cursor through
  `event_scope_epoch (scope_id, epoch, scope_seq)` (migration 0063_device_pull_epochs, one probe per epoch), and
  `first_older_seq` the first older one of `any_epoch_kinds` through `event_kind_ref (kind, ref)`, so a pull that
  starts at the smaller of the two never walks the other events of older epochs.

Segments (ADR-1191): a page is read in statements of at most `SEGMENT_EVENTS` events and about `SEGMENT_BYTES` each
(`_segment`), so no statement reads more than a bounded number of rows, also when none of them is in memory. Before,
one statement read the whole page: up to 1001 events that lie all over the table (the titles of a workgroup), and the
rows of other kinds between them.

A segment first finds the positions of its events (`_Finder`), then reads exactly those rows:

- By kind (`_by_kind`): per kind the next positions through an index that holds the kind before the position, so it
  reads no event of another kind however rare the kind is: `event_scope_kind (scope_id, kind, scope_seq)` and
  `event_task_kind (task_id, scope_id, kind, scope_seq)` (both with the epoch, migration
  20261224191918_event_kind_order), `event_session_kind (session_id, kind, scope_seq)` and, for the few events of a
  `ref`, `event_kind_ref (kind, ref)`. The first three answer from their entries alone and in order. That is what keeps
  the plan: a search that also needs the table is planned by how many events a scope, a task or a session has on
  average, and for a long one PostgreSQL then read and sorted all of them before the first (1,344 ms for one task of
  97,000 events).
- In a window (`_in_window`), for a read of a scope that names no kinds or all of `MASS_KINDS` (the device pull): the
  next `WINDOW` positions of the scope by its primary key. The positions of a scope have no gaps, so whatever the
  plan, no more rows than those are read, and they lie side by side; asking for each of some 60 kinds would read a page
  of the index for each. A window without a matching event ends this way of reading: the rest of the page is found by
  kind, and at once, so a page is empty only when no event is left (but for a session's events of another scope or
  task).

The byte bound is a running sum over the segment (from the stored `size` of `ct` and the length of the header text, so
no `ct` is loaded for the sum): only the events that begin within the bound leave the database, and always the first.

Every event is returned exactly as stored: the canonical header text, `ct` and `sig` (b64u), with the hub's
`scope_seq` and `received_at`. The hub never decrypts; readers verify (04-crypto.md section 5.12).
"""

from __future__ import annotations

import json
import time
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.events import watched
from agent_hub.log.events import KIND_RULES

Connection = psycopg.Connection[Any]
clock = time.monotonic
PAGE_DEFAULT = 200
PAGE_MAX = 1000
PAGE_BYTES = 1024 * 1024
"""Stored event bytes of one page at most (beyond its first event): as JSON (`ct` and `sig` in b64u, about 4/3) an
answer stays below 1.5 MiB, which the hub reads, builds and sends well within 100 ms (ADR-1191 section 5)."""
PAGE_SECONDS = 0.03
"""How long a page reads on: after the segment that passes it the page ends, and the next page goes on behind it. A
page from memory never gets there; one whose rows come from the disk ends after fewer events instead of taking longer
than the 100 ms of its call (ADR-1191 section 4: a smaller page)."""
SEGMENT_EVENTS = 50
SEGMENT_BYTES = 256 * 1024
"""The events and the stored event bytes one statement reads at most (beyond the segment's first event)."""
WINDOW = 4 * SEGMENT_EVENTS
"""The positions one statement looks through when it reads a scope in a window (module docstring, "Segments")."""
KINDS = frozenset(rule.kind for rule in KIND_RULES)
"""What a read without `kinds` looks for, less the watched ones. Stored events of a removed kind
(`subscription.address`, ADR-1892 section 6c) are not served: no client reads them, and a read that names such a kind is
refused."""
MASS_KINDS = frozenset({"session.tool", "session.hook", "session.file", "session.output", "workvm.run"})
"""The kinds that make up nearly all stored events: a read that names all of them passes few others in a window."""
_SIZE = "size + octet_length(header_text) + 64"
"""The stored bytes of one event: `size` is the length of `ct` (kept at insert), `sig` has 64 bytes."""


@dataclass(frozen=True)
class Scope:
    """An event scope: `org` (the org itself) or `wg` (a workgroup of `org_id`)."""

    scope: str
    scope_id: UUID
    org_id: UUID


@dataclass(frozen=True)
class EventPage:
    """One page of `read_events`."""

    events: list[dict[str, Any]]
    next_after: int | None
    head: int
    next_before: int | None = None
    backwards: bool = False
    short: bool = False
    """The page ended before its `limit` although further matching events exist (its bytes or its time)."""
    size: int = 0
    """The stored bytes of the page's events (counted against `max_bytes`; not part of the answer)."""

    def to_json(self) -> dict[str, Any]:
        body: dict[str, Any] = {"events": self.events, "next_after": self.next_after, "head": self.head}
        if self.backwards:
            body["next_before"] = self.next_before
        if self.short:
            body["short"] = True
        return body


def scope_of(connection: Connection, scope_id: UUID) -> Scope | None:
    """The scope with this ID, None if it is neither an org nor a workgroup."""
    if connection.execute("SELECT 1 FROM hub.org WHERE id = %s", (scope_id,)).fetchone() is not None:
        return Scope("org", scope_id, scope_id)
    row = connection.execute("SELECT org_id FROM hub.wg WHERE id = %s", (scope_id,)).fetchone()
    return None if row is None else Scope("wg", scope_id, row[0])


def head(connection: Connection, scope_id: UUID) -> int:
    """The current `scope_seq` of a scope (0 without events)."""
    row = connection.execute("SELECT seq FROM hub.scope_head WHERE scope_id = %s", (scope_id,)).fetchone()
    return 0 if row is None else int(row[0])


def heads(connection: Connection, scope_ids: Sequence[UUID]) -> dict[UUID, int]:
    """The current `scope_seq` of each scope of `scope_ids` (0 without events), in one statement (`head` of many)."""
    rows = connection.execute(
        "SELECT scope_id, seq FROM hub.scope_head WHERE scope_id = ANY(%s)", (list(scope_ids),)
    ).fetchall()
    found = {row[0]: int(row[1]) for row in rows}
    return {scope_id: found.get(scope_id, 0) for scope_id in scope_ids}


def stored_json(row: tuple[Any, ...]) -> dict[str, Any]:
    """`{scope_seq, received_at, event}` of a row `(scope_seq, received_at, header_text, ct, sig)`."""
    scope_seq, received_at, header_text, ct, sig = row
    event = {"header": json.loads(header_text), "ct": b64u_encode(bytes(ct)), "sig": b64u_encode(bytes(sig))}
    return {"scope_seq": int(scope_seq), "received_at": format_time(received_at), "event": event}


def read_events(
    connection: Connection,
    scope_id: UUID,
    *,
    after: int = 0,
    limit: int = PAGE_DEFAULT,
    kinds: Collection[str] | None = None,
    task: UUID | None = None,
    session: UUID | None = None,
    ref: str | None = None,
    before: int | None = None,
    max_bytes: int | None = None,
    min_epoch: int = 1,
    any_epoch_kinds: Collection[str] = (),
    with_head: bool = True,
    until: float | None = None,
) -> EventPage:
    """The events of the scope after `after`, or newest first below `before`, at most `max_bytes` (default
    `PAGE_BYTES`) of them beyond the first, sealed with an epoch of at least `min_epoch` or of `any_epoch_kinds`
    (module docstring). Without `with_head` the scope's head is not read and `head` is 0: for a caller that answers
    no `head` (the device pull, `agent_hub.device.pull`), which so saves a statement per scope. `until` is the time of
    `clock` at which the page begins no further segment (default: `PAGE_SECONDS` from now)."""
    max_bytes = PAGE_BYTES if max_bytes is None else max_bytes
    until = clock() + PAGE_SECONDS if until is None else until
    backwards = before is not None
    search = _Search(scope_id, kinds, task, session, ref, min_epoch, any_epoch_kinds, backwards)
    window = search.dense()
    # newest first the window lies below the head, whatever `before` names above it
    present = head(connection, scope_id) if with_head or (window and backwards) else 0
    find = _in_window(search) if window else _by_kind(search)
    taken: list[tuple[Any, ...]] = []
    used, more = 0, True
    position = after if before is None else min(before, present + 1) if window else before
    due = True  # whatever the time: a page without an event must mean that none is left (the device pull relies on it)
    while more and len(taken) < limit and (due or (used < max_bytes and clock() < until)):
        rows = _segment(
            connection,
            find,
            position,
            count=limit - len(taken),
            max_bytes=min(max_bytes - used, SEGMENT_BYTES),
        )
        more = False
        for row in rows:
            seq, size, followed = row[0], row[5], row[6]
            if size is not None:  # else a position without a matching event (`_segment`): passed over
                if taken and used + size > max_bytes:
                    more = True
                    break
                taken.append(row[:5])
                used += size
            more, position = followed, seq
        else:
            due = window and not taken
            if due:
                window, find = False, _by_kind(search)
            continue
        break
    page = [stored_json(row) for row in taken]
    last = position if more else None
    short = more and len(page) < limit
    if before is not None:
        return EventPage(page, None, present, next_before=last, backwards=True, short=short, size=used)
    return EventPage(page, last, present, short=short, size=used)


def first_seq(connection: Connection, scope_id: UUID, *, after: int, min_epoch: int) -> int | None:
    """The smallest `scope_seq` above `after` of an event of the scope sealed with an epoch of at least `min_epoch`,
    None when there is none: one probe of `event_scope_epoch (scope_id, epoch, scope_seq)` (migration
    0063_device_pull_epochs) per epoch from `min_epoch` up to the scope's highest stored epoch, so the events of older
    epochs are never walked."""
    row = connection.execute(
        "SELECT min(f.scope_seq) FROM generate_series(%s::integer,"
        " (SELECT max(epoch) FROM hub.event WHERE scope_id = %s)) AS e(epoch) CROSS JOIN LATERAL"
        " (SELECT scope_seq FROM hub.event WHERE scope_id = %s AND epoch = e.epoch AND scope_seq > %s"
        " ORDER BY scope_seq LIMIT 1) AS f",
        (min_epoch, scope_id, scope_id, after),
    ).fetchone()
    return None if row is None or row[0] is None else int(row[0])


def first_older_seq(
    connection: Connection, scope_id: UUID, *, after: int, below_epoch: int, kinds: Collection[str]
) -> int | None:
    """The smallest `scope_seq` above `after` of an event of `kinds` sealed with an epoch below `below_epoch`, None
    when there is none: `event_kind_ref (kind, ref)` yields the few events of those kinds (module docstring)."""
    row = connection.execute(
        "SELECT min(scope_seq) FROM hub.event WHERE kind = ANY(%s) AND scope_id = %s AND scope_seq > %s AND epoch < %s",
        (sorted(kinds), scope_id, after, below_epoch),
    ).fetchone()
    return None if row is None or row[0] is None else int(row[0])


@dataclass(frozen=True)
class _Search:
    """What a read looks for (`read_events`)."""

    scope_id: UUID
    kinds: Collection[str] | None
    task: UUID | None
    session: UUID | None
    ref: str | None
    min_epoch: int
    any_epoch_kinds: Collection[str]
    backwards: bool

    def dense(self) -> bool:
        """Whether nearly every event of the scope matches: such a read goes through windows."""
        named = self.task is not None or self.session is not None or self.ref is not None
        return not named and (self.kinds is None or set(self.kinds) >= MASS_KINDS)

    def params(self) -> dict[str, Any]:
        """The parameters of a finder; `_segment` adds the position it goes on from (`at`) and its bounds."""
        return {
            "scope": self.scope_id,
            "kinds": sorted(KINDS - watched.KINDS if self.kinds is None else set(self.kinds)),
            "task": self.task,
            "session": self.session,
            "ref": self.ref,
            "min_epoch": self.min_epoch,
            "any_epoch_kinds": sorted(self.any_epoch_kinds),
        }

    def epochs(self) -> list[str]:
        """The condition of the epoch, none when every epoch matches (each is at least 1, `hub.event` CHECK). `+ 0`: a
        filter, not a range of `event_scope_epoch`; that index would read every later event of the held epochs and sort
        them, while the filter passes almost every row after `first_seq` (module docstring)."""
        if self.min_epoch <= 1:
            return []
        if self.any_epoch_kinds:
            return ["(epoch + 0 >= %(min_epoch)s OR kind = ANY(%(any_epoch_kinds)s))"]
        return ["epoch + 0 >= %(min_epoch)s"]


@dataclass(frozen=True)
class _Finder:
    """How a segment finds the positions of its events: a statement that yields at most `SEGMENT_EVENTS + 1` of them in
    the page's `order` behind the position `at`, and what the event of a found position must have as well (`joined`)."""

    sql: str
    params: dict[str, Any]
    order: str
    joined: str


def _finder(search: _Search, sql: str, joined: list[str]) -> _Finder:
    order = "scope_seq DESC" if search.backwards else "scope_seq"
    return _Finder(sql, search.params(), order, "".join(f" AND {clause}" for clause in joined))


def _by_kind(search: _Search) -> _Finder:
    """The next positions of each kind, each through the index of its kind (module docstring, "Segments")."""
    joined: list[str] = []
    if search.ref is not None:
        # only the `ref` is a condition of the index (`IS NOT DISTINCT FROM` is none): no plan walks the events of a
        # scope, a task or a session in search of it
        clauses = ["ref = %(ref)s", "scope_id IS NOT DISTINCT FROM %(scope)s"]
        if search.task is not None:
            clauses.append("task_id IS NOT DISTINCT FROM %(task)s")
        if search.session is not None:
            clauses.append("session_id IS NOT DISTINCT FROM %(session)s")
    elif search.session is not None:
        # `event_session_kind` holds neither the scope nor the task: the event of each position is checked for them
        clauses = ["session_id = %(session)s"]
        joined = ["e.session_id = %(session)s"]
        if search.task is not None:
            joined.append("e.task_id = %(task)s")
    elif search.task is not None:
        clauses = ["task_id = %(task)s", "scope_id = %(scope)s"]
    else:
        clauses = ["scope_id = %(scope)s"]
    clauses += [*search.epochs(), "scope_seq < %(at)s" if search.backwards else "scope_seq > %(at)s"]
    order = "scope_seq DESC" if search.backwards else "scope_seq"
    sql = (
        "SELECT DISTINCT of_kind.scope_seq FROM unnest(%(kinds)s::text[]) AS wanted(kind) CROSS JOIN LATERAL ("
        f"SELECT scope_seq FROM hub.event WHERE kind = wanted.kind AND {' AND '.join(clauses)}"
        f" ORDER BY {order} LIMIT {SEGMENT_EVENTS + 1}) AS of_kind ORDER BY of_kind.{order} LIMIT {SEGMENT_EVENTS + 1}"
    )
    return _finder(search, sql, joined)


def _in_window(search: _Search) -> _Finder:
    """The matching positions among the next `WINDOW` of the scope, and the last of the window while the scope goes on
    behind it: where the next statement begins, passed over by `_segment` when its event does not match."""
    own = ["kind = ANY(%(kinds)s)", *search.epochs()]
    if search.backwards:
        order, end = "scope_seq DESC", f"%(at)s::bigint - {WINDOW}"
        inside, further = f"scope_seq < %(at)s AND scope_seq >= {end}", f"{end} > 1"
    else:
        order, end = "scope_seq", f"%(at)s::bigint + {WINDOW}"
        inside = f"scope_seq > %(at)s AND scope_seq <= {end}"
        further = f"{end} < (SELECT seq FROM hub.scope_head WHERE scope_id = %(scope)s)"
    sql = (
        f"(SELECT scope_seq FROM hub.event WHERE scope_id = %(scope)s AND {inside} AND {' AND '.join(own)}"
        f" ORDER BY {order} LIMIT {SEGMENT_EVENTS + 1}) UNION SELECT {end} WHERE {further}"
        f" ORDER BY {order} LIMIT {SEGMENT_EVENTS + 1}"
    )
    return _finder(search, sql, own)


def _segment(
    connection: Connection, find: _Finder, position: int, *, count: int, max_bytes: int
) -> list[tuple[Any, ...]]:
    """The next rows `(scope_seq, received_at, header_text, ct, sig, bytes, followed)` of a page beyond `position`: at
    most `count` and `SEGMENT_EVENTS` of them, those that begin within `max_bytes` and always the first; `followed`
    tells whether a further position was found behind the row. A position whose event does not match (the end of a
    window, a session named in two scopes) comes with NULL as `bytes`: the page passes it by and loses nothing."""
    order = f"found.{find.order}"
    return connection.execute(
        "SELECT scope_seq, received_at, header_text, ct, sig, bytes, followed FROM ("
        f"SELECT found.scope_seq, received_at, header_text, ct, sig, {_SIZE} AS bytes,"
        f" sum({_SIZE}) OVER (ORDER BY {order} ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS before,"
        " row_number() OVER w AS n, lead(found.scope_seq) OVER w IS NOT NULL AS followed"
        f" FROM ({find.sql}) AS found LEFT JOIN hub.event e"
        f" ON e.scope_id = %(scope)s AND e.scope_seq = found.scope_seq{find.joined} WINDOW w AS (ORDER BY {order})"
        f") AS candidate WHERE coalesce(before, 0) <= %(max_bytes)s AND n <= %(count)s ORDER BY {find.order}",
        {**find.params, "at": position, "max_bytes": max_bytes, "count": min(count, SEGMENT_EVENTS)},
    ).fetchall()
