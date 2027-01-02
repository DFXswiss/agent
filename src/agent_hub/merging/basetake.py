"""The hub takes the base into a finished pull request (ADR-1660 section 4, "The base is taken in"): what the merge
executor asks right before its merge write, after every other check held (`executor._based`).

**When** (`judge`). The light checks of a head saw the base as the head contains it. Where the base has any commit since
then (`basestate.Known.behind`), whatever files it changed, they never ran against the present base: the hub merges the
base into the head at GitHub (`PUT .../update-branch` with the judged head as `expected_head_sha`), the light checks of
the new head start as after every push, and auto-merge asks for that head as for every finished one. A head that
contains the base merges at once. Where the head stands is the kept fact `basestate.KEY`; the executor reads nothing at
GitHub (KONZEPT E-93). A state older than the base the hub knows (`stale`) is read again, and an unread one is never
taken for either answer: the request waits with `UNREAD`. Where the merge result is checked (`mergecheck.covers`),
that rule decides instead.

**For which** (`applies`, `basestate.COVERED`). Requests of the hub's own automatic paths in the core repositories, for
pull requests the platform itself or a merge owner opened, into a base that is no release branch. Into every other one
(another author, or a base the organization names a release branch) the hub writes nothing: behind its base its request
ends `UNWRITABLE`, it holds no place and nobody up, and one that contains the base merges without waiting for a place,
since nobody would take the base in again for it. A person's request is never held here.

**The same checks again** (`_MISSING`). GitHub lists the checks of a new head one by one, and where the repository names
no required workflow the first green ones look like all. So the hub's own base merge counts as checked only once every
automatic check that was green on the head before it is there again and green: the workflows a push or a pull request
starts, by event and file, and the check runs and statuses of other Apps, by name. Runs somebody started by hand,
statuses of a person and the platform's own checks, which the facts already ask for, are left out. Read from the hub's
mirror of GitHub's deliveries alone, so what the mirror does not hold of the head before is not compared. The request
waits with `policy.FACTS_PENDING` for `HELD_SECONDS` at most and then ends `NOT_GREEN`, also where the base renamed or
removed a check, its run was skipped, or only a label starts it: a push begins anew. Its audit rows name the check
(`named`). This is asked before the place, so the time runs on also when the place ran out and another pull request took
it. A waiting request is not claimed again (`check_waits`): a pass looks at it once new facts of its pull request are
kept, which every end of a check brings (`requests.facts_kept`), else after `executor.RECHECK_SECONDS`, and claims it
once the check is there, its time ran out or a check of the head failed.

**Place** (`holds`). A row of `hub.base_take` holds the place of its base for `HELD_SECONDS` at most, and only while its
pull request is open, no draft and its new head has no failed check and is still the base merge: another push frees it
with the next build. Every other request of the base waits with `PLACE` meanwhile, also one whose head contains the
base: its merge would move the base and put the first one behind again. The older row goes first, so two pull requests
never wait for each other. The waiting ones cost no statement: the row they wait for (`waits_for`) leaves them out of
the executor's pass (`left_out`).

**Order** (`_OLDER`). A free place goes to the request that was created first of those that wait for the base. The
executor claims in that order, but only what is due: right after a merge the older one waits for new facts of its head,
and a younger one with fresh facts would take the place again and again. So a younger one waits with `PLACE` too while
an older one can go on, whether its own head is behind or not. One that cannot go on holds nobody: a draft, a failed
check, a conflict, a head or a base that moved, a closed pull request, somebody's work on it, or facts that do not come.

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
the request again (`executor._take_lost`, the mechanism of the merge write: `policy.ProofLost`), also whether the head
is still behind by the facts kept by now, and marks the row used (`sent_at`) in the same transaction: one row allows one
send. Whatever no longer holds sends nothing: the row is
`unsent` with its reason and the request is judged from the start (`withdraw`). Between that commit and GitHub taking
the call the hub can stop nothing more; `expected_head_sha` still refuses a head that moved, and the request then ends
`MOVED`, as every one whose head is another one by now: also where that head is the hub's own merge of a call whose
answer was lost and whose push event is late.

**Bounds**. At most `ROUNDS` in a row until somebody pushes: a head that is the hub's own base merge carries the count
of the one before (`_own`). Only what the place does not hold moves the base in between: a person's merge, a push, or a
merge after the place ran out. After the last one the pull request is not merged on the old result: its request ends
`refused` with `ROUNDS_DONE`, which every view shows, its place is free, and the guard of open pull requests may tell a
session, whose push begins anew.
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

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, LiteralString, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import MAX_DETAIL_TEXT
from agent_hub.automerge import basestate
from agent_hub.automerge.rules.checks import ACTIONS_SLUG
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import is_release, policy, requests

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
LOST = "base_lost"
ENDS = requests.BASE_ENDS
"""The reasons a request ends `refused` with here: each refuses exactly the head (`automerge.store.HEAD_REFUSALS`)."""
assert frozenset({ROUNDS_DONE, UNWRITABLE, UNVERIFIED, REFUSED, UNKNOWN, OCCUPIED, NOT_SENT, LOST}) == ENDS
NOT_GREEN = "checks_not_green"
"""A check of the head before the hub's base merge did not come back green on the new one (`_MISSING`); a refusal of
exactly the head as well (`automerge.store.HEAD_REFUSALS`)."""
UNSENT = "writer_unavailable"
"""The reason of a request whose base merge provably wrote nothing and is sent again (`executor.UNWRITTEN` alike)."""
ROUNDS = 3
HELD_SECONDS = 1800
"""How long a base merge holds its place at most, and how long a request waits for one that cannot be ordered: as long
as a request waits for the facts of its head (`executor.FACTS_WAIT_SECONDS`)."""
CONFIRM_SECONDS = 600
"""How long the hub waits for the new head after the call (`executor.CONFIRM_SECONDS` alike)."""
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


def left_out(now: LiteralString) -> LiteralString:
    """Whether the queued request `q` still waits for the row it names: `PLACE` while that row holds, `TAKING` until the
    new head is there or `CONFIRM_SECONDS` passed, `UNCONFIRMED` until the head or the base moves (`_TIP_NOW`) or
    `HELD_SECONDS` passed since the order. By the primary keys of `hub.base_take` and
    `hub.core_pull`, the unique name of the branch and the key of the facts, and only for a request that names a row."""
    return (
        "q.waits_for IS NOT NULL AND EXISTS (SELECT 1 FROM hub.base_take t JOIN hub.core_pull p ON p.id = t.pull_id"
        " WHERE t.id = q.waits_for AND CASE q.reason WHEN '" + PLACE + "' THEN " + holds(now) + " WHEN '" + TAKING + "'"
        " THEN t.state = 'sent' AND p.state = 'open' AND p.head_sha = t.head_sha AND t.taken_at > " + now + ""
        " - interval '10 minutes' WHEN '" + UNCONFIRMED + "' THEN p.state = 'open' AND p.head_sha = t.head_sha"
        " AND t.taken_at > " + now + " - interval '30 minutes' AND t.base_tip = " + _TIP_NOW + " ELSE false END)"
    )


def _worked_on() -> LiteralString:
    """Whether somebody else works on the head of the pull request `p` (`_busy`, in one expression and without its
    lock): an operation of a task that works on it may write the head, or an order to fix it stands."""
    owning, pending, writes = (
        ", ".join(f"'{each}'" for each in names) for names in (requests.OWNING_ROLES, PENDING, WRITES_HEAD)
    )
    return (
        "(EXISTS (SELECT 1 FROM hub.core_pull_task ct"
        " JOIN hub.operation o ON o.task_id = ct.task_id WHERE ct.repo_id = p.repo_id AND ct.number = p.number"
        " AND (ct.source = 'title' OR ct.role IN (" + owning + ")) AND o.state IN (" + pending + ")"
        " AND o.type IN (" + writes + ")) OR EXISTS (SELECT 1 FROM hub.pr_fix x"
        " WHERE x.pull_id = p.id AND x.head_sha = p.head_sha AND x.state IN ('ordered', 'handed', 'taken')"
        " AND x.cleared_at IS NULL))"
    )


def session_over() -> LiteralString:
    """Whether nobody else works any more on the head the queued request `q` waits for with `BUSY` (`_worked_on`).
    Probed only for a request that waits so."""
    return (
        "CASE WHEN q.reason = '" + BUSY + "' THEN NOT EXISTS (SELECT 1 FROM hub.core_repo r JOIN hub.core_pull p"
        " ON p.repo_id = r.id AND p.number = q.number WHERE r.org_id = q.org_id AND r.full_name = q.repo"
        " AND r.unlisted_at IS NULL AND r.coordinated AND " + _worked_on() + ") ELSE false END"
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
"""Whether the kept state `k` is older than the base the hub knows (`stale`), read once per request whose wait ran out
(`OFFSET 0` keeps the planner from repeating it)."""
_UNUSABLE: LiteralString = "(" + _NO_TIP + " OR (o.old AND k.source_read_at <= %(since)s))"
"""The kept state `k` does not read, or it is old and was read `HELD_SECONDS` ago or earlier: a base that moved just now
makes a good state old only until the reader's next build (`judge` alike)."""
_HOLDS_BACK: LiteralString = (
    "(" + _UNUSABLE + " OR (NOT o.old AND k.facts -> '" + basestate.KEY + "' ->> 'merge_base'"
    " <> k.facts -> '" + basestate.KEY + "' ->> 'tip'))"
)
"""The kept state `k` still holds the request back: it cannot be used, or it is the newest word and the head is behind
(`basestate.Known.behind`)."""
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
queued as every other one: work that ended, a state that reads, a head that contains the base, one that moved. A call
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
    " (SELECT q.base_since FROM hub.merge_request q WHERE q.id = %(request)s), p.draft"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " LEFT JOIN hub.core_branch b ON b.repo_id = r.id AND b.name = p.base AND b.unlisted_at IS NULL"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = r.id AND f.number = p.number AND f.head_sha = p.head_sha"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""Whether the hub may write the base into the head (`basestate.COVERED`), the tip of the base the hub knows, the kept
