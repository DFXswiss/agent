"""The audit view of an org and the chain verification (03-api.md section 4.11, 06-web.md section 9.2).

**List.** `GET /v1/orgs/{org}/audit` returns the audit rows of the org (`org_id` = the org), newest first (`seq DESC`),
at most `limit` (default 50, max 200) with the opaque cursor `next_before` (b64u of the canonical `{"seq": n}`, or of
the packed form of a search of a member's many workgroups, `encode_place`). An
admin sees every row of the org; a member only the rows of workgroups the member reads (`wg_access`) and the member's
own actions (`actor_id` = the member); a non-member gets `404 not_found`. No list answers the one spread row of a move
of the hub-internal rank (`HIDDEN`). Filters (all optional, combined with AND):
`action` (the action itself or a dotted group, e.g. `operation` matches `operation.accepted`), `actor` (a principal
or the session of a main agent or subagent), `task`, `session`, `wg`, `on_behalf_of` (the person an agent acted for,
ADR-095 section 4), `target` (the row's `target_id`, printable ASCII up to 128 characters; ADR-1660, owner decision of
2026-12-18, behind the switch `merge_requests`), and the time window
`from`/`to` (header times, 03-api.md section 1; each optional, both bounds inclusive to the millisecond the row's
`at` is shown with: the half-open period `from <= at < to + 1 ms` of `agent_hub.audit.period`, the rule of the
process analysis' audit reads; `from` after `to` is an empty page answered without a
query; rule E-58: the hub applies it, the clients only send it). Rows are returned as the hash covers them
(`agent_hub.audit.chain.row_json`), so a client can recompute a row's hash with its `prev_hash` taken from the
verification. Outside the rows, `actors` names the agent of every `main_agent`/`subagent` actor of the page with its
handles (`agent_hub.audit.agents.actors`).

A list goes down the index that gets furthest in bounded steps (`agent_hub.audit.walk`, ADR-1191), for every combination
of filters, reader and window but an admin's with `target`. A page that ends by its time before it is full names the
place it reached in `next_before`, as a target window does; null still means the end. A member's list with `target`
reads ranges of the target that hold only rows this member may read, so neither its pages nor its total tell of others.

`sort` (`newest`, the order without it, or `oldest`) names the order of the list. The walk goes the other way round by
the same bounded steps (`agent_hub.audit.walk`, "Oldest first"). A cursor of a request with `sort` belongs to its order,
its filters and its time window (`org_view`): with any other, and as one of a request without `sort`, it is
`400 request_invalid` at `/before`, and so is a cursor of a request without `sort` in one with it. `sort` does not
combine with `target` (`400 request_invalid`, pointer `/sort`), whose window is one of the newest rows. A row written
while a list is read oldest first stands at its end, and a list of many workgroups may name it only when read again.

**Target window.** A target can carry millions of rows (every read of an org route names the org as its target), so an
admin's list with `target` reads at most `TARGET_SCAN` rows of the target per request, newest first below the cursor,
and applies every other filter to that window only (`_target_window`, ADR-1191; Review 2 of #1687). When the window was
full and the page is not, `next_before` names the oldest row of the window, so the next page goes on where this one
stopped: a page may then hold fewer rows than `limit`, even none, and `next_before` null still means the end. An
`action` filter that names one action with no dotted children (`_leaf`) narrows the window itself through the index
`audit_org_target_action_newest`, so such a page is full when the target has enough rows of that action. The window's
order `(- seq)` is one only these two indexes return, so no plan reads another index instead
(`target_window_statement`, Review 2 of #1709). The page takes the window's rows one by one and stops at the first
`limit + 1` that pass every clause, so a full page reads no more of the target's rows from the table than it needs; only
a page that stays short reads the whole window (#1755: on a cold cache every row of a scattered target is one random
read of the table, so the window's size `TARGET_SCAN` bounds the random reads of a request).

**Total of a history.** A page (`before` or `limit`) of the rows `pr.merge_request` of one target, the decision history
of a merge request, also gets `total`: every row of it the reader may read in the time window, whatever the cursor, and
bounded: `HISTORY_MAX` + 1 says "more than `HISTORY_MAX`". For an admin it is counted in the statement of the page from
an index that holds only such rows (`history_count`, `audit_merge_history`), for a member in the page's snapshot from
the ranges of the target the member may read (`agent_hub.audit.walk.counted`), for one of more than `walk.RANGES`
workgroups only while the request has time for it. `action`, `target` and at most `wg` filter such a request; every
other list of an org names no total, since its filters could throw away any number of rows. Here they throw away rows of
one merge request alone, and the count reads at most `HISTORY_SCAN` of them.

**Total of a task.** `total=true` with `task`, without `target` and `before`, asks for the first page of a task with its
`total`; no other request counts the rows of a task. The request finds the newest `TARGET_SCAN` rows of the task the
reader may read from ranges that hold no other row (`agent_hub.audit.walk.task_run`), a bounded number of entries over
all of them however many there are (`agent_hub.audit.walk.Entries.newest`), and applies every other filter to that
window only, as a target window does (`task_window_statement`): at most that many random reads on a cold cache, named to
the system ahead, whatever the length of the task's history and however rare the rows the filters keep. `total` is
bounded: `TASK_MAX` + 1 says "more than `TASK_MAX`". It is named only when it is right: not when the window is full and
holds at most `TASK_MAX` of those asked for. `next_before` then goes on below the window. There is no window for an
admin when the rows of the task name more than `walk.RANGES` workgroups, also with `wg` and however much time is left,
and for a member of more than `walk.RANGES` workgroups when it is not found within the time of a page: then the page
goes down the rows asked for themselves (`_plain`), and names `total` only when it got to their end or found more than
`TASK_MAX`, which settles it whatever a window would hold. Neither the window's size nor its oldest `seq` says anything
of a row the reader may not read, and a task of which the reader may read no row answers like an unknown one. The
window is one of the newest rows, so oldest first there is none and the page goes the way of `_plain` as well.

**Account.** `GET /v1/me/audit` (KOR-24) returns the caller's account audit in the same form and paging: the rows the
user wrote outside any org (`actor_id` = the user and no `org_id`: sign-in, passkeys, recovery, agents) and every row
written by a request of one of the user's agents (`agent_id`), in an org or not; the time window applies as for the
org audit. A request with `before` or `limit` also gets `total`, the rows of the time window, whatever the cursor, and
bounded (`agent_hub.events.tally`); no other request counts. Count and page are found from four indexes that hold only
such rows (`account_statement`), then the page's rows are read from the table (`account_rows_statement`): a row of the
audit read from the table is one random read on a cold cache, and no account walks the audit of everyone else, whatever
its rows and its window.

`sort` (`newest`, the order without it, or `oldest`, the same rows the other way round) asks for a page as well. A
cursor of a request with `sort` belongs to its order and its time window (`account_view`); with any other, and as one of
a request without `sort`, it is `400 request_invalid` at `/before`, and so is a cursor of a request without `sort` in
one with it. `sort` does not combine with `credential` (`400 request_invalid`, pointer `/sort`).

With `credential` (a record ID) it answers the versions of that one own credential record alone: the rows
`credential.put` the user or an agent of the user wrote for it, newest first (`_credential_versions`). They are read
through the index `audit_account_credential`, whose key holds the user, so the ID of another person's record finds
nothing; the time window does not combine with it (`400 request_invalid`, pointer `/credential`), and the answer names
no `total`.

**Verify.** `verify` is the full check of the operator's `agent-hub audit verify` (`agent_hub.audit.cli`); the route
`GET /v1/orgs/{org}/audit/verify` (admin) answers the stored verification of `agent_hub.audit.verification` instead,
which a job prepares in bounded steps with the same per-row check (ADR-1191). `verify` recomputes the whole chain from
`seq` 1 to the head (`agent_hub.audit.anchor.verify_anchored`) and checks the newest checkpoint of the hub key
(`audit_checkpoint`, written hourly by `agent_hub.audit.jobs`): its signature verifies under the hub key and its hash
equals the stored hash at its `seq`. Without an anchor every hash and link from `seq` 1 is checked; since the owner's
decision of 2026-12-15 (ADR-063 §6) the audit may have a signed anchor (`agent_hub.audit.anchor`): then the chain is
verified from the anchor on without a gap and before it as the anchor sealed it, the anchor's signature must verify
under the hub key, and a checkpoint whose row the anchor's removal took verifies by its signature alone. `ok` is true
when all of it holds (or no checkpoint exists yet). `proof` says which proof it is: `full` (every row from `seq` 1) or
`from_anchor` (provable only up to the anchor before it); `anchor` is the anchor, null without one. Head, anchor, chain
and checkpoint are read in one `REPEATABLE READ, READ ONLY` snapshot, so a removal that commits meanwhile is seen
completely or not at all. `head` is the stored head of that snapshot, which covers exactly the rows up to it (rows
appended meanwhile are not part of the answer); the chain is global, so the head is the same for every org. An empty
audit (only possible before the first org exists) has the head `{seq: 0, hash: "0" * 64}`.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from calendar import monthrange
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit import agents, bound, period, walk
from agent_hub.audit.actions import AUDIT_ACTIONS
from agent_hub.audit.anchor import anchor_json, anchor_valid, read_anchor, verify_anchored
from agent_hub.audit.chain import AuditRow, read_audit, row_json
from agent_hub.audit.checkpoint import AuditCheckpoint, checkpoint_valid, newest_checkpoint
from agent_hub.audit.search import MARK, VIEWED, Search, unpacked
from agent_hub.crypto.encoding import MAX_SAFE_INTEGER, b64u_decode, b64u_encode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.events import ahead, paging, tally, views
from agent_hub.orgs.rights import org_role

Connection = psycopg.Connection[Any]
LIST_DEFAULT = 50
LIST_MAX = 200
EMPTY_HASH = "0" * 64
FILTERS = ("action", "actor", "task", "session", "wg", "on_behalf_of", "target")
_FILTER_COLUMNS = {
    "actor": "actor_id",
    "task": "task_id",
    "session": "session_id",
    "wg": "wg_id",
    "on_behalf_of": "on_behalf_of",
    "target": "target_id",
}
_ACTION_RE = re.compile(r"[a-z_]+(?:\.[a-z_]+)*")
_TARGET_RE = re.compile(r"[ -~]{1,128}")
"""A `target` filter: a `target_id` as the chain admits it (`agent_hub.audit.chain`), printable ASCII, 1 to 128."""
HISTORY = "pr.merge_request"
"""The one action whose rows of a target are counted (module docstring, "Total of a history")."""
HISTORY_MAX = 1000
"""The most rows the total of a history counts exactly; the contract's `maximum` is one more. Lower than the bound of
`agent_hub.events.tally`, since on a cold cache the newest rows, which no VACUUM has seen yet, are read from the table:
with 10,000 a first call took up to 87 ms on a work VM."""
HISTORY_SCAN = 5000
"""At most this many rows are read for the total of a history: for an admin its newest ones, for a member those of the
target this member may read. A filter may throw most of them away: when they hold fewer than the bound and there are
more, the answer names no total, never a wrong one; without this bound a count of nothing took up to 115 ms at 24,000
rows, uncached."""
TASK_MAX = 200
"""The most rows the total of a task counts exactly (module docstring, "Total of a task"); below `TARGET_SCAN`, so a
window settles it for a task with a long history as well."""
_HISTORY_FILTERS = ({"action", "target"}, {"action", "target", "wg"})
TARGET_SCAN = 250
"""At most this many rows of a target an admin's list with it reads (module docstring, "Target window"). On a cold cache
every row of a scattered target is one random read of the table, so a page that stays short costs up to `TARGET_SCAN`
random reads: 500 such rows took up to 180 ms cold on a disk with 0.1 ms per random 8 KiB read (Review 2 of #1755),
250 at most 52 ms. The window still holds more than a page of `LIST_MAX + 1` rows, so a full page fits in it."""
COLUMNS = (
    "seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, session_id, device_id, target_kind,"
    " target_id, detail, event_id, agent_id, on_behalf_of"
)
MAX_ACTION = 96
HIDDEN = "NOT (action = 'task.rank' AND coalesce(detail ->> 'cause', '') = 'spread')"
"""The audit rows no list answers a client (a condition over `hub.audit`): the one spread row of each move request
(`task.rank` with `cause` `spread`; ADR-906 section 3, `agent_hub.boards.ranks.audit_spread`), whose `shifted` - the
number of neighbours the request's spread shifted - depends on every task of the band, readable or not (ADR-906
section 12, invariant 2). Every move request writes one, spread or not, so its existence tells nothing; the row is kept
like every other (invariant 5) - in the chain, its verification and the export - and is only never listed."""
# A row's `at` is shown to the millisecond (`format_time`): `to` includes every row shown with that millisecond.
_SHOWN = timedelta(milliseconds=1)
# The latest `to` whose end of millisecond can still be written (`datetime.max` is 9999-12-31T23:59:59.999999).
_LAST_SHOWN = datetime.max.replace(tzinfo=UTC) - _SHOWN


def encode_before(seq: int, *, view: str = "") -> str:
    """The opaque cursor of a row; one of a request with an order names its `view` (`account_view`, `org_view`)."""
    return b64u_encode(canonical({"seq": seq, "view": view} if view else {"seq": seq}))


SEQ_MAX = MAX_SAFE_INTEGER
"""The largest cursor `seq`: the largest integer of canonical JSON (2^53 - 1, `encode_before`), far below the largest
bigint (`hub.audit.seq`). A cursor above it is `400 request_invalid`, so every cursor reaches the database as a bigint
(the statements cast it, `::bigint`) and stays a bound of the window's index (Review 2 of #1709)."""


