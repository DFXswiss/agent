"""The hub merges a finished pull request of an owner that no task links (the owner's decision of 2026-12-28, ADR-695,
addendum of the same day; `agent_hub.automerge.owners`).

Auto-merge decides a link (`agent_hub.automerge.store`): a pull request the owner opened on github.com from their own
account, or whose task ended, has no link auto-merge would still take and so was never decided by itself (#3810, #3790,
#3772, #3755). This path gives it the hub's own pass, with nothing easier than a link's decision:

- **Which** (`hubdecide.decide_finished`, the statements of `hubdecide` with `WHOSE`): an open pull request of a listed,
  coordinated repository, finished by the hub's own records as a link's is (`hubdecide._FINISHED_PULLS`, and while the
  switch `hub_self_merge` is on the drafts and the pull requests whose Review 2 follows the merge), with fresh facts of
  its head, that comes from a person whose pull requests the hub merges at once (`owners.CORE`), that no task links in a
  way auto-merge would still take (`merging.requests.OPEN_LINK`, of every workgroup) and whose head needs a request
  (`head_asked`, "Once per head").
- **The same decision** (`_decide_one`, one transaction per pull request): the kept facts of the head with the facts of
  every decision (`holds.FACTS`: `from_owner`, the wait for a person, an earlier pull request, the setting of the
  merge), the conditions of a link that names none of its own (`conditions.Conditions` with `self_merge` and
  `review2_after`), the switch and the merge account of the organization's default workgroup (`hub.org.default_wg`,
  `hub.auto_merge_release`), `conditions.first_missing` and `conditions.ready_wanted`. An `off` of any link of the pull
  request holds it (`merging.requests.off_at`), a release base too (`RELEASE`), and so do the conditions of a link
  that outlived its task (`merging.requests.CONDITIONS`: required approvals, a quiet time, named checks;
  `link_conditions`), which this path does not judge. A finished draft gets the hub's Ready
  (`agent_hub.operations.readying.ordered`, `paced`: the next one of a head only once the one before ended without the
  write, after a failure that passes by itself only once its growing wait ended, or once the reader recorded a change
  back to draft after a written one); a head that misses nothing is handed to the merge executor
  (`merging.requests.enqueue_automatic`, origin `requests.OWNER`, in the default workgroup, key `key_of` the head),
  which revalidates and assesses it as every request (the switch, `off`, freeze, facts, head,
  assessment) and asks again for a link that is open again, the merge account and a link's conditions
  (`merging.requests.owner_hold`) and for the merge owner's authority right before the write
  (`merging.executor._owner_gone`).
- **Once per head** (`head_asked`): while a request of the head waits or runs, after it merged, after a person's cancel
  and after a refusal of exactly the head (`LASTING`, `store.HEAD_REFUSALS`, the distinction a link's decision makes)
  this path asks nothing more for it, and a link's decision orders nothing for it either (`store._HELD`), also when a
  link appears later; such a head is merged by a person or after a new push. A refusal whose reason passes (a new
  policy version, an assessment that was unavailable or failed, a switch that was off) lets the next pass ask again,
  with the key of the next attempt (`key_of`), at most `store.MAX_REFUSALS` requests per head, so nothing loops. A
  request GitHub gave no answer (`PASSING`) says nothing about the head and is none of them: the next one follows at
  the pace of the executor's growing waits (`merging.executor`). A request of the hub that gave way to the merge a
  person asked for (`merging.requests.GAVE_WAY`) says nothing about the head either and is none of them: once the
  person's request ended without the merge for a reason that says nothing about the head (the grant ended), the next
  pass asks again; after the person's cancel of it, or a refusal of exactly the head, it asks nothing more, as before.
- **Left alone** (`LEFT`, `LEFT_OUT`): a pull request decided without an order is answered as none of this path's by
  the selections of `hubdecide` on the same build of its facts for `LEFT_SECONDS`, so pull requests that wait take no
  place of the `PER_PASS` decisions of a finished older one and are not decided again under the audit lock with every
  pass (as `hubdecide.WAITING` does for the link path, kept apart from it). A write that may let one pass frees them
  (`forget`), and a decision whose read came before such a write leaves nothing alone (`_LEFT_GENERATION`, as
  `hubdecide._GENERATION` fences `hubdecide.WAITING`).
- **Why it waits**: audited `pr.merge_held` on the pull request (`target_kind` `pull`) with the reason and who can merge
  it, once per head and reason in this process (`TOLD`, memory only: a restart audits a standing reason once more),
  remembered only once the transaction of the audit row committed (`decide`), so a rolled back one is audited again. A
  draft waits for the hub (`draft`) only while a further Ready may follow: a person's hold (`draft_hold`), used up
  attempts (`attempts_exhausted`) and a written Ready the reader saw no way back from (`ready_final`) wait for a
  person (`readying.PERSON_GOES_ON`).
- **Bounds**: each hubdecide statement reads and asks whose of a window of at most `hubdecide.UNLINKED_ASKED_LIMIT`
  pull requests after its cursor, in the order of their keys, and the cursor never passes one of this path the pass did
  not go through (`hubdecide._UNLINKED_AFTER`), so none is hidden behind the others; at most `PER_PASS` are
  decided per pass, each with `ROW` by the keys of the pull request, its probes by their indexes. The audit lock is
  taken without waiting (`audit.chain.try_audit_lock`), so the pass ends while another transaction holds it, and the
  executor's queue is asked with a lock timeout of `store.HAND_OVER_LOCK_TIMEOUT` (ADR-1191: a job waits for no lock).
"""

