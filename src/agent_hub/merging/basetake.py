"""The hub takes the base into a finished pull request (ADR-1660 section 4, "The base is taken in"): what the merge
executor asks right before its merge write, after every other check held (`executor._based`).

**When** (`judge`). The light checks of a head saw the base as the head contains it. Where the base changed at least one
file since then that the pull request changes too, they do not hold for the pull request's own files: the hub merges the
base into the head at GitHub (`PUT .../update-branch` with the judged head as `expected_head_sha`), the light checks of
the new head start as after every push, and auto-merge asks for that head as for every finished one. Without such a file
the merge follows as before. What the base changed is the kept fact `basestate.KEY`; the executor reads nothing at
GitHub (KONZEPT E-93). A state older than the base the hub knows (`_stale`) is read again, and an unread one is never
taken for either answer: the request waits with `UNREAD`.

**For which** (`applies`, `basestate.covers`). Requests of the hub's own automatic paths in the core repositories, for
pull requests the platform itself opened, into a base that is no release branch. A person's request is never held here.

**Place** (`holds`). A row of `hub.base_take` holds the place of its base for `HELD_SECONDS` at most, and only while its
pull request is open, no draft and its new head has no failed check and is still the base merge: another push frees it
with the next build. A waiting request whose pull request changes one of the files of that pull request waits with
`PLACE`; every other one goes on. The older row goes first, so two pull requests never wait for each other. The waiting
ones cost no statement: the row they wait for (`waits_for`) leaves them out of the executor's pass (`left_out`).

**Once** (`_order`). The row is written, and the request put back to wait for it, in a transaction that commits before
the call; no lock and no claim is held during the call. So a crash, a restart or a lost answer leaves a row that says
the call may have been made: it is never made again for that head and base tip. The new head the reader sees ends the
request `stale_head`, which tells nobody. After `CONFIRM_SECONDS` without one the request says so (`UNCONFIRMED`) and
waits until the head or the base moves. Only a call that provably wrote nothing (`unsent`) is made again.

**Bounds**. At most `ROUNDS` in a row until somebody pushes: a head that is the hub's own base merge carries the count
of the one before (`_own`). After the last one the pull request is not merged on the old result: it ends `ROUNDS_DONE`.
A base merge whose commit GitHub did not verify is never merged (`UNVERIFIED`). GitHub merges the tip of the moment of
the call, which may be newer than the judged one, so the hub's merge is known by its first parent, never by the tip.
A request waits `HELD_SECONDS` at most (`base_since`) for a state that does not read (`UNKNOWN`), for somebody else's
work (`OCCUPIED`) or for a call GitHub takes (`NOT_SENT`); then it ends with that reason, and the guard of open pull
requests may tell a session.

**Never beside somebody else's work** (`_busy`): not while a push or a rebase stands for a task that works on the pull
request, nor while an order to fix its conflict does (`autofix.store.repairing`, under the same lock). The parameters of
an operation are sealed for the hub, so a push of that task to another repository counts too, within the bound above.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, LiteralString, cast
from uuid import UUID

import psycopg

from agent_hub.automerge import basestate
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import policy, requests

Connection = psycopg.Connection[Any]
TAKING = "base_taking"
PLACE = "base_place"
BUSY = "base_session"
UNREAD = "base_unread"
UNCONFIRMED = "base_unconfirmed"
WAITS = requests.BASE_WAITS
"""The reasons a queued request waits with here; a person's own request takes its place (`requests._end_hub_wait`)."""
assert frozenset({TAKING, PLACE, BUSY, UNREAD, UNCONFIRMED}) == WAITS
ROUNDS_DONE = "base_rounds"
UNWRITABLE = "base_unwritable"
UNVERIFIED = "base_unverified"
REFUSED = "base_refused"
UNKNOWN = "base_unknown"
OCCUPIED = "base_occupied"
NOT_SENT = "base_unsent"
ENDS = requests.BASE_ENDS
"""The reasons a request ends `refused` with here: each refuses exactly the head (`automerge.store.HEAD_REFUSALS`)."""
assert frozenset({ROUNDS_DONE, UNWRITABLE, UNVERIFIED, REFUSED, UNKNOWN, OCCUPIED, NOT_SENT}) == ENDS
ROUNDS = 3
HELD_SECONDS = 1800
"""How long a base merge holds its place at most, and how long a request waits for one that cannot be ordered: as long
as a request waits for the facts of its head (`executor.FACTS_WAIT_SECONDS`)."""
CONFIRM_SECONDS = 600
"""How long the hub waits for the new head after the call (`executor.CONFIRM_SECONDS` alike)."""
PLACES_READ = 50
"""The rows that hold a place of one base read at most, the oldest first."""
WRITES_HEAD = ("github.push", "github.rebase")
"""The operations of a session that write a branch at GitHub."""
PENDING = ("accepted", "executing")
OPEN_PULL: LiteralString = "p.state = 'open' AND NOT p.draft"


