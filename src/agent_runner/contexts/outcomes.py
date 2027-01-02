"""What became of the pull requests this device's tasks opened (HOT-53; 05-runner.md section 11.5, 03-api.md section
6.1 `POST /v1/device/pr-outcomes`).

The hub knows which pull requests a task opened only as opaque links (`prlinks`); repository and number stay on this
device. So the device reads their state at GitHub and tells the hub, which books a task whose pull requests all ended
as completed (`agent_hub.tasks.completion`). The first rounds after an update reach every registered pull request of
this device, also of tasks that ended long ago - the one-time catch-up the owner asked for needs no code of its own.

**One round** (`round`, every `ROUND_S`):

1. the work (`store`-like query `WORK`): every succeeded `github.create_pull_request` of this device whose link the hub
   accepted (`runner.context_pr_link` `done`) and whose task the hub did not answer `completed`, `closed` or `unknown`
   yet (`runner.pr_outcome`), and those of a task answered `completed` or `closed` that are not known to have ended or
   whose own end the hub did not find yet: a task can end, closed by a person for example, before its pull requests do;
2. **reads**, sparing GitHub (HOT-52): a pull request already `merged` or `closed` is never read again; one of an ended
   task only in a repository the hub cannot read itself (`_left_to_device`), after all others, at most every
   `ENDED_RECHECK` and at most `ENDED_PER_ROUND` per round; an open or
   unread one at most every `RECHECK`, never while a session of its task works on this device, and at most
   `READS_PER_ROUND` per round (oldest check first). One `GET /repos/{repo}/pulls/{number}` with the identity the task's
   operations use (ADR-078 resolution with a stand-in read of the task, whose owner's released records it may open while
   the owner still writes in the session's workgroup - KONZEPT E-72, ADR-636, `credentials.acting.writing_owner`; else
   the read is `owner_gone` and nobody's connection is used -, within the workgroup's repository list). The reads are
   background work of type `outcomes` (ADR-798: they never use the last 30 % of the account's budget; below it the read
   fails `rate_limited` and is retried). `merged` with `merged_at`, `closed` with `closed_at`, else `open`; a refused or
   failed read is retried after `RECHECK` (logged with its kind, never with repository or number). A due pull request
   whose state the hub served to this daemon's conflict watch (ADR-2032, the hub's switch `rounds_from_hub`;
   `agent_runner.github.watch.served_outcome`: a merge with GitHub's time, or an open state, until the hub's
   `served_until`) is taken from there with no read (`_served`); a close (a pull request may be reopened) and every pull
   request without it - an older hub, the switch off, a link the hub does not cover or whose reader's row is not
   current, a `served_until` that passed - is asked of the hub by its name first (`_hub_outcome`, ADR-2032 S11:
   `agent_runner.github.hubpull.outcome`, one hub call, only for a repository the hub lists as a core one): for a pull
   request whose reader keeps it current - one another device watches, or one whose task closed - the hub answers open,
   merged or closed with GitHub's time, and nothing is read at GitHub. For every other answer it is read as above;
3. **report**: the pull requests that ended, as `{session_id, epoch, tag, outcome, at}` in pages of `PAGE` items. A
   link registered before the runner kept its epoch and tag is named under every epoch of the workgroup the device
   holds; the hub answers `found` for the one it knows, which is kept. The hub's answer per task is stored for every
   pull request of the task in the work (`task_state`, `waiting`): `completed` and `closed` end the reports of every
   pull request whose own end the hub found, `open` repeats them next round (the agent may stop working) at no cost of
   GitHub; a pull request the hub never finds is `unknown` and not reported again. A hub that cannot be reached or
   refuses is retried next round.
   A merged item always carries the review facts (`reviews`: those read, else `unread`; ADR-1153, `obligations`), for
   a core repository the hub's answer named its pull request in the clear (`pull`), and the obligation whose
   instruction reached the session (`instructed`); the hub's answer names the link's obligation with the session to
   instruct, whether to read the link's review facts (`read_reviews`) and the core repositories, which the device
   keeps (`obligations.remember`, `obligations.remember_core`);
4. **review facts** (`read_reviews`): the A38 review facts at the merged head of every pull request the hub's answer
   asked for, with the same identity as the state (`obligations.read`); they go with the next report, and a read that
   fails keeps what was read before;
5. **instruction**: the instruction of every obligation the hub orders goes to the session it names
   (`obligations.instruct`).

**Covered** (ADR-2032, the hub's switch `pr_outcomes_book`; `agent_runner.github.watch.covered_outcome`): a pull request
whose link the hub covers - its conflict watch's assignment named `covered` - is never read at GitHub, every round,
before the reads of step 2 and outside their bounds (`_take`): a merge at GitHub's time the hub named, a close at
GitHub's time and the open state only until the hub's `served_until` (an outdated close never counts as ended); a merge
stored stays (final), a close stored turns open again when the hub
names the open state (a reopen, which ends the reports of the close). When the hub names nothing current of it, the
round reads nothing, logs `pr_outcome_unread` with the reason `hub_not_current` (once per `RECHECK`, never with
repository or number) and asks again next round; a close stored stays then. The review facts of a covered merged pull
request take its head and base from what the hub named (`obligations.read`, `pulled`), and those of any other merged
pull request from the hub's answer by its name while the hub keeps it current (`_merged_pull`). A link the hub does not
cover is read as in step 2, also one the hub covered whose assignment names no state of it any more (its reader's state
is no longer served; the hub then takes the device's report again) or no longer names it at all (the hub books its end
without the watch's report), unless the hub named its merge; the round logs `pr_outcome_uncovered` with why the coverage
ended once (`_uncovered`, never with repository or number). After a start the first round waits for the watch's first
assignment, at most one `ROUND_S` (`after_first_assignment`), so it reads no link the hub covers before the hub named
it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from agent_runner.contexts import involvement, obligations
from agent_runner.contexts.env import ContextEnv
from agent_runner.credentials import acting
from agent_runner.crypto import context as crypto
from agent_runner.github import app, hubpull, identity, merge, ops, quota
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest
from agent_runner.orgs.keys import load_scope_key
from agent_runner.sessions import records
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/pr-outcomes"
ROUND_S = 300.0
RECHECK = timedelta(minutes=15)
READS_PER_ROUND = 20
ENDED_RECHECK = timedelta(hours=1)
ENDED_PER_ROUND = 5
"""The bounds of the pull requests of ended tasks: nobody works on one any more, and one that is never closed is read
for as long as it is open. So all of them together cost at most 60 reads an hour."""
PAGE = 50
READ_TYPE = "github.get_pull_request"
NIL = "00000000-0000-0000-0000-000000000000"
FINAL = ("merged", "closed")
DONE_STATES = ("completed", "closed")
UNKNOWN = "unknown"
NOT_CURRENT = "hub_not_current"
"""Why a covered pull request was not taken (module docstring, "Covered"): the hub names nothing current of it."""
WORKING = (*records.START_CHAIN, "resuming", "working")
"""Local session states in which an agent works: its pull requests are not read meanwhile."""
WORK = (
    "SELECT o.id::text AS operation_id, o.session_id::text AS session_id, o.task_id::text AS task_id,"
    " o.wg_id::text AS wg_id, o.params->>'repo' AS repo, (o.result->>'number')::bigint AS number,"
    " p.outcome, p.outcome_at, p.checked_at,"
    " COALESCE(p.epoch, l.epoch) AS epoch, COALESCE(p.tag, l.tag) AS tag,"
    " EXISTS (SELECT 1 FROM runner.session s WHERE s.task_id = o.task_id AND s.state = ANY(%s)) AS busy,"
    " COALESCE(p.task_state IN ('completed', 'closed'), false) AS task_ended, o.org_id::text AS org_id"
    " FROM runner.operation o JOIN runner.context_pr_link l ON l.operation_id = o.id AND l.state = 'done'"
    " LEFT JOIN runner.pr_outcome p ON p.operation_id = o.id"
    " WHERE o.type = 'github.create_pull_request' AND o.state = 'succeeded' AND o.org_id IS NOT NULL"
    " AND jsonb_typeof(o.result->'number') = 'number' AND jsonb_typeof(o.params->'repo') = 'string'"
    " AND (p.task_state IS NULL OR p.task_state = 'open' OR (p.task_state IN ('completed', 'closed')"
    " AND (p.tag IS NULL OR p.outcome IS NULL OR p.outcome = 'open'))) ORDER BY o.updated_at, o.id"
)
"""The hub's answer for a task stands on every pull request of it (`_store_answer`), so an ended task says nothing of
one that is still open or that was not reported itself: its `tag` is null until the hub found its own report."""


@dataclass(frozen=True)
class Pull:
    """One pull request of the work (module docstring, step 1)."""

    operation_id: str
    session_id: str
    task_id: str
    wg_id: str
    repo: str
    number: int
    outcome: str | None
    outcome_at: datetime | None
    checked_at: datetime | None
    epoch: int | None
    tag: str | None
    busy: bool
    task_ended: bool = False
    """The hub answered its task `completed` or `closed`."""
    org_id: str | None = None


@dataclass(frozen=True)
class Reader:
    """The stand-in operation of the identity resolution: a read of pull requests of the task in its workgroup
    (`credentials.acting.Acting`)."""

    owner_id: str | None
    wg_id: str
    type: str = READ_TYPE
    id: str = NIL
    task_id: str | None = None
    session_id: str | None = None
    """The session of the pull request (named by the alarm line, `identity.foreign`)."""


async def work(conn: AsyncConnection[Any]) -> list[Pull]:
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(WORK, (list(WORKING),))
    return [Pull(**row) for row in await cursor.fetchall()]


def due(pulls: Sequence[Pull], now: datetime) -> list[Pull]:
    """The pull requests to read this round (module docstring, step 2), oldest check first, those of ended tasks after
    all others."""
    waiting = [
        pull
        for pull in pulls
        if pull.outcome not in FINAL
        and not pull.busy
        and (pull.checked_at is None or pull.checked_at <= now - (ENDED_RECHECK if pull.task_ended else RECHECK))
    ]
    waiting.sort(key=lambda pull: (pull.checked_at is not None, pull.checked_at or now))
    ended = [pull for pull in waiting if pull.task_ended]
    return [*(pull for pull in waiting if not pull.task_ended), *ended[:ENDED_PER_ROUND]][:READS_PER_ROUND]


async def _left_to_device(env: ContextEnv, pulls: Sequence[Pull]) -> list[Pull]:
    """`pulls` without the open ones of ended tasks the hub reads itself (`agent_hub.pulls.linked`): those of a
    repository its own list names (`involvement.core_known`), and all of them while the hub does not answer the list."""
    if not any(pull.task_ended and pull.outcome not in FINAL for pull in pulls):
        return list(pulls)
    core = await involvement.core_known(env.hub, env.line)

    def left(pull: Pull) -> bool:
        if not pull.task_ended or pull.outcome in FINAL:
            return True
        return core is not None and not (pull.org_id == core[0] and pull.repo.lower() in core[1])

    return [pull for pull in pulls if left(pull)]


def state_of(pull: dict[str, Any]) -> tuple[str, datetime | None]:
    """`(outcome, GitHub's time)` of GitHub's answer; `GitHubError("invalid_response")` outside the contract."""
    state, merged = pull.get("state"), pull.get("merged")
    if state == "open":
        return "open", None
    if state != "closed" or not isinstance(merged, bool):
        raise ops.invalid()
    text = ops.text(pull.get("merged_at" if merged else "closed_at"), ops.TIME_RE)
    return ("merged" if merged else "closed"), datetime.fromisoformat(text.replace("Z", "+00:00"))


