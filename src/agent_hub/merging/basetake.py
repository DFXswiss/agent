"""The hub takes the base into a finished pull request (ADR-1660 section 4, "The base is taken in"): what the merge
executor asks right before its merge write, after every other check held (`executor._based`).

**When** (`judge`). The light checks of a head saw the base as the head contains it. Where the base changed at least one
file since then that the pull request changes too, they do not hold for the pull request's own files: the hub merges the
base into the head at GitHub (`PUT .../update-branch` with the judged head as `expected_head_sha`), the light checks of
the new head start as after every push, and auto-merge asks for that head as for every finished one. Without such a file
the merge follows as before. What the base changed is the kept fact `basestate.KEY`; the executor reads nothing at
GitHub (KONZEPT E-93). A state older than the base the hub knows (`_stale`) is read again, and an unread one is never
taken for either answer: the request waits with `UNREAD`.

**For which** (`applies`, `basestate.COVERED`). Requests of the hub's own automatic paths in the core repositories, for
pull requests the platform itself or a merge owner opened, into a base that is no release branch. A person's request is
never held here.

**Place** (`holds`). A row of `hub.base_take` holds the place of its base for `HELD_SECONDS` at most, and only while its
pull request is open, no draft and its new head has no failed check and is still the base merge: another push frees it
with the next build. A waiting request whose pull request changes one of the files of that pull request waits with
`PLACE`; every other one goes on. The older row goes first, so two pull requests never wait for each other. The waiting
ones cost no statement: the row they wait for (`waits_for`) leaves them out of the executor's pass (`left_out`).

**Line** (`_before`, `IN_LINE`). The requests that waited with `PLACE` stand in line by when each first did
(`place_since`). A request waits behind the first one ahead of it that changes one of its files, also where no row holds
the place at that moment, so a later request never takes the place an earlier one waits for. A pull request that holds
the place itself waits for nobody. **Its turn comes at `place_until` at the latest**: `HELD_SECONDS` after the first
wait, and as long after the turn of each one ahead of it in line, so two of them never get their turn at once. Then the
request passes whoever holds the place and takes its turn beside it. A freeze or a missing writer claims no request:
then several may be late at the first pass afterwards, and they go in the order of the line as well. One that lets an
earlier one go first gets a new `place_until`; only those ahead of it can cause that, and one whose facts do not come
within `HELD_SECONDS` no more.

**During a freeze or without a writer** the executor claims no request, yet a wait ends all the same: `OVERDUE` finds
those that lasted `HELD_SECONDS` and still go on, and they end with the reason `judge` would end them with
(`executor._settle_overdue`), each judged once more under the lock of its base (`OVERDUE_NOW`). Asked only while a
request waits (`basewait.asks`).

**Once** (`_order`). The row is written, and the request put back to wait for it, in a transaction that commits before
the call; no lock and no claim is held during the call. So a crash, a restart or a lost answer leaves a row that says
the call may have been made: it is never made again for that head and base tip. The new head the reader sees ends the
request `stale_head`, which tells nobody. After `CONFIRM_SECONDS` without one the request says so (`UNCONFIRMED`) and
waits until the head or the base moves, `HELD_SECONDS` from the order at most; then it ends `LOST`. Only a call that
provably wrote nothing (`unsent`) is made again.

**Checked again right before the send** (`stopped`). The provider mints a token first, and meanwhile the pull request
may be retargeted, the request cancelled or another one take its place. So once the token is there the executor judges
the request again (`executor._take_lost`, the mechanism of the merge write: `policy.ProofLost`), also whether the facts
kept by now still name a common file, and marks the row used (`sent_at`) in the same transaction: one row allows one
send. Whatever no longer holds sends nothing: the row is
`unsent` with its reason and the request is judged from the start (`withdraw`). Between that commit and GitHub taking
the call the hub can stop nothing more; `expected_head_sha` still refuses a head that moved, and the request then ends
`MOVED`, as every one whose head is another one by now: also where that head is the hub's own merge of a call whose
answer was lost and whose push event is late.

**Bounds**. At most `ROUNDS` in a row until somebody pushes: a head that is the hub's own base merge carries the count
of the one before (`_own`). After the last one the pull request is not merged on the old result: it ends `ROUNDS_DONE`.
A base merge whose commit GitHub did not verify is never merged (`UNVERIFIED`). GitHub merges the tip of the moment of
the call, which may be newer than the judged one, so the hub's merge is known by its first parent, never by the tip.
A request waits `HELD_SECONDS` at most (`base_since`) for a state that does not read (`UNKNOWN`), for somebody else's
work (`OCCUPIED`) or for a call GitHub takes (`NOT_SENT`); then it ends with that reason, and the guard of open pull
requests may tell a session. A state that is only older than the base counts as unread once it was itself read that
long ago.

**Never beside somebody else's work** (`_busy`): not while a push or a rebase stands for a task that works on the pull
request, nor while an order to fix its conflict does (`autofix.store.repairing`, under the same lock). The parameters of
an operation are sealed for the hub, so a push of that task to another repository counts too, within the bound above.
The request is due again as soon as that work ended (`session_over`), and whatever ends it or frees a place begins the
executor's next pass while a request waits (`agent_hub.merging.basewait`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, LiteralString, cast
from uuid import UUID

import psycopg

from agent_hub.automerge import basestate
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import is_release, policy, requests

Connection = psycopg.Connection[Any]
TAKING = "base_taking"
PLACE = requests.PLACE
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
LOST = "base_lost"
ENDS = requests.BASE_ENDS
"""The reasons a request ends `refused` with here: each refuses exactly the head (`automerge.store.HEAD_REFUSALS`)."""
assert frozenset({ROUNDS_DONE, UNWRITABLE, UNVERIFIED, REFUSED, UNKNOWN, OCCUPIED, NOT_SENT, LOST}) == ENDS
UNSENT = "writer_unavailable"
"""The reason of a request whose base merge provably wrote nothing and is sent again (`executor.UNWRITTEN` alike)."""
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
    of the new head say that it is not a merge of a commit of the base into the row's head (`_own`): a push onto that
    head with the one parent frees the place as any other. A new head without facts holds until they are there."""
    state: LiteralString = "f.facts -> '" + basestate.KEY + "'"
    return (
        "t.state = 'sent' AND t.held_until > " + now + " AND " + OPEN_PULL + " AND p.base = t.base"
        " AND CASE WHEN p.head_sha = t.head_sha THEN t.taken_at > " + now + " - interval '10 minutes'"
        " ELSE p.ci <> 'failure' AND COALESCE((SELECT jsonb_array_length(" + state + " -> 'parents') = 2"
        " AND " + state + " -> 'parents' ->> 0 = t.head_sha"
        " AND " + state + " -> 'parents' ->> 1 = " + state + " ->> 'merge_base'"
        " FROM hub.core_pull_facts f WHERE f.repo_id = p.repo_id AND f.number = p.number"
        " AND f.head_sha = p.head_sha), true) END"
    )