def decode_before(text: str, *, view: str = "") -> int:
    """The `seq` of a cursor, 1 to `SEQ_MAX`; anything else is `400 request_invalid`: longer than `paging.CURSOR_MAX`
    before anything is decoded, also JSON nested too deep to read, and a cursor of another `view`."""
    try:
        if len(text) > paging.CURSOR_MAX:
            raise ValueError("cursor too long")
        seq = json.loads(b64u_decode(text))["seq"]
        if isinstance(seq, bool) or not isinstance(seq, int) or not 1 <= seq <= SEQ_MAX:
            raise ValueError("not a cursor")
        if encode_before(seq, view=view) != text:
            raise ValueError("not a cursor of this view")
    except (CryptoError, ValueError, TypeError, KeyError, RecursionError):
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None
    return seq


def encode_place(reached: int, searched: Search | None, *, view: str = "") -> str:
    """The cursor of a page (`agent_hub.audit.walk.Page`): the place it reached and what a search of many workgroups
    through several pages found, within `paging.CURSOR_MAX`, and the `view` of a request with an order (`org_view`),
    which a search holds itself. Each part names the reader's own workgroups, by their number among these, and places of
    their rows alone; the bound of a search is sealed (`agent_hub.audit.bound`)."""
    seq = min(reached, SEQ_MAX)
    return encode_before(seq, view=view) if searched is None else b64u_encode(searched.packed(seq))