async def _read(env: ContextEnv, pull: Pull) -> tuple[str, datetime | None]:
    """The state of one pull request at GitHub (module docstring, step 2); `Unread` when it cannot be read."""

    async def state(client: GitHubClient) -> tuple[str, datetime | None]:
        answer = await client.request("GET", f"/repos/{pull.repo}/pulls/{pull.number}")
        return state_of(ops.obj(answer.data))

    # `GET /pulls/{n}` alone: pull requests read
    return await _with_client(env, pull, ops.READ_PULLS, (), state)


async def _reviews(env: ContextEnv, pull: Pull) -> None:
    """The review facts at the merged head of a pull request (module docstring, step 4; `obligations.read`), with the
    merged head and base the hub named (`_merged_pull`); `Unread` when they cannot be read."""
    pulled = await _merged_pull(env, pull)

    async def read(client: GitHubClient) -> None:
        await obligations.read(env, pull.operation_id, client, pull.repo, pull.number, pulled=pulled)

    # the review rule's reads: the pull request, its files, commits and comments, `REVIEW.md` and the trusted files
    await _with_client(env, pull, ops.READ_CONTENTS, tuple(merge.REVIEW_READS), read)


async def _merged_pull(env: ContextEnv, pull: Pull) -> tuple[str, str] | None:
    """The merged head and base of a merged pull request as the hub names them: of a covered link from the conflict
    watch (`covered_pull`), else from the hub's answer by its name, asked only while this daemon has not read them yet
    (`obligations.merged_known`); None: `obligations.read` takes what it kept or reads GitHub."""
    key = _key(pull)
    covered: tuple[str, str] | None = None if key is None else _watch().covered_pull(env.sessions.context, key)
    if covered is not None or obligations.merged_known(env, pull.operation_id):
        return covered
    found = await _hub_outcome(env, pull)
    return None if found is None or found.state != "merged" else (found.head_sha, found.base)