from __future__ import annotations

import hashlib
import logging
import threading
from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Any, LiteralString, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit, try_audit_lock
from agent_hub.automerge import holds, hubfacts, owners, review_columns, selfmerge, store
from agent_hub.automerge.conditions import Conditions, first_missing, ready_wanted
from agent_hub.errors import HubError
from agent_hub.mergepolicy import constraints as wg_constraints
from agent_hub.mergepolicy import kept as wg_kept
from agent_hub.merging import is_release
from agent_hub.merging import policy as merging_policy
from agent_hub.merging import requests as merge_requests

LOG = logging.getLogger("agent_hub.automerge")
Connection = psycopg.Connection[Any]

PER_PASS = 10
"""The most pull requests one pass decides (one transaction each)."""
AUDIT = "pr.merge_held"
"""The audit action of a head that waits (`agent_hub.records.outside_merge.AUDIT` of the same form)."""
RELEASE = ("main", "master", "staging")
"""The bases this path never asks for, besides `merging.is_release` (as `agent_hub.records.outside_merge.released`)."""
TOLD_MAX = 20_000
"""The memory bound of `TOLD`: at the bound it is emptied, which costs one audit row more."""
Told = tuple[tuple[str, int, str], str]
"""One audited reason of a decision: the pull request's repository, number and head, and the reason with its cause
(`_told`)."""
TOLD: dict[tuple[str, int, str], str] = {}
"""The reason, with its cause, last audited per pull request and head of this process (`_told`), entered only after the
commit of the audit row (`_remember`)."""
_TOLD_LOCK = threading.Lock()

LASTING: LiteralString = (
    "('github_refused', 'workflows_permission_missing', 'stale_head', 'base_mismatch', 'not_open', 'branch_protected',"
    " 'checks_not_green', 'approvals_missing', 'base_rounds', 'base_unwritable', 'base_unverified', 'base_refused',"
    " 'base_unknown', 'base_occupied', 'base_unsent', 'base_lost')"
)
"""The ends of a request that refuse exactly the head (`store.HEAD_REFUSALS`, the same set as SQL): after one of them,
or a person's cancel, this path asks nothing more for the head. Every other end passes (`policy_changed`,
`assessment_unavailable`, `assessment_failed`, a switch that was off): the next pass asks again, at most
`store.MAX_REFUSALS` times per head, as a link's decision counts its unclear ends."""
_REFUSALS: LiteralString = "3"
"""`store.MAX_REFUSALS` as SQL (a test keeps them equal)."""
PASSING: LiteralString = "('unclear', 'read_failed')"
"""`merging.requests.PASSING_ENDS` as SQL (a test keeps them equal): the ends `failed` that count for no head."""