def decode_place(text: str, *, view: str = "") -> tuple[int, Search | None]:
    """The parts of a cursor of `encode_place`; anything else is `400 request_invalid` as in `decode_before`, also one
    of another `view`. What it says of the search only leaves out rows of whoever sends it: every row is read with the
    conditions of the list. A cursor of the form of #4162 (`newest`, `seq`, `wg`) begins its search again at its
    place."""
    try:
        if len(text) > paging.CURSOR_MAX:
            raise ValueError("cursor too long")
        packed = b64u_decode(text)
        if packed[:1] in (bytes([MARK]), bytes([VIEWED])):
            place, searched = unpacked(packed)
            if searched.view != bytes.fromhex(view):
                raise ValueError("not a cursor of this view")
            return place, searched
        if view:
            return decode_before(text, view=view), None
        parts = json.loads(packed)
        if isinstance(parts, dict) and set(parts) == {"newest", "seq", "wg"}:
            seq, newest, wg = decode_before(encode_before(parts["seq"])), parts["newest"], parts["wg"]
            whole = type(newest) is int and 0 <= newest < seq and isinstance(wg, str)
            if not whole or canonical(parts) != packed or str(UUID(wg)) != wg:
                raise ValueError("not a cursor")
            return seq, None
        return decode_before(text), None
    except (CryptoError, ValueError, RecursionError):
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None


def parse_credential(text: str | None) -> UUID | None:
    """The record ID of the filter `credential` of the account audit (`400 request_invalid` for a bad one)."""
    return None if text is None else _uuid(text, "credential")


def _uuid(text: str, name: str) -> UUID:
    try:
        value = UUID(text)
    except ValueError:
        value = None
    if value is None or str(value) != text:
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    return value


def parse_filters(params: Mapping[str, str | None]) -> dict[str, Any]:
    """The given filters, checked (`400 request_invalid` with the pointer of a bad one)."""
    found: dict[str, Any] = {}
    for name in FILTERS:
        text = params.get(name)
        if text is None:
            continue
        if name == "action":
            if len(text) > MAX_ACTION or _ACTION_RE.fullmatch(text) is None:
                raise HubError("request_invalid", detail={"pointers": ["/action"]})
            found[name] = text
        elif name == "target":
            if _TARGET_RE.fullmatch(text) is None:
                raise HubError("request_invalid", detail={"pointers": ["/target"]})
            found[name] = text
        else:
            found[name] = _uuid(text, name)
    return found


@dataclass(frozen=True)
class Window:
    """The time window of an audit list as the half-open period `since <= at < before` (`agent_hub.audit.period`)."""

    since: datetime | None = None
    before: datetime | None = None

    @property
    def empty(self) -> bool:
        """Whether no row can lie in it (`from` after `to`): the list answers an empty page without a query."""
        return self.since is not None and self.before is not None and self.since >= self.before

    def apply(self, clauses: list[str], params: list[Any]) -> None:
        period.bounds(self.since, self.before, clauses, params)


def parse_window(start: str | None, end: str | None) -> Window:
    """The time window of `from`/`to` (module docstring; `400 request_invalid` with the pointer of a bad one). A `to`
    in the last millisecond a time can name (`9999-12-31T23:59:59.999Z`) has no end that can be written: it bounds
    nothing, as every row lies before it."""
    times = {"from": start, "to": end}
    to = period.query_time(times, "to")
    return Window(period.query_time(times, "from"), None if to is None or to > _LAST_SHOWN else to + _SHOWN)


def account_view(sort: str | None, window: Window) -> str:
    """What a cursor of the account audit says of its request: the order and the time window when the request names
    `sort`, also the list's own order over every time. Empty without `sort` alone, whose cursors stay as clients before
    the order hold them: such a cursor does not say of which window it is, so no request with `sort` takes one."""
    return "" if sort is None else _view(sort, window)


def org_view(sort: str | None, filters: Mapping[str, Any], window: Window) -> str:
    """The same of an org's audit, whose cursor belongs to the filters as well: 16 hexadecimal digits, empty without
    `sort`. A digest, so no filter can be read from a cursor."""
    return "" if sort is None else _view(sort, window, filters={name: str(value) for name, value in filters.items()})


def _view(sort: str, window: Window, **further: Any) -> str:
    since, before = (None if at is None else format_time(at) for at in (window.since, window.before))
    return hashlib.sha256(canonical({"before": before, "since": since, "sort": sort, **further})).hexdigest()[:16]


def row(record: tuple[Any, ...]) -> dict[str, Any]:
    row = AuditRow(
        at=record[1],
        actor_id=record[2],
        actor_kind=record[3],
        action=record[4],
        result=record[5],
        org_id=record[6],
        wg_id=record[7],
        task_id=record[8],
        session_id=record[9],
        device_id=record[10],
        target_kind=record[11],
        target_id=record[12],
        detail=record[13],
        event_id=record[14],
        agent_id=record[15],
        on_behalf_of=record[16],
    )
    return row_json(int(record[0]), row)