_TIP_NOW: LiteralString = (
    "COALESCE((SELECT b.head_sha FROM hub.core_branch b WHERE b.repo_id = p.repo_id AND b.name = t.base"
    " AND b.unlisted_at IS NULL), (SELECT f.facts -> '" + basestate.KEY + "' ->> 'tip' FROM hub.core_pull_facts f"
    " WHERE f.repo_id = p.repo_id AND f.number = p.number AND f.head_sha = p.head_sha), t.base_tip)"
)
"""Where the base of the row `t` of the pull request `p` is now: where the hub's row of the branch has it, without a
listed row where the kept facts of the head saw it, and unmoved where neither says."""


LINED = frozenset({PLACE, UNREAD, policy.FACTS_PENDING})
"""The reasons a request stands in line with (`IN_LINE`)."""
IN_LINE: LiteralString = (
    "hub.merge_request a JOIN hub.core_repo r ON r.org_id = a.org_id AND r.full_name = a.repo"
    " AND r.unlisted_at IS NULL AND r.coordinated JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = a.number"
    " AND p.base = a.base AND p.head_sha = a.head_sha AND " + OPEN_PULL + " WHERE a.state = 'queued'"
    " AND a.place_since IS NOT NULL AND a.reason IN ('" + PLACE + "', '" + UNREAD + "', '" + policy.FACTS_PENDING + "')"
)
"""The requests `a` that stand in line (module docstring, "Line"): one waited with `PLACE` and still does, or waits for
the facts that say what the base changed meanwhile, which follow by themselves. One that waits for somebody else's work
or whose base merge is ordered holds nobody here, nor does one whose pull request moved on."""


def left_out(now: LiteralString) -> LiteralString:
    """Whether the queued request `q` still waits for the row it names: `PLACE` until its own time in line is over
    (`place_until`) and while the row holds the place or the request ahead stands in line (`IN_LINE`), `TAKING` until
    the new head is there or `CONFIRM_SECONDS` passed, `UNCONFIRMED` until the head or the base moves (`_TIP_NOW`) or
    `HELD_SECONDS` passed since the order. By the primary keys of `hub.base_take`, `hub.merge_request` and
    `hub.core_pull`, the unique names of the repository and the branch and the key of the facts, and only for a request
    that names a row."""
    return (
        "q.waits_for IS NOT NULL AND CASE WHEN q.reason = '" + PLACE + "' THEN COALESCE(q.place_until > " + now + ", "
        "false) AND (EXISTS (SELECT 1 FROM hub.base_take t JOIN hub.core_pull p ON p.id = t.pull_id"
        " WHERE t.id = q.waits_for AND " + holds(now) + ") OR EXISTS (SELECT 1 FROM " + IN_LINE + ""
        " AND a.id = q.waits_for)) ELSE EXISTS (SELECT 1 FROM hub.base_take t JOIN hub.core_pull p ON p.id = t.pull_id"
        " WHERE t.id = q.waits_for AND CASE q.reason WHEN '" + TAKING + "'"
        " THEN t.state = 'sent' AND p.state = 'open' AND p.head_sha = t.head_sha AND t.taken_at > " + now + ""
        " - interval '10 minutes' WHEN '" + UNCONFIRMED + "' THEN p.state = 'open' AND p.head_sha = t.head_sha"
        " AND t.taken_at > " + now + " - interval '30 minutes' AND t.base_tip = " + _TIP_NOW + " ELSE false END) END"
    )