async def _hub_outcome(env: ContextEnv, pull: Pull) -> hubpull.Outcome | None:
    """The outcome of the pull request the hub keeps current, asked by its name (module docstring, step 2), None when
    it must be read at GitHub. Only a pull request of a repository the hub lists as a core one is named to it
    (`watch.lists_core`): every other repository and number stays on this device. The hub alone decides whether its
    state stands in for GitHub's (E-76); it answers only a session of the core organization placed on this device."""
    if not _watch().lists_core(env.sessions.context, pull.repo):
        return None
    return await hubpull.outcome(env.sessions.context, pull.session_id, pull.operation_id, pull.repo, pull.number)


async def _state(env: ContextEnv, pull: Pull) -> tuple[str, datetime | None]:
    """The state of a due pull request (module docstring, step 2): what the hub served the conflict watch, else what
    the hub keeps of it, else GitHub's; `Unread` when it cannot be read."""
    served = _served(env, pull)
    if served is not None:
        return served
    kept = await _hub_outcome(env, pull)
    return (kept.state, kept.at) if kept is not None else await _read(env, pull)


async def _with_client[T](
    env: ContextEnv, pull: Pull, scope: str, reads: tuple[str, ...], work: Callable[[GitHubClient], Awaitable[T]]
) -> T:
    """`work` with the client of the identity the task's operations use (module docstring, step 2), scoped to the
    pull request's repository (`scope`, and `reads` beyond it); `Unread` when there is none or GitHub refuses."""
    sessions = env.sessions
    async with sessions.transaction() as conn:
        session = await records.get(conn, pull.session_id)
        settings = await workgroup_settings.load(conn, sessions.storage_key, pull.wg_id)
        owner = None if session is None else await acting.writing_owner(sessions.context, conn, session)
    if session is None:
        raise Unread("session")
    if not settings.allows(pull.repo):
        raise Unread("repo_not_allowed")
    if owner is None and session.owner_id is not None:
        raise Unread("owner_gone")  # the task owner no longer writes in the session's workgroup
    operation = cast(Any, Reader(owner, session.wg_id, task_id=session.task_id, session_id=session.id))
    caller = quota.CALLER.set(("outcomes", session.id))  # background work: never the last 30 % (ADR-798)
    try:
        found = await identity.resolve(PrecheckRequest(sessions.context, operation, session, settings, {}))
        # one repository's client: a company account's App reads with a token of exactly it (ADR-681 section 2)
        scoped = ops.on_repo(operation, pull.repo, scope)
        with app.reading(*reads):
            async with ops.identity_client(sessions.context, scoped, found.data()) as client:
                return await work(client)
    except CheckFailed as failed:
        raise Unread(f"identity_{failed.code}") from None
    except (HubTransportError, ops.NotConnected):
        raise Unread("identity") from None
    except app.NotInstalled:  # a company account's App not installed on the repository: as GitHub's 404 (ADR-681)
        raise Unread("github_not_found") from None
    except GitHubError as error:
        raise Unread(f"github_{error.kind}") from None
    finally:
        quota.CALLER.reset(caller)