state of the head and the hub's newest merge into the base (`_merged_into`). Then since when the request waits
(`HELD_SECONDS`) and whether the pull request is a draft: unique keys, at most one row."""
_TAKES = (
    "SELECT id, base_tip, round, state, reason, taken_at, sent_at FROM hub.base_take"
    " WHERE pull_id = %s AND head_sha = %s"
)
"""The base merges ordered for one head: a prefix of `base_take_once`, at most `ROUNDS` rows and those of the calls
that wrote nothing, one per base tip within `HELD_SECONDS`."""
_OLDER: LiteralString = (
    "SELECT 1 FROM hub.merge_request q"
    " JOIN hub.core_repo r ON r.org_id = q.org_id AND r.full_name = q.repo AND r.unlisted_at IS NULL AND r.coordinated"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = q.number AND p.head_sha = q.head_sha AND p.base = q.base"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number AND f.head_sha = p.head_sha"
    " WHERE q.org_id = %(org)s AND q.repo = %(repo)s AND q.base = %(base)s AND q.state = 'queued'"
    " AND (q.created_at, q.id) < (%(created)s::timestamptz, %(request)s::uuid)"
    " AND q.enqueued_at IS NULL AND q.person_act IS NULL AND NOT q.cancel_requested"
    " AND (q.reason = '" + PLACE + "' OR (q.reason = '" + policy.FACTS_PENDING + "'"
    " AND COALESCE(q.base_since, q.facts_since) IS NOT NULL"
    " AND GREATEST(COALESCE(q.base_since, q.facts_since), f.source_read_at) > %(now)s::timestamptz"
    " - interval '10 minutes'))"
    " AND " + OPEN_PULL + " AND p.ci <> 'failure'"
    " AND NOT COALESCE(p.mergeable_current AND p.mergeable = 'conflict', false) AND NOT " + _worked_on() + ""
    " AND " + basestate.COVERED
)
"""An older request that waits for the same base and can go on (module docstring, "Order"): it waits for the place, or
it came as far as the base before and waits for the facts that say where its head stands now. Such facts hold the
others for `CONFIRM_SECONDS` from the begin of that wait or from their newest read: a reader that goes on building them
is about to answer. One the hub does not take the base into holds nobody. By `merge_request_queued` up to the request
itself and unique keys."""
_HOLDER = (
    "SELECT h.id, h.pull_id, CASE WHEN h.id IS NULL THEN EXISTS (" + _OLDER + ") ELSE false END"
    " FROM (SELECT 1) one LEFT JOIN LATERAL (SELECT t.id, t.pull_id FROM hub.base_take t"
    " JOIN hub.core_pull p ON p.id = t.pull_id"
    " WHERE t.org_id = %(org)s AND t.repo = %(repo)s AND t.base = %(base)s AND " + holds("%(now)s::timestamptz") + ""
    " ORDER BY t.taken_at, t.id LIMIT 1) h ON true"
)
"""The oldest row that holds a place of the base (`base_take_place`) and, only where none does, whether an older request
goes first (`_OLDER`): always one row."""
CHECK_EVENTS = ("push", "pull_request", "pull_request_target")
"""The events of a workflow run that come again with every new head."""
_MISSING = (
    "WITH r AS (SELECT github_id AS id, lower(split_part(full_name, '/', 1)) AS owner FROM hub.core_repo"
    " WHERE id = %(repo)s), seen AS MATERIALIZED ("
    "(SELECT DISTINCT ON (w.head_sha, w.event, w.workflow_file) w.head_sha AS sha, w.event AS kind,"
    " w.workflow_file AS name, w.conclusion AS word FROM r JOIN hub.gh_workflow_run w ON w.repository_id = r.id"
    " AND w.owner = r.owner AND w.head_sha = ANY(%(heads)s::text[]) WHERE w.event = ANY(%(events)s::text[])"
    " AND w.workflow_file IS NOT NULL AND w.conclusion IS DISTINCT FROM 'skipped'"
    " ORDER BY w.head_sha, w.event, w.workflow_file, w.id DESC, w.attempt DESC)"
    " UNION ALL (SELECT DISTINCT ON (c.head_sha, c.app_slug, c.name) c.head_sha, 'app ' || c.app_slug, c.name,"
    " c.conclusion FROM r JOIN hub.gh_check_run c ON c.repository_id = r.id AND c.owner = r.owner"
    " AND c.head_sha = ANY(%(heads)s::text[]) WHERE c.app_slug <> ALL(%(known)s::text[])"
    " ORDER BY c.head_sha, c.app_slug, c.name, c.id DESC)"
    " UNION ALL (SELECT DISTINCT ON (s.sha, s.context) s.sha, 'status', s.context, s.state"
    " FROM r JOIN hub.gh_status s ON s.repository_id = r.id AND s.owner = r.owner"
    " AND s.sha = ANY(%(heads)s::text[]) WHERE right(s.creator_login, 5) = '[bot]'"
    " AND left(lower(s.creator_login), -5) <> ALL(%(known)s::text[]) ORDER BY s.sha, s.context, s.id DESC))"
    " SELECT b.name FROM seen b WHERE b.sha = %(before)s AND b.word = 'success' AND NOT EXISTS (SELECT 1 FROM seen n"
    " WHERE n.sha = %(head)s AND n.kind = b.kind AND n.name = b.name AND n.word = 'success') ORDER BY b.name LIMIT 1"
)
"""The first automatic check by name that was green on the head `before` the hub's base merge and is not there again and
green on `head` (module docstring, "The same checks again"), each by its newest run or status. `known` are the Apps
whose checks are compared or asked for otherwise: GitHub Actions by its workflow runs and the platform's own. The rows
of two commits by `gh_workflow_run_head`, `gh_check_run_head` and `gh_status_sha`."""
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
    it (`waits_for` the row it waits for, `since` the begin of a wait that ends after `HELD_SECONDS`), and `call`, where
    there is one, is sent once that is committed. `again` is the pull request whose facts are read again then
    (`reread`). `run` is the red run of a merge result (`mergecheck`), `check` the name of the check that did not come
    back green after the hub's base merge (`_unlisted`)."""

    reason: str
    waits_for: UUID | None = None
    call: Call | None = None
    since: datetime | None = None
    again: UUID | None = None
    run: int | None = None
    check: str | None = None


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