def head_asked(repo: LiteralString) -> LiteralString:
    """The head of the pull request `p` (with `org_id`, `number` and `head_sha`; `repo` its full name) needs no request
    of this path (module docstring, "Once per head"): a request of it waits, runs, merged, was cancelled or refused for
    a lasting reason (`LASTING`), one of another origin exists, or `store.MAX_REFUSALS` of this path ended with an
    answer (not `PASSING`). A request of the hub that gave way to the merge a person asked for
    (`merging.requests.GAVE_WAY`) is none of these, and where the head had one, the request of another origin that took
    its place needs no other than a live, merged, cancelled or lasting one either: a grant that ended (`grant_revoked`)
    says nothing about the head. One range of `merge_request_newest`, read by one aggregate, which the planner never
    turns into a hashed read of every merge request (it did so with an `EXISTS` in the window of
    `hubdecide._UNLINKED_PULLS`, 3,000 rows of the measuring run of #3829, growing with all requests)."""
    return (
        "(SELECT count(*) FILTER (WHERE m.state IN ('queued', 'running', 'merged') OR (NOT "
        + merge_requests.GAVE_WAY
        + " AND (m.state = 'cancelled' OR m.reason IN "
        + LASTING
        + "))) > 0 OR (count(*) FILTER (WHERE m.origin <> 'owner') > 0 AND count(*) FILTER (WHERE "
        + merge_requests.GAVE_WAY
        + ") = 0) OR count(*) FILTER (WHERE m.origin = 'owner' AND NOT "
        + merge_requests.GAVE_WAY
        + " AND (m.state = 'failed' AND m.reason IN "
        + PASSING
        + ") IS NOT TRUE) >= "
        + _REFUSALS
        + " FROM hub.merge_request m WHERE m.org_id = p.org_id AND m.repo = lower("
        + repo
        + ") AND m.number = p.number AND m.head_sha = p.head_sha)"
    )


LEFT_SECONDS = 60.0
"""How long the hub's pass leaves a pull request it decided without asking the executor on the same build of its facts
(`LEFT`), as `hubdecide.TRIED_SECONDS` lets a pull request with links wait in `hubdecide.WAITING`."""
LEFT_MAX = 20_000
"""The memory bound of `LEFT`: at the bound it is emptied, which costs only a decision more."""
LEFT: dict[tuple[UUID, int], tuple[datetime, datetime]] = {}
"""The pull requests this path decided without an order, with the build they were decided on and until when they are
left alone (`decide`, `left_alone`). Memory only, kept apart from `hubdecide.WAITING`; a miss costs one decision."""
_LEFT_LOCK = threading.Lock()
_LEFT_GENERATION = [0]
"""Raised by every `forget` under `_LEFT_LOCK`: `decide` reads it before the read of each decision and `_leave` enters
nothing when it changed meanwhile, so a decision made on the state before a write that may let the pull request pass
never leaves it alone after that write (as `hubdecide._GENERATION` fences `hubdecide.WAITING`; Review 2 of #3829)."""
LEFT_OUT: LiteralString = (
    "(p.repo_id, p.number, f.built_at) NOT IN (SELECT t.repo, t.number, t.built FROM unnest(%(left_repos)s::uuid[],"
    " %(left_numbers)s::int[], %(left_builts)s::timestamptz[]) t(repo, number, built))"
)
"""The pull request `p` (with `repo_id` and `number`, its facts `f` with `built_at`) is not left alone on its build
(`LEFT`): the selections of `hubdecide` ask it of each key of their window alone, before `WHOSE`, and answer one left
alone as none of this path's, so pull requests that wait take no place of the decisions of a finished one. `NOT IN`
over the list, none of whose values is ever null, is one hashed filter: as `NOT EXISTS` the planner put its anti join
above `WHOSE`, which then read the cold rows of every pull request left alone, up to 153 ms in the measuring run of
#3829. As a condition before the window's bound it let a window walk every key left alone (Review 2 of #3829)."""
WHOSE: LiteralString = (
    "(NOT EXISTS (SELECT 1 FROM "
    + merge_requests.OPEN_LINK.format(repo="p.repo_id", number="p.number")
    + ") AND NOT "
    + head_asked("p.full_name")
    + " AND "
    + owners.CORE
    + ")"
)
"""The pull request `p` (with `org_id`, `repo_id`, `number`, `head_sha` and `full_name`) is one of this path (module
docstring, "Which"): no link auto-merge would still take it (`merging.requests.OPEN_LINK`, by `core_pull_task_pull`),
its head needs a request (`head_asked`) and it is an owner's (`owners.CORE`). Asked in this order, which PostgreSQL
keeps in one expression and ends at the first false: a finished pull request usually has an open link, so the link path
decides it and neither the merge requests nor the tasks and memberships of `CORE` are read for it. The links are probed
by the keys of the pull request (`core_pull_task_pull`); with `OFFSET 0` the planner read them from the open tasks
instead, twice the blocks in the measuring run of #3829, so they carry none."""