class Unread(Exception):
    """The pull request could not be read this round (the reason is logged)."""


async def _store_read(env: ContextEnv, pull: Pull, outcome: str | None, at: datetime | None) -> None:
    """Store what a read answered. A new end was not reported yet, whatever the hub answered for the task before."""
    async with env.sessions.transaction() as conn:
        await conn.execute(
            "INSERT INTO runner.pr_outcome (operation_id, outcome, outcome_at, checked_at) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (operation_id) DO UPDATE SET outcome = COALESCE(EXCLUDED.outcome, runner.pr_outcome.outcome),"
            " outcome_at = CASE WHEN EXCLUDED.outcome IS NULL THEN runner.pr_outcome.outcome_at"
            " ELSE EXCLUDED.outcome_at END, checked_at = EXCLUDED.checked_at,"
            " task_state = CASE WHEN EXCLUDED.outcome IN ('merged', 'closed') AND EXCLUDED.outcome IS DISTINCT FROM"
            " runner.pr_outcome.outcome THEN NULL ELSE runner.pr_outcome.task_state END",
            (pull.operation_id, outcome, at, env.now()),
        )


def _watch() -> Any:
    """This daemon's conflict watch (`agent_runner.github.watch`), which keeps what the hub served it."""
    from agent_runner.github import watch  # noqa: PLC0415 - the watch imports the session area

    return watch