def session_over() -> LiteralString:
    """Whether nobody else works any more on the head the queued request `q` waits for with `BUSY` (`_busy`, in one
    statement and without its lock): no operation of a task that works on the pull request may write the head, and no
    order to fix it stands. Probed only for a request that waits so."""
    owning, pending, writes = (
        ", ".join(f"'{each}'" for each in names) for names in (requests.OWNING_ROLES, PENDING, WRITES_HEAD)
    )
    return (
        "CASE WHEN q.reason = '" + BUSY + "' THEN NOT EXISTS (SELECT 1 FROM hub.core_repo r JOIN hub.core_pull p"
        " ON p.repo_id = r.id AND p.number = q.number WHERE r.org_id = q.org_id AND r.full_name = q.repo"
        " AND r.unlisted_at IS NULL AND r.coordinated AND (EXISTS (SELECT 1 FROM hub.core_pull_task ct"
        " JOIN hub.operation o ON o.task_id = ct.task_id WHERE ct.repo_id = p.repo_id AND ct.number = p.number"
        " AND (ct.source = 'title' OR ct.role IN (" + owning + ")) AND o.state IN (" + pending + ")"
        " AND o.type IN (" + writes + ")) OR EXISTS (SELECT 1 FROM hub.pr_fix x"
        " WHERE x.pull_id = p.id AND x.head_sha = p.head_sha AND x.state IN ('ordered', 'handed', 'taken')"
        " AND x.cleared_at IS NULL))) ELSE false END"
    )


UNCLEAR_ENDS: LiteralString = (
    "'unclear', 'read_failed', 'lease_expired', 'merge_unconfirmed', 'merge_unconfirmed_workflows'"
)
"""The reasons a request waits with whose merge GitHub may have made without an answer (`executor.UNCLEAR` and the
others of the executor)."""


def _merged_into(request: LiteralString) -> LiteralString:
    """The hub's newest merge into the base of the pull request `p` of the repository `r` (`merge_request_merged_base`)
    or, where it is newer, the last change of another request than `request` whose write into it may have merged
    without an answer (`merge_request_queued`): GitHub's push may come late. Such a request still counts once its retry
    went back without a writer (`UNSENT`), which may come before any read of GitHub (`executor._retried`), and where a
    person's request took its place (an attempt without a reason, `requests._TRIED`). Every other wait follows a read
    of GitHub that found no merge, and counting its looks would make the facts of the others old without end."""
    return (
        "GREATEST((SELECT m.ended_at FROM hub.merge_request m WHERE m.org_id = r.org_id"
        " AND m.repo = r.full_name AND m.base = p.base AND m.state = 'merged' ORDER BY m.ended_at DESC LIMIT 1),"
        " (SELECT max(m.updated_at) FROM hub.merge_request m WHERE m.org_id = r.org_id AND m.repo = r.full_name"
        " AND m.base = p.base AND m.state = 'queued' AND m.attempts > 0"
        " AND (m.reason IS NULL OR m.reason IN (" + UNCLEAR_ENDS + ", '" + UNSENT + "'))"
        " AND m.id <> " + request + "))"
    )