ROW: LiteralString = (
    "SELECT p.org_id, o.default_wg, r.full_name, p.base, p.head_sha, p.id, f.head_sha, "
    + holds.FACTS
    + ", f.checks_read, f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader, r.read_error, r.read_failure,"
    " (SELECT COALESCE(jsonb_agg(jsonb_build_array(c.kind, c.name, c.status, c.conclusion)), '[]'::jsonb)"
    " FROM hub.core_check c WHERE c.repo_id = p.repo_id AND c.kind IN ('check_run', 'status')"
    " AND (c.head_sha = p.head_sha OR c.head_sha = f.merge_sha)),"
    " COALESCE(s.enabled, true),"
    " EXISTS (SELECT 1 FROM hub.credential k JOIN hub.github_enablement e ON e.identity_id = k.id"
    " AND e.wg_id = o.default_wg WHERE k.id = s.identity_id AND k.kind = 'github' AND k.owner_kind = 'org'"
    " AND k.owner_id = p.org_id), "
    + merge_requests.off_at("q", "p.repo_id", "p.number")
    + ", EXISTS (SELECT 1 FROM "
    + merge_requests.OPEN_LINK.format(repo="p.repo_id", number="p.number")
    + "), "
    + head_asked("r.full_name")
    + ", "
    + owners.CORE
    + ", (SELECT count(*) FROM hub.merge_request m WHERE m.org_id = p.org_id AND m.repo = lower(r.full_name)"
    " AND m.number = p.number AND m.head_sha = p.head_sha AND m.origin = 'owner'), "
    + merge_requests.CONDITIONS.format(number="p.number")
    + ", "
    + review_columns.NAMED
    + " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id AND r.unlisted_at IS NULL AND r.coordinated"
    " JOIN hub.org o ON o.id = p.org_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " LEFT JOIN hub.auto_merge_release s ON s.wg_id = o.default_wg"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND p.state = 'open'"
)
"""Everything one decision reads (module docstring, "The same decision"), by the keys of the pull request: its kept
facts with `holds.FACTS` and the check runs of its head (as `hubfacts._KEPT_MANY`), the default workgroup's switch and
merge account (as `merging.requests.COORDINATOR_HOLD`), an `off` of any of its links, an open link, whether its head
needs no request (`head_asked`), whether it is an owner's, the requests of this path its head had, whether a link of it
keeps conditions of its own (`merging.requests.CONDITIONS`, also of a closed task: required approvals, a quiet time or
named checks, which this path does not judge) and its review columns (`review_columns.NAMED`)."""
_COLUMNS = 25
"""The columns of `ROW` before its review columns."""


def released(base: str) -> bool:
    """`base` is a release base this path never asks for (`RELEASE`, `merging.is_release`)."""
    return base.lower() in RELEASE or is_release(base)


def key_of(repo: str, number: int, head_sha: str, attempt: int = 1) -> str:
    """The idempotency key of the `attempt`-th request of the head of one pull request (`repo` its full name,
    `merging.requests.enqueue_automatic`): two passes that ask for the same attempt meet in the one request of the key,
    and a second pull request with the same head (another base or repository) gets a key of its own - with the head
    alone it met the first one's key and was refused `idempotency_mismatch` for good. The key column takes at most 64
    characters (`^[A-Za-z0-9_-]{8,64}$`), so the pull request and its head are hashed into 20 bytes:
    `owner-<40 hex>-<attempt>`."""
    digest = hashlib.blake2b(f"{repo.lower()}#{number}#{head_sha}".encode(), digest_size=20).hexdigest()
    return f"owner-{digest}-{attempt}"


