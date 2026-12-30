"""Event pull of a device (`GET /v1/device/pull`, 03-api.md section 6.1, 05-runner.md section 2.3).

The runner keeps one cursor per scope and pulls with `?cursor=<scope_id>:<seq>` (repeatable) `&kinds=a,b&limit=n`.
Every cursor must name a scope the device reads (`agent_hub.device.access`): the scope of an assigned workgroup
(`device:wg`) or the org scope of an org in which the device is assigned to a workgroup (`device:org`); any other scope,
known or not, is `404 not_found`. Without a cursor the pull covers every scope the device reads from the start.

What a scope returns:

- workgroup scope: every kind except the watched kinds (`agent_hub.events.watched`: the browser record is read only
  by browsers, ADR-085), `support.info` (ADR-096), `ci.check` (ADR-691), `task.fields` (ADR-455) and
  `milestone.profile` and `milestone.item` (ADR-1049);
- org scope: `org.profile`, `wg.profile`, `member.profile`, `device.profile`, the org-level whiteboard kinds and
  `settings.skills` (the skill sources the runner keeps for every session start, ADR-433 section 1).

`kinds` narrows this further (an unknown kind is `400 request_invalid`; a watched kind is never returned). The
answer holds at most `limit` events (default 200, max 1000) and, like a page of the events endpoint, at most
`agent_hub.events.read.PAGE_BYTES` of stored event bytes over all scopes (always at least one event; HOT-29); a
scope that left events behind ends the page. The page also ends once it read for `agent_hub.events.read.PAGE_SECONDS`
over all its scopes and holds an event (ADR-1191: a pull whose rows come from the disk answers with fewer events
instead of taking longer than its maximum). The scopes come in the order of the cursors (sorted by scope ID without
cursors), each ascending by `scope_seq`, as `{scope_id, scope_seq, received_at, event}`; `more` is true while further
matching events exist after the returned ones.

Events the device can never open are not returned (05-runner.md section 2.4): per scope only the events sealed with
an epoch of at least `held_epoch`, the lowest of

- the first epoch the device held by the hub's verified log, by the rule of the runner's `epoch_holders`
  (`agent_runner.crypto.log.verify`): the epoch of every log state in which the device could read the scope (also
  through an assignment that ended since) and every epoch the device created;
- the epochs of the keys of an invitation package the device accepted (`package_epochs`): the inviting client seals
  the keys of the org scope and of the invited workgroups at its log head, just before the `invite` entry
  (`agent_platform.devices.device_invite`), and the runner keeps every one of them that is not newer than the scope's
  epoch at its `accept` (`agent_runner.enroll.org.entitled_keys`) - also when the scope rotated in between, so that
  the device holds an epoch older than the first one of its `accept`;
- the lowest epoch of a wrap stored for the device (`hub.key_wrap`; older epochs may be wrapped on request,
  04-crypto.md section 4.2 W2), because the runner opens every event whose key it has; read for every scope of the
  device in one statement when the pull reads its first scope (`Wrapped`, ADR-1191), not once per scope.

The runner skips an event of an older epoch anyway (no key, not a holder: `key_missing`); an event it would open or
wait for (`key_waiting`) is at or above `held_epoch` and always returned. The one exception is `ANY_EPOCH_KINDS` of
the org scope, `settings.skills`: those come of every epoch, because a skill source the device cannot open must stop
the organization's session starts loudly instead of being missing (the runner keeps it as unreadable, ADR-433
section 1); they are few, and `first_older_seq` finds the first of them. The first such event after the cursor is
found by `agent_hub.events.read.first_seq`, so the first page after a skipped range costs one index probe per epoch
however many events of older epochs the scope holds, and the runner's cursor moves past them with that page.

Reads of a runner that begins a scope at its present position (ADR-538 section 6a): `heads=true` adds `heads`, the
present `scope_seq` of every requested scope (`hub.scope_head`, 0 without events), read in the same snapshot as the
page, so the events up to it and the head agree; `task` and `ref` narrow each scope to the events of one task (index
`event_task_kind (task_id, scope_id, kind, scope_seq)`) or with one `ref` (index `event_kind_ref (kind, ref)`), so the
runner fetches exactly the events a session start or a read names (a routed prompt, the `operation.params` of a child,
the `operation.result` of an operation, the chat of one task) without walking the scope. None of the three changes what
an event is returned for: the epochs, the kinds of the scope and the byte bound apply as above.

Nothing new (ADR-1191): most pulls of a device find no event after their cursors. `pull_page` therefore reads the
present `scope_seq` of every requested scope first, in one statement (`hub.scope_head`, the statement `heads=true`
answers from), and reads nothing further for a scope whose cursor is at or after its head: every stored event of a
scope has a `scope_seq` of at most its head (`agent_hub.events.store` raises the head in the transaction that stores
the event, and a restore verifies it), so such a scope has no event to return and is drained, exactly as its reads
would have found. A pull that finds nothing new in any scope so costs that one statement beyond the device's view,
however many scopes the device reads; a scope with events after its cursor is read as below.

`pull_page` also names the scopes of the request that are drained: no matching event is left after the returned ones.
A scope that left events behind is not drained. A scope after the one that ended the page is probed for one event: it
is drained when it has none left, and the first one that has an event ends the probing, so it and every scope after it
are not drained. For a pull with cursors and without `kinds` (an
older runner's; the present one always names its kinds, so nothing is recorded for it) the route
stores them with `record_drained` in `device_presence.inbox_drained` (in a transaction of its own, after the read).
The write stays, because the data stays (E-66), but the placement has no reader of it any more: the scheduler orders
the devices by their load score alone (ADR-819 section 4) and no longer prefers a drained device. A connect clears the
list (`agent_hub.stream.presence.connect`); a pull while the device's connection has ended records nothing (the
list says nothing after the device was away).
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.device.access import DeviceView, OrgView
from agent_hub.errors import HubError
from agent_hub.events import watched
from agent_hub.events.read import PAGE_BYTES, PAGE_SECONDS, EventPage, clock, first_older_seq, first_seq, read_events
from agent_hub.events.read import heads as read_heads
from agent_hub.events.store import served
from agent_hub.log.events import KIND_RULES
from agent_hub.log.state import ORG
from agent_hub.log.verify import VerifiedLog
from agent_hub.orgs.logs import LogCache

Connection = psycopg.Connection[Any]
HELD = LogCache(4096)
"""`log_held_epoch` per `(org, log head seq, log head hash, device, scope, scope_id)`: a head fixes the log."""
PAGE_DEFAULT = 200
PAGE_MAX = 1000
WG_KINDS = (
    frozenset(rule.kind for rule in KIND_RULES if rule.scope != ORG)
    - watched.KINDS
    - {"support.info", "ci.check", "task.fields", "milestone.profile", "milestone.item"}
)
"""Every workgroup kind but the watched ones, `support.info` (names for support persons only, ADR-096), `ci.check`
(the CI page of the web reads it; no device needs it, and a device of an older version knows no such kind, ADR-691),
`task.fields` (custom field values of captured tasks: sessions never need them, ADR-455) and `milestone.profile` and
`milestone.item` (the web and the hub read them, they are not delivered to devices, ADR-1049)."""
ORG_KINDS = frozenset(
    {
        "org.profile",
        "wg.profile",
        "member.profile",
        "device.profile",
        "whiteboard.entry",
        "whiteboard.edit",
        "whiteboard.delete",
        "settings.skills",
    }
)
KNOWN_KINDS = frozenset(rule.kind for rule in KIND_RULES)
ANY_EPOCH_KINDS = frozenset({"settings.skills"})
"""Org-scope kinds a device gets of every epoch, also one it can never open (module docstring)."""


@dataclass(frozen=True)
class Cursor:
    """A scope and the last `scope_seq` the device has."""

    scope_id: UUID
    after: int


def scope_cursors(view: DeviceView, cursors: Sequence[Cursor]) -> list[tuple[Cursor, str]]:
    """The cursors with their scope kind; every scope must be readable (`404 not_found`)."""
    if not cursors:
        scopes = sorted((scope_id, scope) for item in view.orgs for scope, scope_id in item.scopes())
        return [(Cursor(UUID(scope_id), 0), scope) for scope_id, scope in scopes]
    found: list[tuple[Cursor, str]] = []
    for cursor in cursors:
        readable = view.scope(cursor.scope_id)
        if readable is None:
            raise HubError("not_found")
        found.append((cursor, readable[0]))
    return found


def allowed_kinds(scope: str, kinds: Collection[str] | None) -> list[str]:
    """The kinds a scope returns to a device, narrowed by the request's `kinds`."""
    base = ORG_KINDS if scope == ORG else WG_KINDS
    return sorted(base if kinds is None else base & set(kinds))