ANY_WAIT = (
    "SELECT EXISTS (SELECT 1 FROM hub.merge_request WHERE state = 'queued'"
    " AND (waits_for IS NOT NULL OR base_since IS NOT NULL)"
    " AND reason IN (" + ", ".join(f"'{each}'" for each in (*sorted(WAITS), policy.FACTS_PENDING, UNSENT)) + "))"
)
"""Whether a request waits for the base, also one another process put back (`basewait.asks`, `basewait.learn`). One that
waits with another reason by now, as for the end of a freeze, is none, whatever mark an earlier wait left on it."""
_UNREAD_NOW: LiteralString = "q.reason IN ('" + UNREAD + "', '" + policy.FACTS_PENDING + "')"
_NO_TIP: LiteralString = "k.facts -> '" + basestate.KEY + "' ->> 'tip' IS NULL"
_CALLED: LiteralString = "q.reason IN ('" + TAKING + "', '" + UNCONFIRMED + "')"
_OLD: LiteralString = (
    "(SELECT CASE WHEN q.base_since <= %(since)s AND NOT " + _CALLED + " AND NOT " + _NO_TIP + ""
    " THEN COALESCE(k.source_read_at < " + _merged_into("q.id") + ""
    " OR (b.head_sha <> k.facts -> '" + basestate.KEY + "' ->> 'tip'"
    " AND (b.read_at IS NULL OR k.source_read_at <= b.read_at)), false) ELSE false END AS old OFFSET 0) o"
)
"""Whether the kept state `k` is older than the base the hub knows (`_stale`), read once per request whose wait ran out
(`OFFSET 0` keeps the planner from repeating it)."""
_UNUSABLE: LiteralString = "(" + _NO_TIP + " OR (o.old AND k.source_read_at <= %(since)s))"
"""The kept state `k` does not read, or it is old and was read `HELD_SECONDS` ago or earlier: a base that moved just now
makes a good state old only until the reader's next build (`judge` alike)."""
_HOLDS_BACK: LiteralString = (
    "(" + _UNUSABLE + " OR (NOT o.old AND k.facts -> '" + basestate.KEY + "' -> 'common' <> '[]'::jsonb))"
)
"""The kept state `k` still holds the request back: it cannot be used, or it is the newest word and names a common
file."""
_RAN_OUT: LiteralString = (
    "SELECT q.id, q.org_id, q.repo, q.base, q.reason, p.id, CASE WHEN " + _CALLED + " THEN '" + LOST + "'"
    " WHEN " + _UNUSABLE + " THEN '" + UNKNOWN + "' WHEN q.reason = '" + BUSY + "' THEN '" + OCCUPIED + "'"
    " ELSE '" + NOT_SENT + "' END FROM hub.merge_request q"
    " JOIN hub.core_repo r ON r.org_id = q.org_id AND r.full_name = q.repo AND r.unlisted_at IS NULL AND r.coordinated"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = q.number AND p.state = 'open' AND p.head_sha = q.head_sha"
    " LEFT JOIN hub.core_pull_facts k ON k.repo_id = p.repo_id AND k.number = p.number AND k.head_sha = p.head_sha"
    " LEFT JOIN hub.core_branch b ON b.repo_id = r.id AND b.name = p.base AND b.unlisted_at IS NULL"
    " LEFT JOIN hub.base_take t ON t.id = q.waits_for CROSS JOIN LATERAL " + _OLD + ""
    " WHERE q.state = 'queued' AND q.enqueued_at IS NULL AND q.person_act IS NULL"
    " AND ((%(orgs)s::uuid[] IS NOT NULL AND NOT q.org_id = ANY(%(orgs)s::uuid[])) OR EXISTS (SELECT 1"
    " FROM hub.merge_freeze z WHERE z.org_id = q.org_id AND z.frozen))"
    " AND CASE WHEN " + _CALLED + " THEN t.state = 'sent' AND t.taken_at <= %(since)s"
    " WHEN " + _UNREAD_NOW + " THEN q.base_since <= %(since)s AND " + _UNUSABLE + ""
    " WHEN q.reason = '" + BUSY + "' THEN q.base_since <= %(since)s AND " + _HOLDS_BACK + ""
    " AND NOT " + session_over() + ""
    " WHEN q.reason = '" + UNSENT + "' THEN q.base_since <= %(since)s AND " + _HOLDS_BACK + ""
    " ELSE false END"
)
OVERDUE = _RAN_OUT + " ORDER BY q.created_at, q.id LIMIT %(limit)s"
"""The requests whose wait for the base lasted `HELD_SECONDS` and still goes on, of an organization no pass claims them
for: one that is frozen, or one the writer cannot write for now (`orgs` names those it can, None for every one). With
the pull request and the reason `judge` would end them with. What a request waited for and no longer does leaves it
queued as every other one: work that ended, a state that reads, one without a common file, a head that moved. A call
whose answer was lost ends also where the base moved meanwhile: no pass can order the next one, so nothing more comes
of it here. A request whose merge write, not its base merge, waits for a writer (`UNSENT` without `base_since`,
`_SAID`) is none of them. Asked only while a request waits (`executor._settle_overdue`); the queued requests
(`merge_request_queued`) and unique keys."""
_SAID = "UPDATE hub.merge_request SET base_since = NULL WHERE id = %s AND base_since IS NOT NULL"
"""The base holds the claimed request no more (`_unheld`): its wait is over, and a later one begins anew."""
STILL = f"SELECT {requests.COLUMNS} FROM hub.merge_request WHERE id = %s AND state = 'queued' FOR UPDATE SKIP LOCKED"
"""One of them while it is queued, locked for its end."""
OVERDUE_NOW = _RAN_OUT + " AND q.id = %(request)s"
"""The same question once more for the one request `STILL` locked, under the lock of its base: since `OVERDUE` found it
the facts may have been built anew, the freeze may be over or the request may wait for something else, so only this
answer decides whether it ends and with which reason."""
_STATE = (
    "SELECT p.id, " + basestate.COVERED + ", b.head_sha, b.read_at, f.facts -> '" + basestate.KEY + "',"
    " f.source_read_at, f.facts -> 'fork' = 'true'::jsonb, " + _merged_into("%(request)s") + ", p.repo_id,"
    " (SELECT q.base_since FROM hub.merge_request q WHERE q.id = %(request)s), p.draft,"
    " (SELECT q.place_since FROM hub.merge_request q WHERE q.id = %(request)s),"
    " (SELECT q.place_until FROM hub.merge_request q WHERE q.id = %(request)s)"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " LEFT JOIN hub.core_branch b ON b.repo_id = r.id AND b.name = p.base AND b.unlisted_at IS NULL"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = r.id AND f.number = p.number AND f.head_sha = p.head_sha"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""Whether the rule reaches the pull request (`basestate.COVERED`), the tip of the base the hub knows, the kept
state of the head and the hub's newest merge into the base (`_merged_into`). Then since when the request waits
(`HELD_SECONDS`), whether the pull request is a draft, and since and until when the request stands in line (module
docstring, "Line"): unique keys, at most one row."""
_TAKES = (
    "SELECT id, base_tip, round, state, reason, taken_at, sent_at FROM hub.base_take"
    " WHERE pull_id = %s AND head_sha = %s"
)
"""The base merges ordered for one head: a prefix of `base_take_once`, at most `ROUNDS` rows and those of the calls
that wrote nothing, one per base tip within `HELD_SECONDS`."""
_PLACES = (
    "SELECT t.id, t.pull_id, t.own, t.taken_at, m.place_since, m.id FROM hub.base_take t"
    " JOIN hub.core_pull p ON p.id = t.pull_id LEFT JOIN hub.merge_request m ON m.id = t.request_id"
    " WHERE t.org_id = %(org)s AND t.repo = %(repo)s AND t.base = %(base)s AND " + holds("%(now)s::timestamptz") + ""
    " ORDER BY t.taken_at, t.id LIMIT %(limit)s"
)
"""The rows that hold a place of the base, the oldest first (`base_take_place`), each with the request it was ordered
for and since when that one stood in line (primary key)."""
_AHEAD = (
    "SELECT a.id, (SELECT f.facts -> '" + basestate.KEY + "' FROM hub.core_pull_facts f WHERE f.repo_id = p.repo_id"
    " AND f.number = p.number AND f.head_sha = p.head_sha), a.place_until, a.reason = '" + PLACE + "'"
    " OR COALESCE(a.base_since, a.facts_since) > %(now)s::timestamptz - interval '30 minutes' FROM " + IN_LINE + ""
    " AND a.org_id = %(org)s"
    " AND a.repo = %(repo)s AND a.base = %(base)s AND a.id <> %(request)s AND (%(since)s::timestamptz IS NULL"
    " OR (a.place_since, a.id) < (%(since)s::timestamptz, %(request)s::uuid))"
    " ORDER BY a.place_since, a.id LIMIT %(limit)s"
)
"""The requests ahead in line (`IN_LINE`) of one that stands there since `since`, every one of the base for a request
that does not stand there yet, the first ones first, each with the kept state of its head, its `place_until` and
whether a late one lets it go first: it waits with `PLACE`, or for its facts since less than `HELD_SECONDS`. Among the
queued requests of the base (`merge_request_queued`)."""
_SESSION = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.operation o ON o.task_id = ct.task_id"
    " WHERE ct.repo_id = %s AND ct.number = %s AND (ct.source = 'title' OR ct.role = ANY(%s)) AND o.state = ANY(%s)"
    " AND o.type = ANY(%s))"
)
"""Whether a task that works on the pull request (`requests.OWN`), not one that only read it or commented on it, has an
operation that may write its head."""
_REREAD = "UPDATE hub.core_pull SET changed_at = %s WHERE id = %s AND (changed_at IS NULL OR changed_at < %s)"
"""The kept facts of the pull request are older than its newest change now, so the reader builds them again before
anything is decided on them (`hubfacts.fresh`, as `executor._BASE_MOVED`). Always in a transaction of its own
(`reread`)."""
_INSERT = (
    "INSERT INTO hub.base_take (id, org_id, pull_id, request_id, repo, number, base, head_sha, base_tip, merge_base,"
    " common, own, round, state, taken_at, held_until) VALUES (%(id)s, %(org)s, %(pull)s, %(request)s, %(repo)s,"
    " %(number)s, %(base)s, %(head)s, %(tip)s, %(merge_base)s, %(common)s, %(own)s, %(round)s, 'sent', %(now)s,"
    " %(until)s) ON CONFLICT (pull_id, head_sha, base_tip) DO UPDATE SET state = 'sent', reason = NULL,"
    " request_id = EXCLUDED.request_id, base = EXCLUDED.base, merge_base = EXCLUDED.merge_base,"
    " common = EXCLUDED.common, own = EXCLUDED.own, round = EXCLUDED.round, taken_at = EXCLUDED.taken_at,"
    " held_until = EXCLUDED.held_until, sent_at = NULL WHERE hub.base_take.state = 'unsent' RETURNING id"
)
"""Order the call: a new row, or the one whose call provably wrote nothing, with what was judged now."""
_WAITING = (
    f"SELECT {requests.COLUMNS} FROM hub.merge_request WHERE id = %s AND state = 'queued' AND reason = '{TAKING}'"
    " AND waits_for = %s FOR UPDATE"
)
"""The request that still waits for its own call (`waiting`): neither cancelled nor ended nor replaced."""
_USED = (
    "UPDATE hub.base_take t SET sent_at = %(now)s FROM hub.core_pull p WHERE t.id = %(id)s AND t.state = 'sent'"
    " AND t.sent_at IS NULL AND t.taken_at = %(at)s AND p.id = t.pull_id AND " + OPEN_PULL + ""
    " AND p.head_sha = t.head_sha AND p.base = t.base RETURNING t.id"
)
"""Mark the row used right before the send (`stopped`): only the row of exactly this order, once, and only while its
pull request is open, no draft and has the ordered head and base."""
_SETTLED = (
    "UPDATE hub.base_take SET state = %s, reason = %s WHERE id = %s AND state = 'sent' AND taken_at = %s RETURNING id"
)
"""Settle the row of exactly this order: a later order of the same row is another call's."""
_FREED = (
    "UPDATE hub.base_take SET held_until = %s WHERE pull_id = %s AND state = 'sent' AND held_until > %s"
    " AND taken_at < %s"
)
"""Give the place of a pull request free (`_end`)."""
_ENDED = (
    "UPDATE hub.merge_request SET state = 'refused', reason = %s, blockers = ARRAY[%s::text], waits_for = NULL,"
    f" updated_at = %s, ended_at = %s WHERE id = %s AND state = 'queued' AND reason = '{TAKING}' AND waits_for = %s"
    f" AND attempts = 0 RETURNING {requests.COLUMNS}"
)
_HIDES = (
    "UPDATE hub.merge_request SET reason = 'merge_unconfirmed', waits_for = NULL, updated_at = %s,"
    " unconfirmed_at = coalesce(unconfirmed_at, %s) WHERE id = %s AND state = 'queued'"
    f" AND reason = '{TAKING}' AND waits_for = %s RETURNING {requests.COLUMNS}"
)
"""A request with an attempt before may hide a merge, so it is never recorded `refused` (`executor._hides`): it waits
for the hub's facts, and the next request of the head ends with the reason the row keeps."""
_AGAIN = (
    "UPDATE hub.merge_request SET reason = %(reason)s, waits_for = NULL, updated_at = %(now)s, looked_at = %(looked)s,"
    f" facts_since = %(now)s, base_since = CASE WHEN %(reason)s::text = '{policy.FROZEN}' THEN NULL ELSE base_since END"
    f" WHERE id = %(request)s AND state = 'queued' AND reason = '{TAKING}' AND waits_for = %(call)s"
    f" RETURNING {requests.COLUMNS}"
)
"""Back to the queue after a call that wrote nothing; `base_since` stays, so such waits end with `NOT_SENT`. Not where a
freeze stopped the call: the request then waits for the end of the freeze, whose time is none GitHub had for the call.
Like the two above only while the request waits for its own call: a cancel after an attempt gave it another reason."""
SUPERSEDED = "superseded"
"""Why a call was not sent whose request or row is no longer the one ordered (`stopped`, `executor._take_lost`)."""
MOVED = "stale_head"
"""GitHub took no call because the head is another one by now: the reason of every request whose head moved."""


@dataclass(frozen=True)
class Call:
    """One ordered base merge (`_order`): what `Sender` sends; `at` the time of the order (`taken_at`)."""

    id: UUID
    org: str
    repo: str
    number: int
    head_sha: str
    base_tip: str
    round: int
    at: datetime
    pull: UUID


@dataclass(frozen=True)
class Found:
    """What `judge` makes of a request that would merge now: it ends `refused` with `reason` (`ENDS`), or it waits with
    it (`waits_for` the row it waits for, with `PLACE` also the request ahead in line, `since` the begin of a wait that
    ends after `HELD_SECONDS`), and `call`, where there is one, is sent once that is committed. `again` is the pull
    request whose facts are read again then (`reread`), `until` a new `place_until` (`_before`)."""

    reason: str
    waits_for: UUID | None = None
    call: Call | None = None
    since: datetime | None = None
    again: UUID | None = None
    until: datetime | None = None


Sender = Callable[[Call, Callable[[], None]], str | None]
"""Send one call, after the check that raises `policy.ProofLost` once everything is ready for the send: None when
GitHub took it or may have taken it, `UNSENT` when it provably wrote nothing and may be sent again,
else the reason of GitHub's refusal (`REFUSED`, `UNWRITABLE`, `MOVED`)."""
SENDER: list[Sender | None] = [None]
"""The hub's sender (`merging.jobs.wire`); None: this hub cannot write a head."""


def applies(row: tuple[Any, ...]) -> bool:
    """Whether the rule reaches the request at all (module docstring, "For which"), without a statement."""
    automatic = row[8] is None and row[9] in requests.AUTOMATIC and row[9] != requests.OUTSIDE
    return automatic and not is_release(str(row[5]))


def said(call: Call) -> dict[str, int | str]:
    """What the audit row of a base merge names beside the request (`contracts/audit/pr.merge_request.json`)."""
    return {"head_sha": call.head_sha, "base_tip": call.base_tip, "base_round": call.round}


def _stale(state: basestate.Known, tip: str | None, tip_at: datetime | None, read: datetime, merged: Any) -> bool:
    """The kept state is older than the base the hub knows: the hub merged into the base since, or the reader saw
    another tip after it. A state read after the hub's row of the branch is the newer word."""
    if merged is not None and read < merged:
        return True
    return tip is not None and tip != state.tip and (tip_at is None or read <= tip_at)


def reread(connection: Connection, pull: UUID, now: datetime) -> None:
    """The reader builds the facts of the pull request again. In a transaction of its own (`executor._reread`): it locks
    the row of the pull request, which others lock after the audit lock, so never in one that audits."""
    connection.execute(_REREAD, (now, pull, now))


def _own(connection: Connection, pull: UUID, state: basestate.Known) -> int:
    """The count of the base merge the head is, 0 for a head somebody pushed: a merge of a commit of the base (its
    second parent is the merge base) into a head the hub sent a call for. The judged tip says nothing, since GitHub
    merges the tip of the moment of the call; somebody else's merge of the base into that same head counts alike. An
    order that was never released for the send (no `sent_at`) is no call, so no head is the hub's by it."""
    if len(state.parents) != 2 or state.parents[1] != state.merge_base:
        return 0
    found = connection.execute(_TAKES, (pull, state.parents[0])).fetchall()
    return max((int(each[2]) for each in found if each[3] == "sent" and each[6] is not None), default=0)


def _busy(connection: Connection, repo_id: UUID, number: int, pull: UUID, head: str) -> bool:
    """Somebody else works on the head (module docstring, "Never beside somebody else's work")."""
    from agent_hub.autofix import store as autofix  # noqa: PLC0415 - its imports reach the merging area

    values = (repo_id, number, list(requests.OWNING_ROLES), list(PENDING), list(WRITES_HEAD))
    writes = connection.execute(_SESSION, values).fetchone()
    if bool(cast(tuple[bool], writes)[0]):
        return True
    return autofix.repairing(connection, pull, head, conflict=True)


def _before(
    connection: Connection,
    row: tuple[Any, ...],
    pull: UUID,
    own: frozenset[str] | None,
    *,
    now: datetime,
    since: datetime | None,
    until: datetime | None,
) -> Found | None:
    """What goes before the request (module docstring, "Place" and "Line"): the oldest row that holds the place for a
    pull request with a file of this one, else the first request ahead in line with one; None when there is neither or
    this pull request holds the place itself. The request ahead whose state does not read holds nobody, since nothing
    says which files it changes.

    A late one (`until` is over) lets go first only who stood ahead of it in line and got its turn since then, or still
    waits for it (`_AHEAD`). A first wait and such a late one get the `until` of the answer."""
    late = until is not None and now >= until
    keys = {"org": row[1], "repo": row[3], "base": row[5], "now": now, "limit": PLACES_READ}
    places = connection.execute(_PLACES, keys).fetchall()
    if any(holder == pull for _ident, holder, *_ in places):
        return None
    first = None
    for ident, _holder, theirs, taken, stood, request in places:
        turned = stood is not None and until is not None and taken >= until and (stood, request) < (since, row[0])
        if _shares(own, theirs) and (turned or not late):
            first = ident
            break
    if first is not None and until is not None and not late:
        return Found(PLACE, waits_for=first)
    turns = [now]
    for ident, kept, turn, goes in connection.execute(_AHEAD, {**keys, "request": row[0], "since": since}).fetchall():
        state = basestate.known(kept)
        if state is None or not _shares(own, state.paths):
            continue
        if first is None and (goes or not late):
            first = ident
        turns.append(turn)  # set together with its place in line
    if first is None:
        return None
    new = max(turns) + timedelta(seconds=HELD_SECONDS) if until is None or late else None
    return Found(PLACE, waits_for=first, until=new)


def _shares(own: frozenset[str] | None, theirs: Iterable[str] | None) -> bool:
    """Whether two pull requests change a common file; one without a kept list shares with every other."""
    return own is None or theirs is None or not own.isdisjoint(theirs)


def free(connection: Connection, pull: UUID, now: datetime) -> None:
    """Give the place of the pull request free."""
    connection.execute(_FREED, (now, pull, now, now))


def _end(connection: Connection, pull: UUID, reason: str, now: datetime) -> Found:
    """The request ends with `reason` (`ENDS`): the hub does nothing more for the head, so its place is free at once and
    the guard of open pull requests may tell a session (`leads`)."""
    free(connection, pull, now)
    return Found(reason)


def _over(since: datetime, now: datetime) -> bool:
    return now - since >= timedelta(seconds=HELD_SECONDS)


def _unread(
    connection: Connection, pull: UUID, reason: str, since: datetime, now: datetime, *, read: datetime | None
) -> Found:
    """The state of the head does not say what the base changed: it is read again, for `HELD_SECONDS` at most. An old
    one (`read`, when it was read; None for one that does not read) ends the request only once it was itself read that
    long ago, as in `OVERDUE`: after a long wait the base may have moved just now."""
    if _over(since if read is None else max(since, read), now):
        return _end(connection, pull, UNKNOWN, now)
    return Found(reason, since=since, again=pull)


def _unheld(connection: Connection, row: tuple[Any, ...], found: tuple[Any, ...] | None) -> None:
    """The base does not hold the claimed request, or not any more (`found` is its `_STATE`): no wait is left that
    `OVERDUE` could end while its merge write waits for a writer. No statement where the request never waited."""
    if found is None or found[9] is not None:
        connection.execute(_SAID, (row[0],))


def _state_of(connection: Connection, row: tuple[Any, ...]) -> tuple[Any, ...] | None:
    """What the hub keeps of the base of the request's pull request now (`_STATE`)."""
    keys = {"request": row[0], "org": row[1], "repo": row[3], "number": row[4], "app": list(basestate.APP)}
    return cast(tuple[Any, ...] | None, connection.execute(_STATE, keys).fetchone())


def judge(connection: Connection, row: tuple[Any, ...], now: datetime) -> Found | None:
    """What holds the claimed request back before its merge write (module docstring), None when the merge follows. An
    ordered base merge is written here, in the caller's transaction (`_order`)."""
    found = _state_of(connection, row)
    if found is None or found[1] is not True:
        _unheld(connection, row, found)
        return None
    pull, _covered, tip, tip_at, kept, read, fork, merged, repo_id, begun, _draft, placed, until = found
    state, since = basestate.known(kept), begun or now
    if state is None or _stale(state, tip, tip_at, read, merged):
        # none kept: facts of a build from before this rule, or none of this head; they are built once more
        reason = UNREAD if state is None and kept is not None else policy.FACTS_PENDING
        return _unread(connection, pull, reason, since, now, read=None if state is None else read)
    count = _own(connection, pull, state)
    if count and not state.verified:
        return _end(connection, pull, UNVERIFIED, now)
    before = _before(connection, row, pull, state.paths, now=now, since=placed, until=until)
    if before is not None:
        return before
    if not state.common:
        _unheld(connection, row, found)
        return None
    return _order(connection, row, state, now, pull=pull, repo_id=repo_id, count=count, since=since, fork=bool(fork))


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
    fork: bool,
) -> Found:
    """Order the base merge of the head, or say why not: a head the hub can write, one call per head and base tip,
    `ROUNDS` in a row, and nobody else at work on it. The wait for a call GitHub takes begins with the first one of the
    head."""
    if fork or SENDER[0] is None:
        return _end(connection, pull, UNWRITABLE, now)
    head = str(row[6])
    takes = connection.execute(_TAKES, (pull, head)).fetchall()
    same = next((each for each in takes if each[1] == state.tip), None)
    if same is not None and same[3] == "sent":  # never made again: its answer was lost, or the new head is on its way
        return _end(connection, pull, LOST, now) if _over(same[5], now) else Found(UNCONFIRMED, waits_for=same[0])
    if same is not None and same[3] == "refused":
        return _end(connection, pull, str(same[4]), now)
    before = max([count, *(int(each[2]) for each in takes if each[3] != "unsent")])
    unsent = any(each[3] == "unsent" for each in takes)
    if before >= ROUNDS or (unsent and _over(since, now)):
        return _end(connection, pull, ROUNDS_DONE if before >= ROUNDS else NOT_SENT, now)
    if _busy(connection, repo_id, int(row[4]), pull, head):
        return _end(connection, pull, OCCUPIED, now) if _over(since, now) else Found(BUSY, since=since)
    made = before + 1  # also on a row used again: calls for other tips may have been sent since its order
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
    call = Call(ident, str(row[1]), str(row[3]), int(row[4]), head, state.tip, made, now, pull)
    return Found(TAKING, waits_for=ident, call=call, since=since if unsent else now)