Causes = dict[UUID, wg_constraints.Cause]
"""What the hub keeps of the workgroups whose pull requests a pass found waiting for it (`_cause`)."""


def _cause(connection: Connection, wg: UUID, causes: Causes) -> str | None:
    """Why the hub keeps no current constraints of the workgroup it does not judge (`store._cause`), None when its
    settings themselves leave the merge to a person; read once per workgroup and pass (`causes`)."""
    if wg not in causes:
        causes.update(wg_constraints.causes(connection, [wg]))
    state = causes[wg].state
    return None if state == wg_kept.CURRENT else state


def _told(
    connection: Connection,
    row: tuple[Any, ...],
    number: int,
    reason: str,
    now: datetime,
    *,
    causes: Causes,
    audited: list[Told],
) -> None:
    """Audit why the head of the pull request waits, once per head, reason and cause (`TOLD`, `_cause`); `audited` gets
    what was audited, which the caller remembers once the audit row committed (`_remember`)."""
    org, wg, repo, head, pull_id = row[0], row[1], str(row[2]), str(row[4]), row[5]
    cause = _cause(connection, cast(UUID, wg), causes) if reason == store.CONSTRAINTS_UNJUDGED else None
    key, told = (repo.lower(), number, head), reason if cause is None else f"{reason}:{cause}"
    with _TOLD_LOCK:
        if TOLD.get(key) == told:
            return
    audited.append((key, told))
    merged_by = "hub" if reason in WAITS_FOR_THE_HUB else "person"
    detail: dict[str, Any] = {"number": number, "reason": reason, "merged_by": merged_by}
    if cause is not None:
        detail["cause"] = cause
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub",
            action=AUDIT,
            result="ok",
            org_id=cast(UUID, org),
            wg_id=cast(UUID, wg),
            target_kind="pull",
            target_id=str(pull_id),
            detail=detail,
        ),
    )


def _remember(told: list[Told]) -> None:
    """After the commit of the audit rows of `told` (`decide`): their reasons are audited (`TOLD`). A transaction that
    was rolled back never gets here, so its reason is audited again by the next decision (Review 2 of #3829)."""
    with _TOLD_LOCK:
        for key, reason in told:
            if len(TOLD) >= TOLD_MAX and key not in TOLD:
                TOLD.clear()
            TOLD[key] = reason


WAITS_FOR_THE_HUB = frozenset(  # `link_conditions` waits for a person: the link's conditions or a new link
    {"checks", "checks_pending", "review2", "facts", "frozen", "duplicate", "executor_unavailable", "draft", "busy"}
)
"""The reasons after which the hub goes on by itself once they pass (`merged_by` `hub`), `busy` among them (the
executor's queue was locked when the pass asked, `_hand_over`: the next pass asks again); every other one waits for a
person's step (an `off`, a draft the hub marks ready no more, `readying.PERSON_GOES_ON`, the switch, a missing merge
account, a release base, a conflict, a review with a defect)."""


def _hand_over(connection: Connection, row: tuple[Any, ...], number: int, now: datetime, attempt: int) -> str | None:
    """Ask the merge executor for the head (module docstring), its `attempt`-th request; None when it was asked, else
    why not."""
    org, wg, repo, base, head = row[0], cast(UUID, row[1]), str(row[2]), str(row[3]), str(row[4])
    orgs = merging_policy.hand_over_orgs()
    if orgs is not None and str(org).lower() not in orgs:
        return store.EXECUTOR_UNAVAILABLE
    if wg not in wg_constraints.judged(connection, [wg]):
        return store.CONSTRAINTS_UNJUDGED
    previous = cast(tuple[Any, ...], connection.execute("SELECT current_setting('lock_timeout')").fetchone())[0]
    try:
        with connection.transaction():
            connection.execute("SELECT set_config('lock_timeout', %s, true)", (store.HAND_OVER_LOCK_TIMEOUT,))
            merge_requests.enqueue_automatic(
                connection,
                wg,
                origin=merge_requests.OWNER,
                repo=repo,
                number=number,
                base=base,
                head_sha=head,
                key=key_of(repo, number, head, attempt),
                now=now,
            )
            connection.execute("SELECT set_config('lock_timeout', %s, true)", (previous,))
    except (psycopg.errors.LockNotAvailable, psycopg.errors.UniqueViolation):
        return "busy"
    except HubError as error:
        return str((error.detail or {}).get("reason") or error.code)
    return None