def check_kinds(kinds: Collection[str] | None) -> None:
    """Every requested kind is a kind of the event matrix (04-crypto.md section 4.3) that this hub serves: a kind
    of a feature that is off here is refused exactly like a name that is no kind (ADR-906 section 11)."""
    if kinds is not None and not set(kinds) <= served(KNOWN_KINDS):
        raise HubError("request_invalid", detail={"pointers": ["/kinds"]})


def package_epochs(log: VerifiedLog, device: str, scope: str, scope_id: str) -> set[int]:
    """The epochs of the scope whose keys came in an invitation package the device accepted (module docstring): the
    epoch current just before each `invite` entry it accepted, for the org scope and the invited workgroups."""
    return {
        log.states[invite.seq - 1].epoch(scope, scope_id)
        for invite in log.state.invites.values()
        if invite.accepted_seq is not None
        and cast(dict[str, object], log.entries[invite.accepted_seq]["body"])["subject"] == device
        and (scope == ORG or scope_id in invite.wgs)
    }


def log_held_epoch(log: VerifiedLog, device: str, scope: str, scope_id: str) -> int:
    """The first epoch of the scope the device held by the log (module docstring: the epochs of
    `VerifiedLog.epoch_holders` that name the device and those of its invitation packages), cached per log head; 1
    when it held none."""
    key = (log.state.org, log.head.seq, log.head.hash, device, scope, scope_id)
    cached = HELD.get(key)
    if cached is not None:
        return cast(int, cached)
    found = {state.epoch(scope, scope_id) for state in log.states if state.can_read(device, scope, scope_id)}
    authors = log.state.epoch_authors.items()
    found |= {epoch for (s, i, epoch), by in authors if (s, i, by) == (scope, scope_id, device)}
    found |= package_epochs(log, device, scope, scope_id)
    held = max(min(found, default=1), 1)
    HELD.put(key, held)
    return held