def list_audit(
    connection: Connection,
    org: UUID,
    user: UUID,
    *,
    filters: Mapping[str, Any],
    before: str | None,
    limit: int,
    window: Window,
    key: bytes,
    paged: bool = False,
    counted_task: bool = False,
    sort: str | None = None,
) -> dict[str, Any]:
    """A page of the org's audit rows the user may read (module docstring); `window` from `parse_window`, `key` that of
    `agent_hub.audit.bound`. `paged`: the request names `before` or `limit`, so the page of a merge request's history
    gets its `total`. `counted_task`: the first page of the task `filters` names, with its `total`
    (`task_window_statement`). `sort`: the order the request names (`agent_hub.events.views.order`), never with
    `target`. The cursor, `below` and what the walk answers are places (`agent_hub.audit.walk.Asked.place`)."""
    begun, view = walk.clock(), org_view(sort, filters, window)
    counted = paged and filters.get("action") == HISTORY and set(filters) in _HISTORY_FILTERS
    role = org_role(connection, org, user)
    if role not in ("admin", "member"):
        raise HubError("not_found")
    cursor, searched = (None, None) if before is None else decode_place(before, view=view)
    # whatever the user may read by now, few workgroups or as an admin every row: the list goes on as of its start
    newest = None if searched is None else bound.opened(key, org, user, searched.bound)
    below = cursor if newest is None else newest + 1
    if window.empty:
        return {"rows": [], "next_before": None, "actors": {}, **({"total": 0} if counted or counted_task else {})}
    clauses, params = ["org_id = %s", HIDDEN], list[Any]([org])
    member = None if role == "admin" else user
    if member is not None:
        readable, values = _readable(org, member)
        clauses.append(readable)
        params.extend(values)
    if below is not None:
        clauses.append("seq > %s::bigint" if sort == views.OLDEST else "seq < %s::bigint")
        params.append(SEQ_MAX - below if sort == views.OLDEST else below)
    for name, value in filters.items():
        if name == "action":
            clauses.append("(action = %s OR left(action, %s) = %s)")
            params.extend([value, len(value) + 1, value + "."])
        else:
            clauses.append(f"{_FILTER_COLUMNS[name]} = %s")
            params.append(value)
    window.apply(clauses, params)
    total: dict[str, int] = {}
    if member is None and "target" in filters:
        statement, values = target_window_statement(
            org, filters=filters, cursor=below, clauses=clauses, params=params, limit=limit
        )
        count = history_count(org, filters=filters, window=window) if counted else None
        records, total = _target_records(connection, statement, values, count)
        found, full_window_low = _target_window(records, limit)
        searched, last = None, found[:limit][-1][0] if found else 0
    else:
        reader = None if member is None else (member, _workgroups(connection, org, member))
        oldest, named = sort == views.OLDEST, bytes.fromhex(view)
        asked = walk.Asked(org, filters, window.since, window.before, clauses, params, reader, oldest, named)
        page, total = _plain(
            connection, asked, cursor, searched, limit, newest=newest, key=key, counted_task=counted_task, begun=begun
        )
        found, full_window_low, searched = page.records, page.reached, page.searched
        last = asked.place(found[:limit][-1][0]) if found else 0
        if counted:
            total = _member_total(connection, asked, until=begun + 2 * walk.PAGE_SECONDS)
    rows = [row(record) for record in found[:limit]]
    reached = last if len(found) > limit else full_window_low
    next_before = None if reached is None else encode_place(reached, searched, view=view)
    return {"rows": rows, "next_before": next_before, "actors": agents.actors(connection, rows), **total}


def _readable(org: UUID, member: UUID) -> tuple[str, list[Any]]:
    """What a member of the org who is no admin reads, as a condition and its parameters: the rows of the workgroups the
    member reads and own actions."""
    return (
        "(actor_id = %s OR wg_id IN (SELECT a.wg_id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
        " WHERE w.org_id = %s AND a.user_id = %s AND a.revoked_seq IS NULL))",
        [member, org, member],
    )


def _member_total(connection: Connection, asked: walk.Asked, *, until: float) -> dict[str, int]:
    """The `total` of a history for a member who is no admin (module docstring, "Total of a history"), counted from the
    ranges the member may read; empty when the newest `HISTORY_SCAN` entries of them do not settle it or those of many
    workgroups are not counted before `until`. `HIDDEN` names another action."""
    with connection.transaction():
        connection.execute(walk.PINNED)
        run = walk.narrow_run(connection, asked, "target")
        assert run  # a member has one range at least: the readable workgroup asked for, or own actions
        total = walk.counted(connection, asked, run, HISTORY_SCAN, HISTORY_MAX, until=until)
        connection.execute(walk.RELEASED)
    return {} if total is None else {"total": total}


def history_count(org: UUID, *, filters: Mapping[str, Any], window: Window) -> tuple[str, list[Any]]:
    """The `SELECT` of a history's `total` for an admin and its parameters (module docstring, "Total of a history"): the
    conditions of the page without its cursor, NULL when the newest `HISTORY_SCAN` rows do not settle it. The action
    stands in the text, never as a parameter, so also a generic plan proves the predicate of `audit_merge_history`;
    every column named here is one of that index, and the order is its own. `HIDDEN` names another action."""
    clauses, params = ["true"], list[Any]()
    if "wg" in filters:
        clauses.append("wg_id = %s")
        params.append(filters["wg"])
    window.apply(clauses, params)
    key = [org, filters["target"]]
    history = (
        f"FROM hub.audit WHERE org_id = %s AND target_id = %s AND action = '{HISTORY}' AND seq > 0 ORDER BY (- seq)"
    )
    return (
        "SELECT CASE WHEN c.counted > %s OR NOT EXISTS"
        f" (SELECT seq {history} LIMIT 1 OFFSET %s) THEN c.counted END AS total"
        " FROM (SELECT count(*) AS counted FROM"
        f" (SELECT seq FROM (SELECT seq, at, wg_id {history} LIMIT %s) AS h"
        f" WHERE {' AND '.join(clauses)} LIMIT %s) AS f) AS c",
        [HISTORY_MAX, *key, HISTORY_SCAN, *key, HISTORY_SCAN, *params, HISTORY_MAX + 1],
    )


def _target_records(
    connection: Connection, statement: str, values: list[Any], count: tuple[str, list[Any]] | None
) -> tuple[list[tuple[Any, ...]], dict[str, int]]:
    """The records of `statement` (`target_window_statement`) and, with a `count` (`history_count`), the `total`."""
    if count is None:
        return connection.execute(statement, values).fetchall(), {}
    records = connection.execute(with_total(statement, count[0]), [*values, *count[1]]).fetchall()
    total = records[0][0]
    return [tuple(record[1:]) for record in records], {} if total is None else {"total": int(total)}


def with_total(statement: str, count: str) -> str:
    """`statement` (`target_window_statement`) with the total of `count` (`history_count`) before each record. It always
    answers a record: the rows of the page or, behind a page that is not full, the window's size."""
    columns = f"n, low, {COLUMNS}"
    named = ", ".join(f"w.{name.strip()}" for name in columns.split(","))
    return f"SELECT t.total, {named} FROM ({statement}) AS w ({columns}) CROSS JOIN ({count}) AS t"