def named(found: Found) -> dict[str, int | str] | None:
    """What the audit row of a wait or an end names beside the request: the red run of the merge result, or the check
    that is missing, in printable ASCII of at most `MAX_DETAIL_TEXT` characters; None for every other one."""
    if found.run is not None:
        return {"check_run": found.run}
    if found.check is None:
        return None
    shown = re.sub(r"[^ -~]", "?", found.check)
    cut = shown if len(shown) <= MAX_DETAIL_TEXT else shown[: MAX_DETAIL_TEXT - 3] + "..."
    return {"missing_check": cut}


def stale(state: basestate.Known, tip: str | None, tip_at: datetime | None, read: datetime, merged: Any) -> bool:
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


def _before(connection: Connection, row: tuple[Any, ...], pull: UUID, now: datetime) -> Found | None:
    """The wait for the place: for the oldest row that holds it, or, while the place is free, for an older request that
    is next (`_OLDER`, no row to wait for, so this one is looked at again in the next pass). None where the place is
    this pull request's own or nobody goes first."""
    keys = {"org": row[1], "repo": row[3], "base": row[5], "now": now, "created": row[20], "request": row[0]}
    found = connection.execute(_HOLDER, {**keys, "app": list(basestate.APP)}).fetchone()
    holder, held, older = cast(tuple[UUID | None, UUID | None, bool], found)
    if older:
        return Found(PLACE)
    return None if holder is None or held == pull else Found(PLACE, waits_for=holder)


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
    """The state of the head does not say whether it is behind: it is read again, for `HELD_SECONDS` at most. An old
    one (`read`, when it was read; None for one that does not read) ends the request only once it was itself read that
    long ago, as in `OVERDUE`: after a long wait the base may have moved just now."""
    if _over(since if read is None else max(since, read), now):
        return _end(connection, pull, UNKNOWN, now)
    return Found(reason, since=since, again=pull)