WRAPPED = (
    "SELECT scope, scope_id, min(epoch) FROM hub.key_wrap WHERE recipient_id = %s AND scope_id = ANY(%s::uuid[])"
    " GROUP BY scope, scope_id"
)
"""The lowest epoch of a wrap stored for the device, per scope of the given IDs: only the index entries of those scopes,
without the table (index `key_wrap_recipient_scope`, hub migration 20261224163938_key_wrap_recipient_scope)."""


class Wrapped:
    """The lowest epoch of a wrap stored for the device per scope it reads (module docstring), read for every scope of
    the view in one statement (`WRAPPED`) the first time a scope asks, so a pull reads them once however many of its
    scopes it reads."""

    def __init__(self, connection: Connection, view: DeviceView) -> None:
        self._connection = connection
        self._view = view
        self._lowest: dict[tuple[str, str], int] | None = None

    def lowest(self, scope: str, scope_id: UUID | str) -> int | None:
        """The lowest wrapped epoch of the scope, None without a wrap for the device."""
        if self._lowest is None:
            ids = [found for item in self._view.orgs for _scope, found in item.scopes()]
            rows = self._connection.execute(WRAPPED, (self._view.device_id, ids)).fetchall() if ids else []
            self._lowest = {(str(row[0]), str(row[1])): int(row[2]) for row in rows}
        return self._lowest.get((scope, str(scope_id)))


def held_epoch(view: DeviceView, scope_id: UUID, wrapped: Wrapped) -> int:
    """`held_epoch` of a scope the device reads (module docstring): the log's first held epoch, lowered to the lowest
    epoch of a wrap stored for the device."""
    scope, org_id = cast(tuple[str, str], view.scope(scope_id))
    org = cast(OrgView, view.org(org_id))
    held = log_held_epoch(org.log, view.device_id, scope, str(scope_id))
    lowest = wrapped.lowest(scope, scope_id)
    return held if lowest is None else min(held, lowest)