def _key(pull: Pull) -> tuple[str, int, str] | None:
    """The link of the pull request at the hub (`(wg, epoch, tag)`), None without its epoch and tag."""
    return None if pull.epoch is None or pull.tag is None else (pull.wg_id, pull.epoch, pull.tag)


def _served(env: ContextEnv, pull: Pull) -> tuple[str, datetime | None] | None:
    """The state of the pull request as the hub served it to this daemon's conflict watch (module docstring, step 2;
    `agent_runner.github.watch.served_outcome`), None when it must be read at GitHub: a link without its epoch and tag,
    or one the hub served nothing current of."""
    key = _key(pull)
    if key is None:
        return None
    served: tuple[str, datetime | None] | None = _watch().served_outcome(env.sessions.context, key, env.now())
    return served


def _covered(env: ContextEnv, pull: Pull) -> tuple[str | None, datetime | None] | None:
    """The hub's outcome of a pull request whose link the hub covers (module docstring, "Covered";
    `agent_runner.github.watch.covered_outcome`), None for one it does not cover."""
    key = _key(pull)
    if key is None:
        return None
    covered: tuple[str | None, datetime | None] | None = _watch().covered_outcome(env.sessions.context, key, env.now())
    return covered


def _uncovered(env: ContextEnv, pull: Pull) -> None:
    """Log once why the hub's coverage of the pull request's link ended (module docstring, "Covered";
    `agent_runner.github.watch.uncovered`): it is read at GitHub again from now on."""
    key = _key(pull)
    reason: str | None = None if key is None else _watch().uncovered(env.sessions.context, key)
    if reason is not None:
        env.line(f"pr_outcome_uncovered operation_id={pull.operation_id} reason={reason}")