def _plain(
    connection: Connection,
    asked: walk.Asked,
    cursor: int | None,
    searched: Search | None,
    limit: int,
    *,
    newest: int | None,
    key: bytes,
    counted_task: bool,
    begun: float,
) -> tuple[walk.Page, dict[str, int]]:
    """The page of every list but an admin's with `target` and the `total` of a `counted_task`: from the window of the
    task (`_task_records`), else by the steps of `agent_hub.audit.walk`, whose total is named when they reached the
    end or found more than it counts. `newest`: the opened bound of `searched` (`agent_hub.audit.bound`). `begun`: when
    the request began (`walk.clock`)."""
    windowed = counted_task and not asked.oldest
    records = _task_records(connection, asked, limit, until=begun + walk.PAGE_SECONDS) if windowed else None
    if records is not None:
        found, reached, total = _task_window(records)
        return walk.Page(found, reached), total
    page = walk.page(
        connection,
        asked,
        at=SEQ_MAX + 1 if cursor is None else cursor,
        limit=max(limit, TASK_MAX) if counted_task else limit,
        columns=COLUMNS,
        key=key,
        searched=searched,
        newest=newest,
        begun=begun,
    )
    if counted_task:  # the list ends at `limit`, maybe above the place a later search of the page began at
        page = replace(page, searched=page.searched if len(page.records) <= limit else None)
    counted = counted_task and page.reached is None
    return page, {"total": min(len(page.records), TASK_MAX + 1)} if counted else {}


def _workgroups(connection: Connection, org: UUID, member: UUID) -> frozenset[UUID]:
    """The workgroups of the org the member reads, as `_readable` names them."""
    rows = connection.execute(
        "SELECT a.wg_id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
        " WHERE w.org_id = %s AND a.user_id = %s AND a.revoked_seq IS NULL",
        (org, member),
    ).fetchall()
    return frozenset(row[0] for row in rows)


def _leaf(action: str) -> bool:
    """`action` names one action of the hub and no action of the hub lies below it, so the filter's dotted group is
    that action alone: every audit row's action is one of `AUDIT_ACTIONS` (`agent_hub.audit.chain`)."""
    return action in AUDIT_ACTIONS and not any(known.startswith(action + ".") for known in AUDIT_ACTIONS)


_PAGE_COLUMNS = ", ".join(f"page.{name.strip()}" for name in COLUMNS.split(","))
"""`COLUMNS` of the page of a target window, named one by one (no `*`, `tests/platform/migrations/test_positions`)."""


def target_window_statement(
    org: UUID,
    *,
    filters: Mapping[str, Any],
    cursor: int | None,
    clauses: list[str],
    params: list[Any],
    limit: int,
) -> tuple[str, list[Any]]:
    """The one statement of an admin's list with `target` and its parameters (`_target_window`).

    The window orders by `(- seq)`, which only the expression indexes `audit_org_target_newest` (`org_id`, `target_id`,
    `(- seq)`) and, for a leaf action, `audit_org_target_action_newest` (`org_id`, `target_id`, `action`, `(- seq)`)
    return in order, with the cursor as `(- seq) > -cursor`, a bound of the same index: no other index of `hub.audit`
    yields that order, so neither statistics nor a custom or generic plan can choose to walk `audit_pkey` backwards over
    other organizations' rows (Review 2 of #1709) - a plan without the index would have to sort every row of the target,
    which costs more than any index scan of `TARGET_SCAN` rows. Each index serves only its own window: the window of a
    target alone states `seq > 0`, the predicate of `audit_org_target_newest`, and the window of one action proves
    `action IS NOT NULL`, the predicate of `audit_org_target_action_newest` (migration
    `20261218203702_audit_target_action`), so no generic plan finds one rare action by reading a dense target.

    The statement answers the page's rows (the first two columns null), and, only when the page holds at most `limit`
    rows, one more row with the window's size and its oldest `seq` (every other column null): the page reads the window
    in its own order and stops at `limit + 1` rows, and the window's size is read by a second scan of the same index
    only behind the page's count (#1755). So a full page fetches at most `limit + 1` of the target's rows from the table
    plus those the clauses reject before them, never the whole window."""
    scan, scan_params = ["org_id = %s", "target_id = %s"], list[Any]([org, filters["target"]])
    action = filters.get("action")
    if action is not None and _leaf(action):
        scan.append("action = %s")  # proves `action IS NOT NULL`, the predicate of `audit_org_target_action_newest`
        scan_params.append(action)
    else:
        scan.append("seq > 0")  # true of every row: the predicate of `audit_org_target_newest`, which only this states
    if cursor is not None:
        scan.append("(- seq) > %s::bigint")  # a bigint bound of the index, never a numeric filter
        scan_params.append(-cursor)
    where = " AND ".join(scan)
    # The page pulls the window's rows one by one and stops at `limit + 1` rows that pass every clause: the window's
    # order `newest` is the scan's own, so no sort waits for the whole window. Only a page that stays short reads the
    # window's size and oldest row (`stats`, a second scan of the rows the page has just read); a full page never.
    statement = (
        f"WITH page AS MATERIALIZED (SELECT {COLUMNS} FROM (SELECT (- seq) AS newest, {COLUMNS} FROM hub.audit"
        f" WHERE {where} ORDER BY 1 LIMIT %s) AS scanned WHERE {' AND '.join(clauses)} ORDER BY newest LIMIT %s),"
        f" stats AS MATERIALIZED (SELECT count(*) AS n, min(seq) AS low FROM (SELECT seq FROM hub.audit WHERE {where}"
        " ORDER BY (- seq) LIMIT %s) AS scanned)"
        f" SELECT NULL::bigint, NULL::bigint, {_PAGE_COLUMNS} FROM page"
        " UNION ALL SELECT stats.n, stats.low" + ", NULL" * len(COLUMNS.split(",")) + " FROM stats"
        " WHERE (SELECT count(*) FROM page) <= %s"
    )
    return statement, [*scan_params, TARGET_SCAN, *params, limit + 1, *scan_params, TARGET_SCAN, limit]


def _target_window(records: list[tuple[Any, ...]], limit: int) -> tuple[list[tuple[Any, ...]], int | None]:
    """The page of an admin's list with `target` (module docstring, "Target window") from the records of
    `target_window_statement`: the rows of the newest `TARGET_SCAN` rows of the target below the cursor that pass every
    clause, and the `seq` of the window's oldest row when the window was full (the next page's cursor when the page is
    not full), else None."""
    found = sorted((tuple(record[2:]) for record in records if record[2] is not None), key=lambda found: -found[0])
    if len(found) > limit:
        return found, None  # a full page: its own last row is the next cursor
    stats = [record for record in records if record[2] is None]
    scanned, low = int(stats[0][0]), stats[0][1]
    return found, int(low) if scanned >= TARGET_SCAN else None


_KEPT_COLUMNS = ", ".join(f"kept.{name.strip()}" for name in COLUMNS.split(","))


UNSEEN_ROWS = 10_000
"""The rows of the audit no VACUUM may have seen yet: the `autovacuum_vacuum_insert_threshold` of `hub.audit` (migration
`20261226113000_audit_counts`)."""


def task_tail_statement(asked: walk.Asked, run: walk.Run, head: int) -> tuple[str, list[Any]]:
    """The statement run before the one that finds the window, its answer unused, and its parameters: it reads the rows
    of the task among the newest `UNSEEN_ROWS` up to `head` ahead. The index names a row no VACUUM has seen, but whether
    it counts stands in the table alone, so the search would read these rows one after the other: up to 102 ms right
    after a restart of the database, at most 59 ms behind this statement."""
    statement, params = walk.task_rows_statement(asked, run, head - UNSEEN_ROWS + 1, head, "seq")
    return f"SELECT count(*) FROM ({statement}) AS tail", params