def missing_keys(repo_id: UUID, before: str, head: str) -> dict[str, Any]:
    """The parameters of `_MISSING`."""
    known = [ACTIONS_SLUG, basestate.SLUG]
    keys: dict[str, Any] = {"repo": repo_id, "before": before, "head": head, "heads": [before, head]}
    return {**keys, "events": list(CHECK_EVENTS), "known": known}


def _unlisted(
    connection: Connection, keys: dict[str, Any], *, pull: UUID, since: datetime, now: datetime
) -> Found | None:
    """The head is the hub's own base merge and a check of the head before it is not there again and green
    (`_MISSING`): it waits for it, for `HELD_SECONDS` at most."""
    row = connection.execute(_MISSING, keys).fetchone()
    if row is None:
        return None
    if _over(since, now):
        return replace(_end(connection, pull, NOT_GREEN, now), check=str(row[0]))
    return Found(policy.FACTS_PENDING, since=since, check=str(row[0]))


def check_waits(connection: Connection, row: tuple[Any, ...], now: datetime) -> bool:
    """Whether the queued request still waits for a check of the head before the hub's base merge (`_unlisted`) and its
    time has not run out, so a pass only looks at it. A base that moved meanwhile changes nothing of it: the parents of
    the head stay the same. False wherever `judge` decides something else first."""
    found = state_of(connection, row)
    if found is None or found[9] is None or _over(found[9], now):
        return False
    state = basestate.known(found[4])
    if state is None or not state.verified or (state.behind and found[1] is not True):
        return False
    if not _own(connection, found[0], state):
        return False
    keys = missing_keys(found[8], state.parents[0], str(row[6]))
    return connection.execute(_MISSING, keys).fetchone() is not None