def holds(now: LiteralString) -> LiteralString:
    """Whether the row `t` of the pull request `p` holds the place of its base at the time `now` (module docstring,
    "Place"): also not once `CONFIRM_SECONDS` passed without a new head, its request ended (`_end`), or the kept facts
    of the new head say that it is not the merge of the row's head. A new head without facts holds until they are
    there."""
    return (
        "t.state = 'sent' AND t.held_until > " + now + " AND " + OPEN_PULL + " AND p.base = t.base"
        " AND CASE WHEN p.head_sha = t.head_sha THEN t.taken_at > " + now + " - interval '10 minutes'"
        " ELSE p.ci <> 'failure' AND COALESCE((SELECT f.facts -> '" + basestate.KEY + "' -> 'parents' ->> 0"
        " = t.head_sha FROM hub.core_pull_facts f WHERE f.repo_id = p.repo_id AND f.number = p.number"
        " AND f.head_sha = p.head_sha), true) END"
    )


def left_out(now: LiteralString) -> LiteralString:
    """Whether the queued request `q` still waits for the row it names: `PLACE` while that row holds, `TAKING` until the
    new head is there or `CONFIRM_SECONDS` passed, `UNCONFIRMED` until the head or the base moves. By the primary keys
    of `hub.base_take` and `hub.core_pull` and the unique name of the branch, and only for a request that names a
    row."""
    return (
        "q.waits_for IS NOT NULL AND EXISTS (SELECT 1 FROM hub.base_take t JOIN hub.core_pull p ON p.id = t.pull_id"
        " WHERE t.id = q.waits_for AND CASE q.reason WHEN '" + PLACE + "' THEN " + holds(now) + " WHEN '" + TAKING + "'"
        " THEN t.state = 'sent' AND p.state = 'open' AND p.head_sha = t.head_sha AND t.taken_at > " + now + ""
        " - interval '10 minutes' WHEN '" + UNCONFIRMED + "' THEN p.state = 'open' AND p.head_sha = t.head_sha"
        " AND EXISTS (SELECT 1 FROM hub.core_branch b WHERE b.repo_id = p.repo_id AND b.name = t.base"
        " AND b.head_sha = t.base_tip) ELSE false END)"
    )