def task_window_statement(
    asked: walk.Asked, run: walk.Run, low: int, high: int, *, limit: int
) -> tuple[str, list[Any]]:
    """The statement of a task's first page with its `total` and its parameters: the rows from `low` to `high` in the
    ranges `run` (`agent_hub.audit.walk.task_run`), at most `TARGET_SCAN`, of these the ones that pass every clause, and
    the first `limit` + 1 of them, each behind the size of the window, its oldest `seq` and the number of the rows that
    passed. Without such a row one record with these three alone. The route reads every statement of the page in one
    snapshot, so the window gets no further row between them."""
    rows, values = walk.task_rows_statement(asked, run, low, high, COLUMNS)
    return (
        f"WITH newest AS MATERIALIZED ({rows}),"
        f" kept AS MATERIALIZED (SELECT {COLUMNS} FROM newest WHERE {' AND '.join(asked.clauses)})"
        f" SELECT w.n, w.low, k.n, {_PAGE_COLUMNS} FROM (SELECT count(*) AS n, min(seq) AS low FROM newest) AS w"
        " CROSS JOIN (SELECT count(*) AS n FROM kept) AS k"
        f" LEFT JOIN (SELECT {_KEPT_COLUMNS} FROM kept ORDER BY kept.seq DESC LIMIT %s) AS page ON true"
        " ORDER BY page.seq DESC",
        [*values, *asked.params, limit + 1],
    )


def _task_records(
    connection: Connection, asked: walk.Asked, limit: int, *, until: float
) -> list[tuple[Any, ...]] | None:
    """The records of `task_window_statement` over the newest `TARGET_SCAN` rows of the task the reader may read; None
    when the task's rows name more workgroups than an admin's run has ranges, or when the window of a member's many
    workgroups is not found before `until`. The window is found from index entries alone, and only its rows are read
    from the table, ahead (`ahead`), in the ranges that hold one of them."""
    connection.execute(walk.PINNED)
    run = walk.task_run(connection, asked)
    head = connection.execute("SELECT coalesce(max(seq), 0) FROM hub.audit").fetchall()[0][0]
    window = _task_newest(connection, asked, run, head, until=until) if run else ([], ()) if run == () else None
    connection.execute(walk.RELEASED)
    if window is None:
        return None
    seqs, held = window
    if not seqs:
        return [(0, None, 0, *([None] * len(COLUMNS.split(","))))]
    connection.execute(ahead.ON)
    statement, params = task_window_statement(asked, held, seqs[-1], seqs[0], limit=limit)
    records = connection.execute(statement, params).fetchall()
    connection.execute(ahead.OFF)
    return records


def _task_newest(
    connection: Connection, asked: walk.Asked, run: walk.Run, head: int, *, until: float
) -> tuple[list[int], walk.Run] | None:
    """The newest `TARGET_SCAN` entries of the task up to `head`, newest first, and the ranges that hold them. A run one
    statement opens is always searched to the end; of a wider one None when that is not done before `until`."""
    entries = walk.Entries(connection, walk.every_entry(asked))
    places = entries.enter(run, head + 1)
    if not entries.wide:
        until = math.inf
    elif not entries.heads(places, until=until):
        return None
    connection.execute(f"{walk.RELEASED}; {ahead.ON}")
    for part in entries.reaching(head - UNSEEN_ROWS + 1):
        if walk.clock() >= until:
            break
        connection.execute(*task_tail_statement(asked, part, head))
    connection.execute(f"{ahead.OFF}; {walk.PINNED}")
    found = entries.newest(TARGET_SCAN, until=until)
    return None if walk.clock() >= until else found


def _task_window(records: list[tuple[Any, ...]]) -> tuple[list[tuple[Any, ...]], int | None, dict[str, int]]:
    """The rows of `task_window_statement`, the oldest `seq` of its window when that was full (the cursor behind a page
    that is not), else None, and the `total` when the window settles it."""
    scanned, low, kept = records[0][:3]
    full = scanned >= TARGET_SCAN
    total = {} if full and kept <= TASK_MAX else {"total": min(int(kept), TASK_MAX + 1)}
    return [tuple(record[3:]) for record in records if record[3] is not None], int(low) if full else None, total


NO_JIT = "SET LOCAL jit = off"
"""The account's page reads a few thousand index entries in some milliseconds; compiling it would take longer."""
READ_AHEAD = "SET LOCAL plan_cache_mode = force_generic_plan; SET LOCAL effective_io_concurrency = 64"
"""Run before the statement of a page's rows (`account_rows_statement`)."""
_AT = "(at AT TIME ZONE 'UTC')"
_DAY = f"({_AT}::date)"
_MONTH = f"(date_trunc('month', {_AT})::date)"
"""The UTC day of a row and the first day of its UTC month, as the four indexes of the account audit hold them."""
_OWN = f"actor_id = %(user)s AND org_id IS NULL AND actor_kind <> 'device' AND {HIDDEN}"
"""The user's own rows outside any org (`audit_account_own`, `audit_account_own_month`); a user's row is never a
device's."""
_AGENTS = "(SELECT id AS agent_id FROM hub.agent WHERE user_id = %(user)s)"
_AGENT = f"agent_id = s.agent_id AND {HIDDEN}"
"""Every row of one of the user's agents `s` (`audit_account_agent`, `audit_account_agent_month`). A row of both sets is
listed and counted once."""
_KEYS = "seq, agent_id, by_day, period"
"""What the page's statement answers of a row: its place and the entry that found it - the agent (null for a row of the
user's own), and its day (`by_day`) or its month."""


_NO_MONTH = (date.max, date.min)
"""The first and the last whole month of a window that holds none: no month lies between them."""


def _periods(window: Window) -> tuple[date | None, date | None, list[date]]:
    """The periods a window is read by (`account_statement`): the first and the last month that lie wholly in it, None
    where it has no bound, and its days in the months it begins and ends in. A window that begins in the last month a
    date can name or ends in the first one holds no whole month (`_NO_MONTH`)."""
    first = None if window.since is None else window.since.astimezone(UTC).date()
    last = None if window.before is None else (window.before.astimezone(UTC) - timedelta(microseconds=1)).date()
    begins = None if first is None else first.replace(day=1)
    ends = None if last is None else last.replace(day=1)
    closes = None if first is None else first.replace(day=monthrange(first.year, first.month)[1])
    days = list[date]()
    if first is not None and closes is not None:
        until = closes if last is None else min(closes, last)
        days += [first + timedelta(days=n) for n in range((until - first).days + 1)]
    if last is not None and ends is not None and ends != begins:
        days += [ends + timedelta(days=n) for n in range((last - ends).days + 1)]
    if closes == date.max or ends == date.min:
        return *_NO_MONTH, days
    return (
        None if closes is None else closes + timedelta(days=1),
        None if ends is None else (ends - timedelta(days=1)).replace(day=1),
        days,
    )