def waiting(connection: Connection, request: UUID, call: Call) -> tuple[Any, ...] | None:
    """The request as it waits for exactly this call, locked; None once it was cancelled, ended or replaced."""
    return cast(tuple[Any, ...] | None, connection.execute(_WAITING, (request, call.id)).fetchone())


def stopped(connection: Connection, row: tuple[Any, ...], call: Call, now: datetime) -> str | None:
    """Why the ordered call may not be sent now, None once its row is marked used for it (`sent_at`): the last step of
    the check right before the send (module docstring), after the executor's own ones (`executor._take_lost`). The facts
    may have been built anew since the order, so whether the base merge is still needed is judged on them once more."""
    found = _state_of(connection, row)
    if found is None:
        return "pull_unknown"
    pull, covered, tip, tip_at, kept, read, _fork, merged, repo_id, _begun, draft, _placed, _until = found
    state = basestate.known(kept)
    needed = state is not None and bool(state.common) and not _stale(state, tip, tip_at, read, merged)
    if draft or covered is not True or not needed:
        return policy.FACTS_PENDING  # judged again on the next facts, never sent on these
    if _busy(connection, repo_id, int(row[4]), pull, call.head_sha):
        return BUSY
    used = connection.execute(_USED, {"now": now, "id": call.id, "at": call.at}).fetchone()
    return SUPERSEDED if used is None else None