def _unheld(connection: Connection, row: tuple[Any, ...], found: tuple[Any, ...] | None) -> None:
    """The base does not hold the claimed request, or not any more (`found` is its `_STATE`): no wait is left that
    `OVERDUE` could end while its merge write waits for a writer. No statement where the request never waited."""
    if found is None or found[9] is not None:
        connection.execute(_SAID, (row[0],))


def state_of(connection: Connection, row: tuple[Any, ...]) -> tuple[Any, ...] | None:
    """What the hub keeps of the base of the request's pull request now (`_STATE`)."""
    keys = {"request": row[0], "org": row[1], "repo": row[3], "number": row[4], "app": list(basestate.APP)}
    return cast(tuple[Any, ...] | None, connection.execute(_STATE, keys).fetchone())


def judge(connection: Connection, row: tuple[Any, ...], now: datetime) -> Found | None:
    """What holds the claimed request back before its merge write (module docstring), None when the merge follows. An
    ordered base merge is written here, in the caller's transaction (`_order`)."""
    found = state_of(connection, row)
    if found is None:
        _unheld(connection, row, found)
        return None
    pull, covered, tip, tip_at, kept, read, fork, merged, repo_id, begun, _draft = found
    state, since = basestate.known(kept), begun or now
    if state is None or stale(state, tip, tip_at, read, merged):
        # none kept: facts of a build from before this rule, or none of this head; they are built once more
        reason = UNREAD if state is None and kept is not None else policy.FACTS_PENDING
        return _unread(connection, pull, reason, since, now, read=None if state is None else read)
    count = _own(connection, pull, state)
    if count and not state.verified:
        return _end(connection, pull, UNVERIFIED, now)
    held = None
    if covered is not True and state.behind:  # the hub writes nothing into it, so it cannot catch up by itself
        held = _end(connection, pull, UNWRITABLE, now)
    elif count:  # before the place: a place somebody else took meanwhile must not begin this wait anew
        keys = missing_keys(repo_id, state.parents[0], str(row[6]))
        held = _unlisted(connection, keys, pull=pull, since=since, now=now)
    if held is None and covered is True:  # else it needs no place
        held = _before(connection, row, pull, now)
    if held is not None:
        return held
    if not state.behind:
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
    found = state_of(connection, row)
    if found is None:
        return "pull_unknown"
    pull, covered, tip, tip_at, kept, read, _fork, merged, repo_id, _begun, draft = found
    state = basestate.known(kept)
    needed = state is not None and state.behind and not stale(state, tip, tip_at, read, merged)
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
    waits for one, for a session, for a read or for the check of its merge result (`mergecheck`). The guard of open
    pull requests then wakes no session (`agent_hub.openpulls.store`). Not with `UNCONFIRMED`, where the hub
    does nothing more until something moves."""
    keys = {"pull": pull, "org": org, "repo": repo.lower(), "number": number, "now": now}
    keys["waits"] = sorted((WAITS - {UNCONFIRMED}) | {requests.CHECK_WAIT})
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