@dataclass(frozen=True)
class _Way:
    """How the account's page goes through its rows: by `(- seq)` and by `seq` in SQL, behind a place and up to one (in
    `(- seq)`), up to a place by `seq`, and the oldest or newest row of a set within the bound no row lies beyond."""

    entries: str
    rows: str
    behind: str
    until: str
    reaches: str
    farthest: str
    bound: str


_NEWEST_FIRST = _Way("(- seq)", "DESC", ">", "<=", ">=", "min", "greatest(1")
_OLDEST_FIRST = _Way("(- seq) DESC", "ASC", "<", ">=", "<=", "max", f"least({SEQ_MAX}")


def account_statement(
    user: UUID, *, cursor: int | None, limit: int, window: Window, counted: bool, oldest: bool = False
) -> tuple[str, dict[str, Any]]:
    """The statement that finds a page of the account audit, and its parameters: the `_KEYS` of `limit` + 1 rows, newest
    first, and, `counted`, the `total` (`tally.joined`). It reads index entries only, but for
    the one case at the end.

    A page is ordered by `seq` and its window bounds `at`. Neither follows from the other: a row that waited for its
    place in the chain keeps its old `at` (`agent_hub.audit.readwait`), however long it waited. So the indexes hold an
    account's rows by a period and, within it, newest first: the months that lie wholly in the window are read by month,
    the days of the months it begins and ends in by day (`_periods`).

    - `heads`: the newest row of each period inside the window and below the cursor, one probe each: at most 62 days and
      the months from the account's oldest row to its newest, for the user and for each agent.
    - `newest`: the first `limit` + 1 rows of the period with the newest head.
    - `floor`: the oldest row the page can hold, by these rows or by the `limit` + 1 newest heads. The page is certain
      from here on: no period with an older head holds a row of it.
    - `open`: the other periods with a head from the floor on, for most pages none or one. Only their rows are read.
    - `page`: the newest `limit` + 1 of the rows found.

    With `oldest` all of it is the other way round (`_Way`): the oldest row of each period, the rows above the cursor
    and the newest row the page can hold, read from the same indexes backwards. The total is the same.

    Every read, also the one of the total, asks for an order its index yields. The first and the last day of the window
    hold rows outside it, and the period of the cursor's row newer ones; the index entries of these are read and left
    out, never one of another account. While some pages of the table are not all-visible, PostgreSQL may read the rows
    of a short window by `audit_actor_at` from the table instead, which is as fast."""
    way = _OLDEST_FIRST if oldest else _NEWEST_FIRST
    whole_from, whole_to, days = _periods(window)
    params: dict[str, Any] = {
        "user": user,
        "cursor": cursor,
        "since": window.since,
        "until": window.before,
        "first_day": min(days, default=None),
        "last_day": max(days, default=None),
        "whole_from": whole_from,
        "whole_to": whole_to,
        "days": days,
        "limit": limit + 1,
        "bound": tally.TOTAL_MAX + 1,
    }
    inside = "" if window.since is None else " AND at >= %(since)s"
    inside += "" if window.before is None else " AND at < %(until)s"
    behind = "" if cursor is None else f" AND (- seq) {way.behind} - %(cursor)s::bigint"

    def edge(rows: str, order: str) -> str:
        """The oldest or the newest month with one of `rows` that lies wholly in the window."""
        bounds = "" if whole_from is None else f" AND {_MONTH} >= %(whole_from)s::date"
        bounds += "" if whole_to is None else f" AND {_MONTH} <= %(whole_to)s::date"
        return f"(SELECT {_MONTH} FROM hub.audit WHERE {rows}{bounds} ORDER BY {_MONTH}{order} LIMIT 1)::timestamp"

    def newest(source: str, rows: str, period: str, more: str, most: str) -> str:
        """The first `most` of `rows` in each period of `source`."""
        return (
            f"SELECT s.agent_id, s.by_day, s.period, r.seq FROM {source} AS s CROSS JOIN LATERAL (SELECT seq"
            f" FROM hub.audit WHERE {rows} AND {period} = s.period{inside}{behind}{more}"
            f" ORDER BY {way.entries} LIMIT {most}) AS r"
        )

    def heads(accounts: str, rows: str) -> str:
        months = (
            f"(SELECT s.agent_id, false AS by_day, m.period::date AS period FROM {accounts} AS s CROSS JOIN LATERAL"
            f" generate_series({edge(rows, '')}, {edge(rows, ' DESC')}, interval '1 month') AS m(period))"
        )
        found = newest(months, rows, _MONTH, "", "1")
        if not days:
            return found
        single = (
            f"(SELECT s.agent_id, true AS by_day, d.period FROM {accounts} AS s, unnest(%(days)s::date[]) AS d(period))"
        )
        return f"{found} UNION ALL {newest(single, rows, _DAY, '', '1')}"

    def rows_of(source: str, more: str) -> str:
        """The first `limit` + 1 rows of each period of `source`, read through the index that holds it."""
        reads = list[str]()
        for rows, whose in ((_OWN, "IS NULL"), (_AGENT, "IS NOT NULL")):
            for column, by_day in ((_MONTH, "NOT s.by_day"), (_DAY, "s.by_day")):
                if days or column is _MONTH:
                    held = f"(SELECT * FROM {source} AS s WHERE s.agent_id {whose} AND {by_day})"
                    reads.append(newest(held, rows, column, more, "%(limit)s"))
        return " UNION ALL ".join(reads)

    nobody = "(SELECT NULL::uuid AS agent_id)"
    certain = f" AND (- seq) {way.until} (SELECT - f.seq FROM floor AS f)"
    page = (
        f"WITH heads AS MATERIALIZED ({heads(nobody, _OWN)} UNION ALL {heads(_AGENTS, _AGENT)}),"
        " top AS MATERIALIZED (SELECT h.agent_id, h.by_day, h.period FROM heads AS h"
        f" ORDER BY h.seq {way.rows} LIMIT 1),"
        f" newest AS MATERIALIZED ({rows_of('top', '')}),"
        f" floor AS MATERIALIZED (SELECT {way.bound},"
        f" (SELECT {way.farthest}(n.seq) FROM newest AS n HAVING count(*) = %(limit)s),"
        f" (SELECT {way.farthest}(n.seq) FROM (SELECT DISTINCT seq FROM heads ORDER BY seq {way.rows}"
        " LIMIT %(limit)s) AS n HAVING count(*) = %(limit)s)) AS seq),"
        " open AS MATERIALIZED (SELECT h.agent_id, h.by_day, h.period FROM heads AS h, floor AS f"
        f" WHERE h.seq {way.reaches} f.seq EXCEPT SELECT t.agent_id, t.by_day, t.period FROM top AS t),"
        " page AS MATERIALIZED (SELECT DISTINCT ON (r.seq) r.seq, r.agent_id, r.by_day, r.period"
        f" FROM (SELECT * FROM newest UNION ALL {rows_of('open', certain)}) AS r"
        f" ORDER BY r.seq {way.rows} LIMIT %(limit)s)"
    )
    if not counted:
        return f"{page} SELECT {_KEYS} FROM page ORDER BY seq {way.rows}", params

    def bounded(rows: str) -> str:
        span = "" if window.since is None else f" AND {_DAY} >= %(first_day)s::date"
        span += "" if window.before is None else f" AND {_DAY} <= %(last_day)s::date"
        return f"(SELECT seq FROM hub.audit WHERE {rows}{span}{inside} ORDER BY {_DAY} LIMIT %(bound)s)"

    count = (
        f"{bounded(_OWN)} UNION"
        f" (SELECT r.seq FROM {_AGENTS} AS s CROSS JOIN LATERAL {bounded(_AGENT)} AS r LIMIT %(bound)s)"
        " LIMIT %(bound)s"
    )
    return f"{page} {tally.joined(count, f'SELECT {_KEYS} FROM page', _KEYS, f'r.seq {way.rows}')}", params