async def _take(env: ContextEnv, pull: Pull, taken: tuple[str | None, datetime | None]) -> Pull:
    """Take the hub's outcome of a covered pull request (module docstring, "Covered"): a merge stays; nothing current
    is logged once per `RECHECK` and asked again next round, a booked close stays then; a state that changed is stored,
    a reopen as well, which ends the reports of the close."""
    outcome, at = taken
    if pull.outcome == "merged":
        return pull
    if outcome is None:
        logged = pull.checked_at is not None and pull.checked_at > env.now() - RECHECK
        if pull.outcome not in FINAL and not logged:
            env.line(f"pr_outcome_unread operation_id={pull.operation_id} reason={NOT_CURRENT}")
            await _store_read(env, pull, None, None)
        return pull
    if (outcome, at) == (pull.outcome, pull.outcome_at):
        return pull
    await _store_read(env, pull, outcome, at)
    return replace(pull, outcome=outcome, outcome_at=at)


async def read_due(env: ContextEnv, pulls: Sequence[Pull]) -> list[Pull]:
    """Step 2 of the module docstring: the work with the states read this round, the covered ones taken first."""
    found = {pull.operation_id: pull for pull in pulls}
    # the hub knows the end of a covered link itself, so nothing of one is kept once its task ended
    asked = {key for pull in pulls if not pull.task_ended and (key := _key(pull)) is not None}
    _watch().keep_covered_of(env.sessions.context, asked)
    uncovered: list[Pull] = []
    for pull in pulls:
        taken = _covered(env, pull)
        if taken is None:
            _uncovered(env, pull)
            uncovered.append(pull)
        else:
            found[pull.operation_id] = await _take(env, pull, taken)
    for pull in due(await _left_to_device(env, uncovered), env.now()):
        try:
            outcome, at = await _state(env, pull)
        except Unread as unread:
            env.line(f"pr_outcome_unread operation_id={pull.operation_id} reason={unread}")
            await _store_read(env, pull, None, None)
            continue
        await _store_read(env, pull, outcome, at)
        found[pull.operation_id] = replace(pull, outcome=outcome, outcome_at=at)
    return list(found.values())


async def read_reviews(env: ContextEnv, pulls: Sequence[Pull]) -> None:
    """Step 4 of the module docstring: the review facts of every merged pull request the hub's answer asked for; the
    rule of each repository is read once for all of them (`obligations.new_round`)."""
    obligations.new_round(env)
    for pull in pulls:
        if pull.outcome != "merged" or not obligations.wanted(env, pull.operation_id):
            continue
        try:
            await _reviews(env, pull)
        except Unread as unread:  # the facts kept stay; the hub keeps what it has
            env.line(f"pr_reviews_unread operation_id={pull.operation_id} reason={unread}")


async def _links(env: ContextEnv, pull: Pull) -> list[tuple[int, str]]:
    """The links the pull request may have at the hub: the one it registered, else one per epoch the device holds."""
    if pull.epoch is not None and pull.tag is not None:
        return [(pull.epoch, pull.tag)]
    links = []
    async with env.sessions.transaction() as conn:
        cur = await conn.execute(
            "SELECT epoch FROM runner.scope_key WHERE scope = 'wg' AND scope_id = %s ORDER BY epoch DESC",
            (pull.wg_id,),
        )
        for (epoch,) in await cur.fetchall():
            key = cast(bytes, await load_scope_key(conn, env.sessions.storage_key, "wg", pull.wg_id, int(epoch)))
            # the registration of this link was accepted, so its repository and number make a tag (`prlinks`)
            links.append((int(epoch), crypto.pr_link_tag(crypto.pr_link_key(key), pull.repo, pull.number)))
    return links


async def _items(env: ContextEnv, pulls: Sequence[Pull]) -> list[tuple[Pull, dict[str, Any]]]:
    """Step 3: the items of the pull requests that ended."""
    items = []
    for pull in pulls:
        if pull.outcome not in FINAL or pull.outcome_at is None:
            continue
        for epoch, tag in await _links(env, pull):
            body = {
                "session_id": pull.session_id,
                "epoch": epoch,
                "tag": tag,
                "outcome": pull.outcome,
                "at": utc_time(pull.outcome_at),
            }
            if pull.outcome == "merged":  # the review facts and the instruction handed (ADR-1153)
                body.update(obligations.item_fields(env, pull.operation_id, pull.repo, pull.number))
            items.append((pull, body))
    return items


def utc_time(value: datetime) -> str:
    """A time of the API form (`contracts/common.json#/$defs/time`)."""
    utc = value.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