def _read(
    connection: Connection,
    view: DeviceView,
    cursor: Cursor,
    *,
    scope: str,
    limit: int,
    kinds: list[str],
    max_bytes: int,
    until: float,
    wrapped: Wrapped,
    task: UUID | None = None,
    ref: str | None = None,
) -> EventPage:
    """The events of one scope for the device: from the first event of a held epoch on, and the org scope's
    `ANY_EPOCH_KINDS` of every epoch (module docstring); only those of `task` or with `ref` when given. The page's
    `head` is not read (`with_head`): the pull answers the heads of `heads=true` from one statement of its own."""
    after, min_epoch = cursor.after, held_epoch(view, cursor.scope_id, wrapped)
    any_epoch = sorted(ANY_EPOCH_KINDS.intersection(kinds)) if scope == ORG else []
    if min_epoch > 1:
        starts = [first_seq(connection, cursor.scope_id, after=after, min_epoch=min_epoch)]
        if any_epoch:
            starts.append(
                first_older_seq(connection, cursor.scope_id, after=after, below_epoch=min_epoch, kinds=any_epoch)
            )
        found = [start for start in starts if start is not None]
        if not found:
            return EventPage([], None, 0)
        after = max(after, min(found) - 1)
    return read_events(
        connection,
        cursor.scope_id,
        after=after,
        limit=limit,
        kinds=kinds,
        max_bytes=max_bytes,
        until=until,
        min_epoch=min_epoch,
        any_epoch_kinds=any_epoch,
        task=task,
        ref=ref,
        with_head=False,
    )


@dataclass(frozen=True)
class PullPage:
    """The pull answer and the scopes of the request it drained (module docstring)."""

    answer: dict[str, Any]
    drained: tuple[str, ...]


def pull_page(
    connection: Connection,
    view: DeviceView,
    cursors: Sequence[Cursor],
    *,
    kinds: Collection[str] | None = None,
    limit: int = PAGE_DEFAULT,
    task: UUID | None = None,
    ref: str | None = None,
    heads: bool = False,
) -> PullPage:
    """The pull answer and the drained scopes (module docstring)."""
    check_kinds(kinds)
    until = clock() + PAGE_SECONDS  # one time for the reads of every scope (module docstring)
    wrapped = Wrapped(connection, view)  # read once, when the first scope is read
    events: list[dict[str, Any]] = []
    drained: list[str] = []
    more = False
    size = 0
    scoped = scope_cursors(view, cursors)
    # one statement for the heads of every requested scope (module docstring, "Nothing new"): a scope whose cursor
    # reached its head has no event left and is read no further
    present = read_heads(connection, [cursor.scope_id for cursor, _scope in scoped]) if scoped else {}
    for cursor, scope in scoped:
        selected = allowed_kinds(scope, kinds)
        if not selected or cursor.after >= present[cursor.scope_id]:
            drained.append(str(cursor.scope_id))
            continue
        # a scope that left events behind (the count or the byte bound) ends the page, and so does the time of a page
        # that holds an event: later scopes are only probed
        remaining = 0 if more or (events and clock() >= until) else limit - len(events)
        page = _read(
            connection,
            view,
            cursor,
            scope=scope,
            limit=max(remaining, 1),
            kinds=selected,
            max_bytes=max(PAGE_BYTES - size, 0),
            until=until,
            wrapped=wrapped,
            task=task,
            ref=ref,
        )
        if remaining == 0:
            if page.events:
                more = True
                break
            drained.append(str(cursor.scope_id))
            continue
        events.extend({"scope_id": str(cursor.scope_id), **item} for item in page.events)
        size += page.size
        if page.next_after is None:
            drained.append(str(cursor.scope_id))
        more = more or page.next_after is not None
    answer: dict[str, Any] = {"events": events, "more": more}
    if heads:  # the heads read above, in the same snapshot as the page
        answer["heads"] = {str(scope_id): seq for scope_id, seq in present.items()}
    return PullPage(answer, tuple(drained))


def record_drained(connection: Connection, device_id: UUID | str, drained: Sequence[str]) -> None:
    """Store the drained scopes of the device's last pull (module docstring); no write when they are unchanged."""
    found = sorted(drained)
    connection.execute(
        "UPDATE hub.device_presence SET inbox_drained = %s::uuid[]"
        " WHERE device_id = %s AND disconnected_at IS NULL AND inbox_drained IS DISTINCT FROM %s::uuid[]",
        (found, device_id, found),
    )