_STATE = (
    "SELECT p.id, p.author, b.head_sha, b.read_at, f.facts -> '" + basestate.KEY + "', f.source_read_at,"
    " f.facts -> 'fork' = 'true'::jsonb, (SELECT m.ended_at FROM hub.merge_request m WHERE m.org_id = r.org_id"
    " AND m.repo = r.full_name AND m.base = p.base AND m.state = 'merged' ORDER BY m.ended_at DESC LIMIT 1), p.repo_id,"
    " (SELECT q.base_since FROM hub.merge_request q WHERE q.id = %(request)s)"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " LEFT JOIN hub.core_branch b ON b.repo_id = r.id AND b.name = p.base AND b.unlisted_at IS NULL"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = r.id AND f.number = p.number AND f.head_sha = p.head_sha"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""The author, the tip of the base the hub knows, the kept state of the head, the hub's newest merge into the base
(`merge_request_merged_base`) and since when the request waits (`HELD_SECONDS`): unique keys, at most one row."""
_TAKES = "SELECT id, base_tip, round, state, reason FROM hub.base_take WHERE pull_id = %s AND head_sha = %s"
"""The base merges ordered for one head: a prefix of `base_take_once`, at most `ROUNDS` rows and those of the calls
that wrote nothing, one per base tip within `HELD_SECONDS`."""
_MADE = (
    "SELECT 1 FROM hub.core_pull_facts f JOIN hub.core_pull p ON p.repo_id = f.repo_id AND p.number = f.number"
    " JOIN hub.base_take t ON t.pull_id = p.id AND t.state = 'sent'"
    " AND t.head_sha = f.facts -> '" + basestate.KEY + "' -> 'parents' ->> 0"
    " WHERE f.repo_id = %(repo)s AND f.number = %(number)s AND f.head_sha = %(head)s"
    " AND jsonb_array_length(f.facts -> '" + basestate.KEY + "' -> 'parents') = 2"
    " AND f.facts -> '" + basestate.KEY + "' -> 'parents' ->> 1 = f.facts -> '" + basestate.KEY + "' ->> 'merge_base'"
    " LIMIT 1"
)
"""The call that made a head (`made`, as `_own` tells it): the unique keys of the facts and the pull request and a
prefix of `base_take_once`, as `_TAKES`."""
_PLACES = (
    "SELECT t.id, t.pull_id, t.own FROM hub.base_take t JOIN hub.core_pull p ON p.id = t.pull_id"
    " WHERE t.org_id = %(org)s AND t.repo = %(repo)s AND t.base = %(base)s AND " + holds("%(now)s::timestamptz") + ""
    " ORDER BY t.taken_at, t.id LIMIT %(limit)s"
)
"""The rows that hold a place of the base, the oldest first (`base_take_place`)."""
_SESSION = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.operation o ON o.task_id = ct.task_id"
    " WHERE ct.repo_id = %s AND ct.number = %s AND (ct.source = 'title' OR ct.role = ANY(%s)) AND o.state = ANY(%s)"
    " AND o.type = ANY(%s))"
)
"""Whether a task that works on the pull request (`requests.OWN`), not one that only read it or commented on it, has an
operation that may write its head."""
_REREAD = "UPDATE hub.core_pull SET changed_at = %s WHERE id = %s AND (changed_at IS NULL OR changed_at < %s)"
"""The kept facts of the pull request are older than its newest change now, so the reader builds them again before
anything is decided on them (`hubfacts.fresh`, as `executor._BASE_MOVED`)."""
_INSERT = (
    "INSERT INTO hub.base_take (id, org_id, pull_id, request_id, repo, number, base, head_sha, base_tip, merge_base,"
    " common, own, round, state, taken_at, held_until) VALUES (%(id)s, %(org)s, %(pull)s, %(request)s, %(repo)s,"
    " %(number)s, %(base)s, %(head)s, %(tip)s, %(merge_base)s, %(common)s, %(own)s, %(round)s, 'sent', %(now)s,"
    " %(until)s) ON CONFLICT (pull_id, head_sha, base_tip) DO UPDATE SET state = 'sent', reason = NULL,"
    " request_id = EXCLUDED.request_id, taken_at = EXCLUDED.taken_at, held_until = EXCLUDED.held_until"
    " WHERE hub.base_take.state = 'unsent' RETURNING id"
)
"""Order the call: a new row, or the one whose call provably wrote nothing."""
_SETTLED = "UPDATE hub.base_take SET state = %s, reason = %s WHERE id = %s AND state = 'sent'"
_FREED = (
    "UPDATE hub.base_take SET held_until = %s WHERE pull_id = %s AND state = 'sent' AND held_until > %s"
    " AND taken_at < %s"
)
"""Give the place of a pull request free (`_end`)."""
_ENDED = (
    "UPDATE hub.merge_request SET state = 'refused', reason = %s, blockers = ARRAY[%s::text], waits_for = NULL,"
    " updated_at = %s, ended_at = %s WHERE id = %s AND state = 'queued' AND waits_for = %s AND attempts = 0"
    f" RETURNING {requests.COLUMNS}"
)
_HIDES = (
    "UPDATE hub.merge_request SET reason = 'merge_unconfirmed', waits_for = NULL, updated_at = %s,"
    " unconfirmed_at = coalesce(unconfirmed_at, %s) WHERE id = %s AND state = 'queued' AND waits_for = %s"
    f" RETURNING {requests.COLUMNS}"
)
"""A request with an attempt before may hide a merge, so it is never recorded `refused` (`executor._hides`): it waits
for the hub's facts, and the next request of the head ends with the reason the row keeps."""
_AGAIN = (
    "UPDATE hub.merge_request SET reason = %s, waits_for = NULL, updated_at = %s, looked_at = %s, facts_since = %s"
    " WHERE id = %s AND state = 'queued' AND waits_for = %s"
    f" RETURNING {requests.COLUMNS}"
)
UNSENT = "writer_unavailable"
"""The reason of a request whose base merge provably wrote nothing and is sent again (`executor.UNWRITTEN` alike)."""


@dataclass(frozen=True)
class Call:
    """One ordered base merge (`_order`): what `Sender` sends."""

    id: UUID
    org: str
    repo: str
    number: int
    head_sha: str
    base_tip: str
    round: int


@dataclass(frozen=True)
class Found:
    """What `judge` makes of a request that would merge now: it ends `refused` with `reason` (`ENDS`), or it waits with
    it (`waits_for` the row it waits for, `since` the begin of a wait that ends after `HELD_SECONDS`), and `call`, where
    there is one, is sent once that is committed."""

    reason: str
    waits_for: UUID | None = None
    call: Call | None = None
    since: datetime | None = None


Sender = Callable[[Call], str | None]
"""Send one call: None when GitHub took it or may have taken it, `UNSENT` when it provably wrote nothing and may be sent
again, else the reason of GitHub's refusal (`REFUSED`, `UNWRITABLE`)."""
SENDER: list[Sender | None] = [None]
"""The hub's sender (`merging.jobs.wire`); None: this hub cannot write a head."""


def applies(row: tuple[Any, ...]) -> bool:
    """Whether the rule reaches the request at all (module docstring, "For which"), without a statement."""
    automatic = row[8] is None and row[9] in requests.AUTOMATIC and row[9] != requests.OUTSIDE
    return automatic and row[5] not in basestate.RELEASE


def said(call: Call) -> dict[str, int | str]:
    """What the audit row of a base merge names beside the request (`contracts/audit/pr.merge_request.json`)."""
    return {"head_sha": call.head_sha, "base_tip": call.base_tip, "base_round": call.round}


def _stale(state: basestate.Known, tip: str | None, tip_at: datetime | None, read: datetime, merged: Any) -> bool:
    """The kept state is older than the base the hub knows: the hub merged into the base since, or the reader saw
    another tip after it. A state read after the hub's row of the branch is the newer word."""
    if merged is not None and read < merged:
        return True
    return tip is not None and tip != state.tip and (tip_at is None or read <= tip_at)


def _reread(connection: Connection, pull: UUID, now: datetime) -> None:
    connection.execute(_REREAD, (now, pull, now))


def _own(connection: Connection, pull: UUID, state: basestate.Known) -> int:
    """The count of the base merge the head is, 0 for a head somebody pushed: a merge of a commit of the base (its
    second parent is the merge base) into a head the hub sent a call for. The judged tip says nothing, since GitHub
    merges the tip of the moment of the call; somebody else's merge of the base into that same head counts alike."""
    if len(state.parents) != 2 or state.parents[1] != state.merge_base:
        return 0
    found = connection.execute(_TAKES, (pull, state.parents[0])).fetchall()
    return max((int(each[2]) for each in found if each[3] == "sent"), default=0)


def made(connection: Connection, repo_id: UUID, number: int, head: str) -> bool:
    """Whether the hub made this head of the pull request by taking the base in: the kept parents of exactly the head
    are the head of a call it sent and a commit of the base (`_own`). Its light checks are then the hub's own matter,
    also where a lost start is a person's elsewhere (`prflow.plan.BASE_MERGE`). False while the parents are not
    read."""
    return connection.execute(_MADE, {"repo": repo_id, "number": number, "head": head}).fetchone() is not None


def _busy(connection: Connection, repo_id: UUID, number: int, pull: UUID, head: str) -> bool:
    """Somebody else works on the head (module docstring, "Never beside somebody else's work")."""
    from agent_hub.autofix import store as autofix  # noqa: PLC0415 - its imports reach the merging area

    values = (repo_id, number, list(requests.OWNING_ROLES), list(PENDING), list(WRITES_HEAD))
    writes = connection.execute(_SESSION, values).fetchone()
    if bool(cast(tuple[bool], writes)[0]):
        return True
    return autofix.repairing(connection, pull, head, conflict=True)


def _before(connection: Connection, row: tuple[Any, ...], pull: UUID, own: frozenset[str] | None, now: datetime) -> Any:
    """The oldest row that holds the place for a pull request with a file of this one, None when there is none or this
    one holds the place longer; a pull request without a kept list shares with every other."""
    keys = {"org": row[1], "repo": row[3], "base": row[5], "now": now, "limit": PLACES_READ}
    for ident, holder, theirs in connection.execute(_PLACES, keys).fetchall():
        if holder == pull:
            return None
        if own is None or theirs is None or not own.isdisjoint(theirs):
            return ident
    return None


def _end(connection: Connection, pull: UUID, reason: str, now: datetime) -> Found:
    """The request ends with `reason` (`ENDS`): the hub does nothing more for the head, so its place is free at once and
    the guard of open pull requests may tell a session (`leads`)."""
    connection.execute(_FREED, (now, pull, now, now))
    return Found(reason)


def _over(since: datetime, now: datetime) -> bool:
    return now - since >= timedelta(seconds=HELD_SECONDS)


def _unread(connection: Connection, pull: UUID, reason: str, since: datetime, now: datetime) -> Found:
    """The state of the head does not say what the base changed: it is read again, for `HELD_SECONDS` at most."""
    if _over(since, now):
        return _end(connection, pull, UNKNOWN, now)
    _reread(connection, pull, now)
    return Found(reason, since=since)


def judge(connection: Connection, row: tuple[Any, ...], now: datetime) -> Found | None:
    """What holds the claimed request back before its merge write (module docstring), None when the merge follows. An
    ordered base merge is written here, in the caller's transaction (`_order`)."""
    keys = {"request": row[0], "org": row[1], "repo": row[3], "number": row[4]}
    found = connection.execute(_STATE, keys).fetchone()
    if found is None or not basestate.covers(found[1], str(row[5])):
        return None
    pull, _author, tip, tip_at, kept, read, fork, merged, repo_id, begun = found
    state, since = basestate.known(kept), begun or now
    if state is None or _stale(state, tip, tip_at, read, merged):
        # none kept: facts of a build from before this rule, or none of this head; they are built once more
        reason = UNREAD if state is None and kept is not None else policy.FACTS_PENDING
        return _unread(connection, pull, reason, since, now)
    count = _own(connection, pull, state)
    if count and not state.verified:
        return _end(connection, pull, UNVERIFIED, now)
    before = _before(connection, row, pull, state.paths, now)
    if before is not None or not state.common:
        return None if before is None else Found(PLACE, waits_for=before)
    if fork or SENDER[0] is None:
        return _end(connection, pull, UNWRITABLE, now)
    return _order(connection, row, state, now, pull=pull, repo_id=repo_id, count=count, since=since)


def _order(
    connection: Connection,
    row: tuple[Any, ...],
    state: basestate.Known,
    now: datetime,
    *,
    pull: UUID,
    repo_id: UUID,
    count: int,
    since: datetime,
) -> Found:
    """Order the base merge of the head, or say why not: one call per head and base tip, `ROUNDS` in a row, and nobody
    else at work on it. The wait for a call GitHub takes begins with the first one of the head."""
    head = str(row[6])
    takes = connection.execute(_TAKES, (pull, head)).fetchall()
    same = next((each for each in takes if each[1] == state.tip), None)
    if same is not None and same[3] == "sent":
        return Found(UNCONFIRMED, waits_for=same[0])
    if same is not None and same[3] == "refused":
        return _end(connection, pull, str(same[4]), now)
    before = max([count, *(int(each[2]) for each in takes if each[3] != "unsent")])
    unsent = any(each[3] == "unsent" for each in takes)
    if before >= ROUNDS or (unsent and _over(since, now)):
        return _end(connection, pull, ROUNDS_DONE if before >= ROUNDS else NOT_SENT, now)
    if _busy(connection, repo_id, int(row[4]), pull, head):
        return _end(connection, pull, OCCUPIED, now) if _over(since, now) else Found(BUSY, since=since)
    made = int(same[2]) if same is not None else before + 1
    values = {
        "id": UUID(uuid7(int(now.timestamp() * 1000))),
        "org": row[1],
        "pull": pull,
        "request": row[0],
        "repo": row[3],
        "number": row[4],
        "base": row[5],
        "head": head,
        "tip": state.tip,
        "merge_base": state.merge_base,
        "common": list(state.common),
        "own": None if state.paths is None else sorted(state.paths),
        "round": made,
        "now": now,
        "until": now + timedelta(seconds=HELD_SECONDS),
    }
    ordered = connection.execute(_INSERT, values).fetchone()
    ident = cast(tuple[UUID], ordered)[0]  # one request of a base runs at a time: nobody else ordered meanwhile
    call = Call(ident, str(row[1]), str(row[3]), int(row[4]), head, state.tip, made)
    return Found(TAKING, waits_for=ident, call=call, since=since if unsent else now)


def settle(connection: Connection, request: UUID, call: Call, refused: str | None, now: datetime) -> str:
    """Record the answer to a sent base merge; the reason the request has now. An answer that says nothing leaves both
    rows as they are: the new head ends the request, or the wait does. A refusal of GitHub ends the request `refused`
    with its reason, and the facts are read again, so a conflict GitHub found reaches the order that fixes it."""
    if refused is None:
        return TAKING
    if refused == UNSENT:
        connection.execute(_SETTLED, ("unsent", UNSENT, call.id))
        done = connection.execute(_AGAIN, (UNSENT, now, now, now, request, call.id)).fetchone()
        if done is not None:
            requests.audit(connection, done, "requeued", now=now, actor=None, said=said(call))
        return UNSENT
    connection.execute(_SETTLED, ("refused", refused, call.id))
    connection.execute(
        "UPDATE hub.core_pull SET changed_at = %s WHERE id = (SELECT pull_id FROM hub.base_take WHERE id = %s)",
        (now, call.id),
    )
    done = connection.execute(_ENDED, (refused, refused, now, now, request, call.id)).fetchone()
    if done is not None:
        requests.audit(connection, done, "refused", now=now, actor=None, result="denied", said=said(call))
        return refused
    waiting = connection.execute(_HIDES, (now, now, request, call.id)).fetchone()
    if waiting is not None:  # else a cancel or a person's request ended it during the call
        requests.audit(connection, waiting, "requeued", now=now, actor=None, said=said(call))
    return refused


_TAKEN_IN = (
    "SELECT EXISTS (SELECT 1 FROM hub.base_take t JOIN hub.core_pull p ON p.id = t.pull_id WHERE t.pull_id = %(pull)s"
    " AND " + holds("%(now)s::timestamptz") + ") OR EXISTS (SELECT 1 FROM hub.merge_request m WHERE m.org_id = %(org)s"
    " AND m.repo = %(repo)s AND m.number = %(number)s AND m.state = 'queued' AND m.reason = ANY(%(waits)s))"
)


def leads(connection: Connection, *, org: UUID, repo: str, number: int, pull: UUID, now: datetime) -> bool:
    """Whether the hub itself brings the pull request forward now: a base merge of it holds the place, or its request
    waits for one, for a session or for a read. The guard of open pull requests then wakes no session
    (`agent_hub.openpulls.store`). Not with `UNCONFIRMED`, where the hub does nothing more until something moves."""
    keys = {"pull": pull, "org": org, "repo": repo.lower(), "number": number, "now": now}
    keys["waits"] = sorted(WAITS - {UNCONFIRMED})
    return bool(cast(tuple[bool], connection.execute(_TAKEN_IN, keys).fetchone())[0])