def _decide_one(
    connection: Connection,
    repo_id: UUID,
    number: int,
    now: datetime,
    *,
    causes: Causes,
    audited: list[Told],
    readied: list[tuple[UUID, int]],
) -> tuple[bool, datetime | None]:
    """Decide one pull request (module docstring), inside the caller's transaction: whether it was handed to the
    merge executor, and the build of the facts it was decided on (None when nothing was decided). `causes`: what the
    pass read of the workgroups so far (`_cause`); `audited` gets the reason it audited (`_told`), `readied` the pull
    request when its Ready was ordered: the caller begins it after the commit (`hubdecide.begin_ready`)."""
    from agent_hub.operations import readying  # noqa: PLC0415 - `operations` reaches this module through its imports

    try_audit_lock(connection)
    found = connection.execute(ROW, {"repo": repo_id, "number": number}).fetchone()
    if found is None:
        return False, None
    row = tuple(found)
    (_org, _wg, repo, base, head, _pull, built_head, facts, checks_read, failure, built_at, source_at, changed_at,
     reader, read_error, read_failure, checks, enabled, account, off, linked, asked,
     owned, attempts, conditioned) = row[:_COLUMNS]  # fmt: skip
    records = review_columns.records()
    read = (head, built_head, facts, failure, built_at, source_at, changed_at, reader, read_error, read_failure)
    if owned is not True or linked or asked or not hubfacts.decidable(read, now, records=records, repo=str(repo)):
        # a link decides it, the head needs no request, it is no owner's (any more), or the reader builds fresh facts of
        # the head first
        return False, None
    built = cast(datetime | None, built_at)
    # a link's own conditions survive its task: this path judges none of them, so they hold it as the executor's
    # final check does (`merging.requests.owner_hold`)
    held = "off" if off else "release_base" if released(str(base)) else "link_conditions" if conditioned else None
    if held is not None:
        _told(connection, row, number, held, now, causes=causes, audited=audited)
        return False, built
    kept = hubfacts.Kept(
        repo_id,
        number,
        str(head),
        dict(facts),
        bool(checks_read),
        tuple((str(kind), str(name), str(state), conclusion) for kind, name, state, conclusion in checks),
        str(repo),
        str(base),
        True,
        built,
        tuple(row[_COLUMNS : _COLUMNS + review_columns.COUNT]) if records else None,
    )
    conditions = Conditions(self_merge=selfmerge.on(), review2_after=selfmerge.review2_after(facts, str(base)))
    decided = hubfacts.facts_of(kept, conditions, records=records)
    missing = first_missing(decided, conditions, now, enabled=bool(enabled), account=bool(account))
    if missing is not None:
        if ready_wanted(decided, conditions, now, missing):
            # no link's state marks the head readied: its newest hub Ready says whether the next one waits (`paced`)
            outcome = readying.ordered(
                connection, repo_id, number, str(head), head_key=decided.head_key, now=now, paced=True
            )
            if outcome == readying.RECORDED:
                readied.append((repo_id, number))
            # no further Ready of the head follows by itself: the audit names why, and that a person goes on
            missing = readying.PERSON_GOES_ON.get(outcome, missing)
        _told(connection, row, number, missing, now, causes=causes, audited=audited)
        return False, built
    reason = _hand_over(connection, row, number, now, int(attempts) + 1)
    if reason is not None:
        _told(connection, row, number, reason, now, causes=causes, audited=audited)
        return False, built
    return True, built


def _generation() -> int:
    """The generation of `LEFT` now (`_LEFT_GENERATION`), read by `decide` before the read of a decision."""
    with _LEFT_LOCK:
        return _LEFT_GENERATION[0]


def _leave(pull: tuple[UUID, int], built: datetime, now: datetime, generation: int | None = None) -> None:
    """Leave the pull request alone on the build `built` for `LEFT_SECONDS`, unless a write freed what is left alone
    (`forget`) after the read of the decision, which read the generation `generation` (`_LEFT_GENERATION`)."""
    with _LEFT_LOCK:
        if generation is not None and generation != _LEFT_GENERATION[0]:
            return  # decided on the state before the write: the next pass decides it again at once
        if len(LEFT) >= LEFT_MAX and pull not in LEFT:
            LEFT.clear()
        LEFT[pull] = (built, now + timedelta(seconds=LEFT_SECONDS))


