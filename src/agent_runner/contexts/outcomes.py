"""What became of the pull requests this device's tasks opened (HOT-53; 05-runner.md section 11.5, 03-api.md section
6.1 `POST /v1/device/pr-outcomes`).

The hub knows which pull requests a task opened only as opaque links (`prlinks`); repository and number stay on this
device. So the device reads their state at GitHub and tells the hub, which books a task whose pull requests all ended
as completed (`agent_hub.tasks.completion`). The first rounds after an update reach every registered pull request of
this device, also of tasks that ended long ago - the one-time catch-up the owner asked for needs no code of its own.

**One round** (`round`, every `ROUND_S`):

1. the work (`store`-like query `WORK`): every succeeded `github.create_pull_request` of this device whose link the hub
   accepted (`runner.context_pr_link` `done`) and whose task the hub did not answer `completed`, `closed` or `unknown`
   yet (`runner.pr_outcome`);
2. **reads**, sparing GitHub (HOT-52): a pull request already `merged` or `closed` is never read again; an open or
   unread one at most every `RECHECK`, never while a session of its task works on this device, and at most
   `READS_PER_ROUND` per round (oldest check first). One `GET /repos/{repo}/pulls/{number}` with the identity the
   task's operations would use (ADR-078 resolution for the task owner, ADR-628, with a stand-in read of the
   operation's acting user, or of the person of the session's last turn for an operation without one, within the
   workgroup's repository list), only while that person still writes in the session's workgroup
   (`credentials.acting.still_acting`; else the read is `actor_gone`) and the task owner does too (else `owner_gone`);
   in both cases nobody's connection is used. The reads are background work of type `outcomes` (ADR-798: they never
   use the last 30 % of the account's budget; below it the read fails `rate_limited` and is retried). `merged` with
   `merged_at`, `closed` with `closed_at`, else `open`; a refused or failed read is retried after `RECHECK` (logged
   with its kind, never with repository or number);
3. **report**: the pull requests that ended, as `{session_id, epoch, tag, outcome, at}` in pages of `PAGE` items. A
   link registered before the runner kept its epoch and tag is named under every epoch of the workgroup the device
   holds; the hub answers `found` for the one it knows, which is kept. The hub's answer per task is stored for every
   pull request of the task in the work (`task_state`, `waiting`): `completed` and `closed` end the reports of the
   task, `open` repeats them next round (the agent may stop working) at no cost of GitHub; a pull request the hub
   never finds is `unknown` and not reported again. A hub that cannot be reached or refuses is retried next round.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from agent_runner.contexts.env import ContextEnv
from agent_runner.credentials import acting
from agent_runner.crypto import context as crypto
from agent_runner.github import app, identity, ops, quota
from agent_runner.github.client import GitHubError
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.extensions import CheckFailed, PrecheckRequest
from agent_runner.orgs.keys import load_scope_key
from agent_runner.sessions import records
from agent_runner.sync.http import HubRefusal, HubTransportError

TARGET = "/v1/device/pr-outcomes"
ROUND_S = 300.0
RECHECK = timedelta(minutes=15)
READS_PER_ROUND = 20
PAGE = 50
READ_TYPE = "github.get_pull_request"
NIL = "00000000-0000-0000-0000-000000000000"
FINAL = ("merged", "closed")
DONE_STATES = ("completed", "closed")
UNKNOWN = "unknown"
WORKING = (*records.START_CHAIN, "resuming", "working")
"""Local session states in which an agent works: its pull requests are not read meanwhile."""
WORK = (
    "SELECT o.id::text AS operation_id, o.session_id::text AS session_id, o.task_id::text AS task_id,"
    " o.wg_id::text AS wg_id, o.params->>'repo' AS repo, (o.result->>'number')::bigint AS number,"
    " COALESCE(o.actor_id, (SELECT t.turn_actor FROM runner.session t WHERE t.id = o.session_id))::text AS actor_id,"
    " p.outcome, p.outcome_at, p.checked_at,"
    " COALESCE(p.epoch, l.epoch) AS epoch, COALESCE(p.tag, l.tag) AS tag,"
    " EXISTS (SELECT 1 FROM runner.session s WHERE s.task_id = o.task_id AND s.state = ANY(%s)) AS busy"
    " FROM runner.operation o JOIN runner.context_pr_link l ON l.operation_id = o.id AND l.state = 'done'"
    " LEFT JOIN runner.pr_outcome p ON p.operation_id = o.id"
    " WHERE o.type = 'github.create_pull_request' AND o.state = 'succeeded' AND o.org_id IS NOT NULL"
    " AND jsonb_typeof(o.result->'number') = 'number' AND jsonb_typeof(o.params->'repo') = 'string'"
    " AND (p.task_state IS NULL OR p.task_state = 'open') ORDER BY o.updated_at, o.id"
)


@dataclass(frozen=True)
class Pull:
    """One pull request of the work (module docstring, step 1)."""

    operation_id: str
    session_id: str
    task_id: str
    wg_id: str
    repo: str
    number: int
    actor_id: str | None
    outcome: str | None
    outcome_at: datetime | None
    checked_at: datetime | None
    epoch: int | None
    tag: str | None
    busy: bool


@dataclass(frozen=True)
class Reader:
    """The stand-in operation of the identity resolution: a read of pull requests by the person who opened it, with
    an identity of the task owner (`owner_id`, ADR-628)."""

    actor_id: str | None
    type: str = READ_TYPE
    id: str = NIL
    owner_id: str | None = None
    task_id: str | None = None
    session_id: str | None = None
    """The session of the pull request (named by the alarm line, `identity.foreign`)."""


async def work(conn: AsyncConnection[Any]) -> list[Pull]:
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(WORK, (list(WORKING),))
    return [Pull(**row) for row in await cursor.fetchall()]


def due(pulls: Sequence[Pull], now: datetime) -> list[Pull]:
    """The pull requests to read this round (module docstring, step 2), oldest check first."""
    waiting = [
        pull
        for pull in pulls
        if pull.outcome not in FINAL and not pull.busy and (pull.checked_at is None or pull.checked_at <= now - RECHECK)
    ]
    waiting.sort(key=lambda pull: (pull.checked_at is not None, pull.checked_at or now))
    return waiting[:READS_PER_ROUND]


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
    sessions = env.sessions
    async with sessions.transaction() as conn:
        session = await records.get(conn, pull.session_id)
        settings = await workgroup_settings.load(conn, sessions.storage_key, pull.wg_id)
        actor = await acting.still_acting(sessions.context, conn, pull.session_id, pull.actor_id)
        owner = None if session is None else session.owner_id
        owner_acts = await acting.still_acting(sessions.context, conn, pull.session_id, owner)
    if session is None:
        raise Unread("session")
    if not settings.allows(pull.repo):
        raise Unread("repo_not_allowed")
    if actor is None and pull.actor_id is not None:
        raise Unread("actor_gone")  # that person no longer writes in the session's workgroup
    if owner_acts is None and owner is not None:
        raise Unread("owner_gone")  # the task owner, whose identities the read uses, no longer writes there (ADR-628)
    operation = cast(Any, Reader(actor, owner_id=session.owner_id, task_id=session.task_id, session_id=session.id))
    caller = quota.CALLER.set(("outcomes", session.id))  # background work: never the last 30 % (ADR-798)
    try:
        found = await identity.resolve(PrecheckRequest(sessions.context, operation, session, settings, {}))
        # one repository's client: a company account's App reads with a token of exactly it (ADR-681 section 2)
        scoped = ops.on_repo(operation, pull.repo, ops.READ_PULLS)  # `GET /pulls/{n}` alone: pull requests read
        async with ops.identity_client(sessions.context, scoped, found.data()) as client:
            answer = await client.request("GET", f"/repos/{pull.repo}/pulls/{pull.number}")
            return state_of(ops.obj(answer.data))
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
    async with env.sessions.transaction() as conn:
        await conn.execute(
            "INSERT INTO runner.pr_outcome (operation_id, outcome, outcome_at, checked_at) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (operation_id) DO UPDATE SET outcome = COALESCE(EXCLUDED.outcome, runner.pr_outcome.outcome),"
            " outcome_at = CASE WHEN EXCLUDED.outcome IS NULL THEN runner.pr_outcome.outcome_at"
            " ELSE EXCLUDED.outcome_at END, checked_at = EXCLUDED.checked_at",
            (pull.operation_id, outcome, at, env.now()),
        )


async def read_due(env: ContextEnv, pulls: Sequence[Pull]) -> list[Pull]:
    """Step 2 of the module docstring: the work with the states read this round."""
    found = {pull.operation_id: pull for pull in pulls}
    for pull in due(pulls, env.now()):
        try:
            outcome, at = await _read(env, pull)
        except Unread as unread:
            env.line(f"pr_outcome_unread operation_id={pull.operation_id} reason={unread}")
            await _store_read(env, pull, None, None)
            continue
        await _store_read(env, pull, outcome, at)
        found[pull.operation_id] = replace(pull, outcome=outcome, outcome_at=at)
    return list(found.values())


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
    matched: dict[str, tuple[int, str]] = {}
    tasks: dict[str, tuple[str, str | None]] = {}
    for (pull, body), item in zip(sent, found, strict=True):
        if not isinstance(item, dict) or item.get("found") is not True:
            continue
        task = item.get("task")
        if not isinstance(task, dict) or task.get("state") not in (*DONE_STATES, "open"):
            raise ValueError("answer")
        matched[pull.operation_id] = (int(body["epoch"]), str(body["tag"]))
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


async def round(env: ContextEnv) -> int:
    """One round (module docstring); the number of items reported."""
    async with env.sessions.transaction() as conn:
        pulls = await work(conn)
    if not pulls:
        return 0
    return await report(env, await read_due(env, pulls))