def account_rows_statement(user: UUID, keys: list[tuple[Any, ...]], *, oldest: bool = False) -> tuple[str, list[Any]]:
    """The statement that reads the rows of `keys` (`_KEYS`) from the table, newest first, with `oldest` the other way
    round, and its parameters.

    The rows of an account lie scattered over the audit, so on a cold cache each is one random read: 200 of them one
    after the other took over 100 ms. A bitmap scan names its reads to the system ahead (`effective_io_concurrency`),
    and one scan holds the whole page: each row is a condition of its own on the index entry that found it, joined by
    OR. `READ_AHEAD` keeps the plan generic: a plan for the values would draw the conditions the rows share out of the
    OR and could then read every row of a month to filter it by `seq`."""
    conditions, params = list[str](), list[Any]()
    for seq, agent, by_day, period_start in keys:
        whose = "actor_id = %s AND org_id IS NULL AND actor_kind <> 'device'" if agent is None else "agent_id = %s"
        conditions.append(f"({whose} AND {_DAY if by_day else _MONTH} = %s::date AND (- seq) = %s::bigint)")
        params += [user if agent is None else agent, period_start, -seq]
    way = "ASC" if oldest else "DESC"
    return f"SELECT {COLUMNS} FROM hub.audit WHERE {HIDDEN} AND ({' OR '.join(conditions)}) ORDER BY seq {way}", params


def list_account_audit(
    connection: Connection,
    user: UUID,
    *,
    before: str | None,
    limit: int,
    window: Window,
    credential: UUID | None = None,
    counted: bool = False,
    sort: str | None = None,
) -> dict[str, Any]:
    """A page of the user's account audit (`GET /v1/me/audit`, KOR-24): the rows the user wrote outside any org
    (`actor_id` = the user, no org) and every row written by a request of one of the user's agents, newest first,
    inside the time window (`parse_window`); with `credential` the versions of that own record alone; `counted`: with
    the `total` of the window (module docstring), which is counted only then and never with `credential`; `sort`: the
    order the request names (`agent_hub.events.views.order`), never with `credential`."""
    oldest, view = sort == views.OLDEST, account_view(sort, window)
    cursor = None if before is None else decode_before(before, view=view)
    if credential is not None:
        if window != Window():
            raise HubError("request_invalid", detail={"pointers": ["/credential"]})
        return _account_page(_credential_versions(connection, user, credential, cursor, limit), limit)
    total, keys, found = 0, list[tuple[Any, ...]](), list[tuple[Any, ...]]()
    if not window.empty:
        statement, params = account_statement(
            user, cursor=cursor, limit=limit, window=window, counted=counted, oldest=oldest
        )
        with connection.transaction():
            connection.execute(NO_JIT)
            keys = connection.execute(statement, params).fetchall()
            if counted:
                total, keys = tally.split(keys)
            if keys:
                connection.execute(READ_AHEAD)
                found = connection.execute(*account_rows_statement(user, keys[:limit], oldest=oldest)).fetchall()
    rows = [row(record) for record in found]
    page = {"rows": rows, "next_before": encode_before(rows[-1]["seq"], view=view) if len(keys) > limit else None}
    return {**page, "total": total} if counted else page


def _account_page(found: list[tuple[Any, ...]], limit: int) -> dict[str, Any]:
    rows = [row(record) for record in found[:limit]]
    return {"rows": rows, "next_before": encode_before(rows[-1]["seq"]) if len(found) > limit else None}


CREDENTIAL_VERSIONS = (
    f"SELECT {COLUMNS} FROM hub.audit WHERE actor_id = %s AND target_id = %s AND org_id IS NULL"
    " AND action = 'credential.put' AND (- seq) > %s::bigint ORDER BY (- seq) LIMIT %s"
)
"""The versions of one own credential record, newest first (parameters: the user, the record ID, the negated cursor,
the number of rows): a range of the index `audit_account_credential` (`actor_id`, `target_id`, `(- seq)`), the only one
that returns the order `(- seq)` for account rows."""


def _credential_versions(
    connection: Connection, user: UUID, record: UUID, cursor: int | None, limit: int
) -> list[tuple[Any, ...]]:
    low = -(SEQ_MAX + 1) if cursor is None else -cursor
    return connection.execute(CREDENTIAL_VERSIONS, (user, str(record), low, limit + 1)).fetchall()


def checkpoint_json(checkpoint: AuditCheckpoint) -> dict[str, Any]:
    """A checkpoint as the verification returns it."""
    return {
        "hub_key_id": checkpoint.hub_key_id,
        "seq": checkpoint.seq,
        "hash": checkpoint.hash,
        "published_at": format_time(checkpoint.published_at),
        "signature": b64u_encode(checkpoint.signature),
    }


def verify(connection: Connection, hub_key_id: str, hub_public_key: bytes) -> dict[str, Any]:
    """The verification of the chain and the newest checkpoint (module docstring), in one snapshot: head, anchor,
    chain and checkpoint are read in one `REPEATABLE READ, READ ONLY` transaction, so a removal of
    `agent-hub audit prune-reads --apply` that commits meanwhile is seen completely or not at all (never the gaps
    without their anchor). `connection` must not be inside a transaction."""
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        head = connection.execute("SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        head_seq = 0 if head is None else int(head[0])
        anchor = read_anchor(connection)
        check = verify_anchored(read_audit(connection, 1, head_seq), anchor)
        checkpoint = newest_checkpoint(connection, hub_key_id)
        checkpoint_ok = checkpoint is None or checkpoint_valid(connection, checkpoint, hub_public_key, anchor)
    ok = (
        check.ok
        and check.head_seq == head_seq
        and (anchor is None or anchor_valid(anchor, hub_key_id, hub_public_key))
        and checkpoint_ok
    )
    return {
        "ok": ok,
        "head": {"seq": 0, "hash": EMPTY_HASH} if head is None else {"seq": head_seq, "hash": str(head[1])},
        "checkpoint": None if checkpoint is None else checkpoint_json(checkpoint),
        "proof": "full" if anchor is None else "from_anchor",
        "anchor": None if anchor is None else anchor_json(anchor),
    }