def forget(repo: UUID | None = None) -> None:
    """No pull request of `repo` (every one without it) is left alone any longer (`LEFT`), and no decision whose read
    came before this call leaves one alone (`_LEFT_GENERATION`): called by `hubdecide.again` after a write that may let
    one pass without a new build of its facts."""
    with _LEFT_LOCK:
        _LEFT_GENERATION[0] += 1
        for pull in [pull for pull in LEFT if repo is None or pull[0] == repo]:
            del LEFT[pull]


def free(pulls: Collection[tuple[UUID, int]]) -> None:
    """None of `pulls` is left alone any longer (`LEFT`), nor by a decision whose read came before this call: called by
    `hubdecide.decide_finished` for those a facts build named and its own pass did not decide, whose facts may be new
    under the same build time (`hubfacts._carry`)."""
    with _LEFT_LOCK:
        _LEFT_GENERATION[0] += 1
        for pull in pulls:
            LEFT.pop(pull, None)


def left_alone(now: datetime | None) -> dict[str, list[Any]]:
    """The parameters of `LEFT_OUT`: the pull requests left alone at `now` with the build they were decided on (none
    without `now`: pull requests a facts build named are decided whatever was decided before); the expired ones are
    dropped, so at most those decided in the last `LEFT_SECONDS` remain."""
    left: list[tuple[tuple[UUID, int], datetime]] = []
    if now is not None:
        with _LEFT_LOCK:
            for pull in [pull for pull, (_built, until) in LEFT.items() if until <= now]:
                del LEFT[pull]
            left = [(pull, built) for pull, (built, _until) in LEFT.items()]
    return {
        "left_repos": [pull[0] for pull, _built in left],
        "left_numbers": [pull[1] for pull, _built in left],
        "left_builts": [built for _pull, built in left],
    }


def decide(pool: Any, now: datetime, pulls: list[tuple[UUID, int]], seen: list[tuple[UUID, int]] | None = None) -> int:
    """Decide the pull requests `pulls` the statements of `hubdecide` with `WHOSE` named, at most `PER_PASS`, each in a
    transaction of its own; the number handed to the merge executor. A pull request decided without an order is left
    alone on the same build for `LEFT_SECONDS` (`LEFT`), unless a write freed those left alone after the read of its
    decision (`_LEFT_GENERATION`). A reason audited is remembered only after its commit (`_remember`). The pass ends
    while another transaction holds the audit lock (`AuditHeld`). `seen` gets each pull request the pass went through,
    decided or not (`hubdecide._advance`)."""
    from agent_hub.audit.chain import AuditHeld  # noqa: PLC0415 - kept beside its one use
    from agent_hub.automerge import hubdecide  # noqa: PLC0415 - it imports this module
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the hub's pool helper, as `hubdecide`

    handed = 0
    causes: Causes = {}
    for repo_id, number in list(dict.fromkeys(pulls))[:PER_PASS]:
        told: list[Told] = []
        readied: list[tuple[UUID, int]] = []
        generation = _generation()  # before the read: a write after it is never lost (`_leave`)
        try:
            with transaction(pool) as connection:
                ordered, built = _decide_one(
                    connection, repo_id, number, now, causes=causes, audited=told, readied=readied
                )
        except (AuditHeld, psycopg.errors.LockNotAvailable):
            break  # the next sweep decides it and the rest of this pass
        except Exception:  # one pull request never stops the pass
            LOG.exception("automerge.unlinked repo=%s number=%s failed", repo_id, number)
            if seen is not None:
                seen.append((repo_id, number))
            continue
        _remember(told)  # committed: the audit rows of `told` are kept
        hubdecide.begin_ready(readied)  # committed as well: its facts and its write begin at once
        if seen is not None:
            seen.append((repo_id, number))
        handed += ordered
        if not ordered and built is not None:
            _leave((repo_id, number), built, now, generation)
    if handed:
        LOG.info("automerge.unlinked handed=%d", handed)
    return handed