async def _store_answer(
    env: ContextEnv, pulls: Sequence[Pull], sent: Sequence[tuple[Pull, dict[str, Any]]], answer: Any
) -> None:
    """The hub's answer per pull request and per task (module docstring, step 3)."""
    found = answer.get("items") if isinstance(answer, dict) else None
    if not isinstance(found, list) or len(found) != len(sent):
        raise ValueError("answer")
    obligations.remember_core(env, answer)  # the core repositories whose merged pull requests it names (ADR-1153)
    matched: dict[str, tuple[int, str]] = {}
    tasks: dict[str, tuple[str, str | None]] = {}
    for (pull, body), item in zip(sent, found, strict=True):
        if not isinstance(item, dict) or item.get("found") is not True:
            continue
        task = item.get("task")
        if not isinstance(task, dict) or task.get("state") not in (*DONE_STATES, "open"):
            raise ValueError("answer")
        matched[pull.operation_id] = (int(body["epoch"]), str(body["tag"]))
        obligations.remember(env, pull.operation_id, item)
        waiting = task.get("waiting")
        tasks[pull.task_id] = (str(task["state"]), waiting if isinstance(waiting, str) else None)
    reported = {pull.operation_id for pull, _body in sent}
    async with env.sessions.transaction() as conn:
        for pull in pulls:
            state = tasks.get(pull.task_id)
            if state is None and pull.operation_id in reported and pull.operation_id not in matched:
                state = (UNKNOWN, None)
            if state is None:
                continue
            link = matched.get(pull.operation_id, (None, None))
            await conn.execute(
                "INSERT INTO runner.pr_outcome (operation_id, epoch, tag, task_state, waiting, reported_at)"
                " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (operation_id) DO UPDATE SET"
                " epoch = COALESCE(EXCLUDED.epoch, runner.pr_outcome.epoch),"
                " tag = COALESCE(EXCLUDED.tag, runner.pr_outcome.tag), task_state = EXCLUDED.task_state,"
                " waiting = EXCLUDED.waiting, reported_at = EXCLUDED.reported_at",
                (pull.operation_id, *link, *state, env.now()),
            )


async def report(env: ContextEnv, pulls: Sequence[Pull]) -> int:
    """Step 3 of the module docstring; the number of items sent."""
    items = await _items(env, pulls)
    for start in range(0, len(items), PAGE):
        page = items[start : start + PAGE]
        try:
            answer = await env.hub.request("POST", TARGET, {"items": [body for _pull, body in page]})
            await _store_answer(env, pulls, page, answer)
        except HubTransportError as failed:
            env.line(f"pr_outcome_report_retry {failed.describe()}")
            return start
        except HubRefusal as refused:
            env.line(f"pr_outcome_report_refused code={refused.code}")
            return start
        except ValueError:
            env.line("pr_outcome_report_retry answer_invalid")
            return start
    return len(items)


async def after_first_assignment(env: ContextEnv, stopping: asyncio.Event, wait: float) -> None:
    """The first round after a start waits for the conflict watch's first assignment (module docstring, "Covered"), at
    most `wait` seconds or until the daemon stops."""
    assigned: asyncio.Event = _watch().memory(env.sessions.context).assigned
    waiters = [asyncio.ensure_future(stopping.wait()), asyncio.ensure_future(assigned.wait())]
    await asyncio.wait(waiters, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
    for waiter in waiters:
        waiter.cancel()


async def round(env: ContextEnv) -> int:
    """One round (module docstring); the number of items reported."""
    async with env.sessions.transaction() as conn:
        pulls = await work(conn)
    if not pulls:
        return 0
    from agent_runner.prompts.deliver import deliverer_for  # noqa: PLC0415 - the deliverer imports the session area

    found = await read_due(env, pulls)
    sent = await report(env, found)
    # steps 4 and 5: the review facts the hub asked for and the instruction of every obligation it orders (ADR-1153)
    await read_reviews(env, found)
    await obligations.instruct(env, lambda: deliverer_for(env.sessions.context), found)
    return sent