def withdraw(
    connection: Connection, request: UUID, call: Call, reason: str, now: datetime, *, looked: datetime | None
) -> str:
    """Record that an ordered call was not sent because `reason` no longer let it: the row is `unsent` and frees its
    place, and the request, where it still waits for the call, goes back to be judged from the start, as `looked`
    makes it due (`executor._looked`)."""
    if connection.execute(_SETTLED, ("unsent", reason, call.id, call.at)).fetchone() is None:
        return reason
    again = {"reason": reason, "now": now, "looked": looked, "request": request, "call": call.id}
    done = connection.execute(_AGAIN, again).fetchone()
    if done is not None:
        requests.audit(connection, done, "requeued", now=now, actor=None, said=said(call))
    return reason


def settle(connection: Connection, request: UUID, call: Call, refused: str | None, now: datetime) -> str:
    """Record the answer to a sent base merge; the reason the request has now. An answer that says nothing leaves both
    rows as they are: the new head ends the request, or the wait does. A refusal of GitHub ends the request `refused`
    with its reason; the caller had the facts read again before (`reread`)."""
    if refused is None:
        return TAKING
    state = "unsent" if refused == UNSENT else "refused"
    if connection.execute(_SETTLED, (state, refused, call.id, call.at)).fetchone() is None:
        return refused
    if refused == UNSENT:
        again = {"reason": UNSENT, "now": now, "looked": now, "request": request, "call": call.id}
        done = connection.execute(_AGAIN, again).fetchone()
        if done is not None:
            requests.audit(connection, done, "requeued", now=now, actor=None, said=said(call))
        return UNSENT
    done = connection.execute(_ENDED, (refused, refused, now, now, request, call.id)).fetchone()
    if done is not None:
        requests.audit(connection, done, "refused", now=now, actor=None, result="denied", said=said(call))
        return refused
    hides = connection.execute(_HIDES, (now, now, request, call.id)).fetchone()
    if hides is not None:  # else a cancel or a person's request ended it during the call
        requests.audit(connection, hides, "requeued", now=now, actor=None, said=said(call))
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


_PLACE_ENDS = (
    "SELECT min(CASE WHEN p.head_sha = t.head_sha THEN least(t.held_until, t.taken_at + interval '10 minutes')"
    " ELSE t.held_until END) FROM hub.base_take t JOIN hub.core_pull p ON p.id = t.pull_id"
    " WHERE t.pull_id = %(pull)s AND " + holds("%(now)s::timestamptz")
)
"""When the time alone ends the place of a pull request (`holds`), by the unique key of its rows."""


def place_ends(connection: Connection, pull: UUID, now: datetime) -> datetime | None:
    """Until when `leads` holds by the time alone; None without a place: a waiting request ends with a change of it."""
    row = connection.execute(_PLACE_ENDS, {"pull": pull, "now": now}).fetchone()
    return cast(tuple[datetime | None], row)[0]
