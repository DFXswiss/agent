"""Results of original operations for duplicates (03-api.md section 9 "Result delivery", section 10
`operation.result`; 05-runner.md section 12 step 6).

- `keep(...)`: the inbox hands every verified `operation.result` event (any device of the workgroup; E1-E5 with the
  author device assigned to the workgroup at `lh`) to this store. The header's `ref` must name the operation of the
  body and the body must be a final result (`succeeded` with `result`, or `failed`/`rejected`/`denied`/`expired` with
  an `error`, optionally `dedupe_tag`), else it is refused (`result_invalid`). Every such event is kept, keyed by its
  event ID (migration `0080_operation_result_per_event`); the first one received counts. Per operation only the first
  event of each author is kept (a device writes one final result per operation), so the rows of an operation stay
  bounded by the devices of its workgroup.
- `original_outcome(conn, storage_key, operation_id, wg_id=..., tag=...)`: the final outcome of an operation of the
  same workgroup with the requesting operation's dedupe tag (`tag`), from the local row when it ran on this device
  (`succeeded`/`failed`), else from its first stored `operation.result` event of that workgroup, when its `dedupe_tag`
  is `tag` (opened into memory); None while neither is final or known, and for a request without a tag. The tag is
  keyed with the workgroup key and covers the type and the type's dedupe fields (04-crypto.md section 4.10), so the
  original is the request the hub matched, never another one it names.
- `task_commits(...)` / `own_commits(...)`: the commits a task created on any device of its workgroup - this device's
  rows, and the results of the operations the hub registered for the task on another device (a session that moved
  devices), opened from the same stored events (`github.push`, `github.rebase`). `commit_result(...)`: the result of
  the `github.commit` that created one of them, found the same way (where a merge commit was made, `github.push`).
- `task_pulls(...)`: the pull requests a task opened or found with `github.create_pull_request`, the same way (the
  run a `github.rerun` names must belong to one of them, ADR-552).
- `task_verdicts(...)`: the `review.verdict` results of the task that ran on any device of its workgroup, the same way,
  with the session and the time of their signed headers (`github.list_reviews`).
- `registered_outcome(...)`: the outcome of one operation of the task that ran on another device, the same way
  (`get_operation` of a session that moved devices, ADR-4685).
- `pushed(...)`: what the event of a succeeded `github.push` saved for its task (`contexts.gittree.record_push_of_task`:
  a session of the task on this device may have made the commit, ADR-4681 section 8).
- `fetch_named(...)`: a device that began the workgroup's scope at its present position (ADR-538 section 6a) keeps no
  result written before; the attested results of `task_commits`/`task_pulls` and the original of a duplicate
  (`pipeline._duplicate`) are fetched as named, by their operation.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from agent_runner import taskseal
from agent_runner.crypto.encoding import is_b64u
from agent_runner.operations import records
from agent_runner.operations.stored import open_stored
from agent_runner.orgs.db import session as store_session
from agent_runner.queries import device_api

INVALID = "result_invalid"
ERROR_STATUSES = frozenset({"failed", "rejected", "denied", "expired"})
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_CODE_RE = re.compile(r"^[a-z][a-z_]{0,63}$")
_TAG_CHARS = 43
"""A dedupe tag is the b64u text of 32 bytes (`contracts/common.json#/$defs/b64u_32`)."""
_OPTIONAL = frozenset({"connection_of", "dedupe_tag"})


@dataclass(frozen=True)
class Outcome:
    status: str
    """`succeeded`, or the error status of the original (`failed`, `rejected`, `denied`, `expired`)."""
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


def outcome_of(body: Mapping[str, Any]) -> Outcome | None:
    """The outcome of an `operation.result` body, None when it is not a well-formed final result."""
    status, result, error = body.get("status"), body.get("result"), body.get("error")
    connection = body.get("connection_of")
    if "connection_of" in body and not (isinstance(connection, str) and _UUID_RE.fullmatch(connection)):
        return None
    tag = body.get("dedupe_tag")
    if "dedupe_tag" in body and not (isinstance(tag, str) and len(tag) == _TAG_CHARS and is_b64u(tag)):
        return None
    keys = set(body) - _OPTIONAL
    if status == "succeeded" and isinstance(result, dict) and keys == {"operation_id", "status", "result"}:
        return Outcome("succeeded", result=result)
    well_formed = isinstance(error, dict) and isinstance(error.get("code"), str) and _CODE_RE.fullmatch(error["code"])
    if status in ERROR_STATUSES and well_formed and keys == {"operation_id", "status", "error"}:
        assert isinstance(error, dict)
        return Outcome(str(status), error=error)
    return None


def valid(header: Mapping[str, object], body: Mapping[str, Any]) -> bool:
    ref = header.get("ref")
    return (
        isinstance(ref, str)
        and _UUID_RE.fullmatch(ref) is not None
        and body.get("operation_id") == ref
        and outcome_of(body) is not None
    )


@dataclass(frozen=True)
class Pushed:
    """The commits a push of the task brought onto `branch` (`pushed`)."""

    task_id: str
    branch: str
    commits: frozenset[str]


def pushed(header: Mapping[str, object], body: Mapping[str, Any]) -> Pushed | None:
    """The pushed commit and the commits before it that a verified `operation.result` event names, None for any other
    result. The signature of a device of the workgroup over the task and the exact shape of a push's result
    (`records.shaped`) are the proof: that device saw GitHub's branch at the commit."""
    task, outcome = header.get("task"), outcome_of(body)
    result = None if outcome is None else outcome.result
    if result is None or not isinstance(task, str) or not _UUID_RE.fullmatch(task):
        return None
    if not records.shaped(PUSH_TYPE, result) or not isinstance(result["branch"], str):
        return None
    listed = result.get("commits")
    named = [result["sha"], *(item.get("sha") for item in _objects(listed))]
    return Pushed(task, result["branch"], frozenset(sha for sha in named if isinstance(sha, str)))


def _objects(found: object) -> list[dict[str, Any]]:
    return [item for item in found if isinstance(item, dict)] if isinstance(found, list) else []


async def keep(
    conn: AsyncConnection[Any],
    *,
    operation_id: str,
    event_id: str,
    org_id: str,
    wg_id: str,
    author_sig: str,
    sealed: Mapping[str, object],
) -> bool:
    cur = await conn.execute(
        "INSERT INTO runner.operation_result (operation_id, event_id, org_id, wg_id, author_sig, sealed)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        # sealed once more with the task's key: the workgroup's key alone opens no local copy (`taskseal`, ADR-776)
        (operation_id, event_id, org_id, wg_id, author_sig, Jsonb(taskseal.wrap_event(dict(sealed)))),
    )
    return cur.rowcount == 1


def _local(row: records.Operation) -> Outcome | None:
    if row.state == "succeeded" and row.result is not None:
        return Outcome("succeeded", result=row.result)
    if row.state == "failed" and row.error_code is not None:
        error: dict[str, Any] = {"code": row.error_code}
        if row.retryable is not None:
            error["retryable"] = row.retryable
        return Outcome("failed", error=error)
    return None


async def original_outcome(
    conn: AsyncConnection[Any], storage_key: bytes, operation_id: str, *, wg_id: str, tag: str | None
) -> Outcome | None:
    """Only an original of the same workgroup counts (a guest receives plaintext of its own workgroup only, 00 §3
    B4), and only one with the requesting operation's dedupe tag, local or remote; anything else the hub names is
    ignored."""
    if tag is None:
        return None
    row = await records.get(conn, operation_id)
    if row is not None and (row.wg_id != wg_id or row.dedupe_tag != tag):
        return None
    if row is not None:
        found = _local(row)
        if found is not None:
            return found
    body = await _first_stored(conn, storage_key, operation_id, wg_id=wg_id)
    if body is None or body.get("dedupe_tag") != tag:
        return None
    return outcome_of(body)


async def _first_stored(
    conn: AsyncConnection[Any], storage_key: bytes, operation_id: str, *, wg_id: str
) -> dict[str, Any] | None:
    """The body of the first stored `operation.result` event of the operation in the workgroup, opened into memory."""
    cur = await conn.execute(
        "SELECT wg_id::text, author_sig, sealed FROM runner.operation_result WHERE operation_id = %s AND wg_id = %s"
        " ORDER BY received_at, event_id LIMIT 1",
        (operation_id, wg_id),
    )
    stored = await cur.fetchone()
    if stored is None:
        return None
    return await open_stored(conn, storage_key, str(stored[0]), stored[2], str(stored[1]))


async def task_commits(
    conn: AsyncConnection[Any],
    task_id: str,
    *,
    wg_id: str,
    storage_key: bytes,
    attested: Sequence[records.Attested] = (),
) -> set[str]:
    """Commit SHAs the task created, on whichever device of its workgroup it ran (`github.push`, `github.rebase`;
    `records.created_commit` of its succeeded `github.commit` and `github.rebase` operations).

    Those of this device come from its rows (`records.task_commits`). Those of another device - a session that moved
    devices made its commits there - come from `attested`, the hub's registration: the hub accepts an operation only
    from the device its session runs on and a `result_event_id` only when it names that device's own `operation.result`
    of that operation (`agent_hub.outbox.handlers_operation`). The result itself is the verified event this device
    keeps (`runner.operation_result`, every device of the workgroup, `keep`): exactly the attested event, opened again
    with its signature, and its signed header must name the task, its body the operation, in the task's workgroup.
    Nothing else attributes a commit: a device of the workgroup cannot attribute one by sending events alone."""
    found = await records.task_commits(conn, task_id)
    for op_type, result in await _attested_results(
        conn, task_id, wg_id=wg_id, storage_key=storage_key, attested=attested, types=records.TASK_COMMIT_TYPES
    ):
        sha = records.created_commit(op_type, result)
        if sha is not None:
            found.add(sha)
    return found


async def _attested_results(
    conn: AsyncConnection[Any],
    task_id: str,
    *,
    wg_id: str,
    storage_key: bytes,
    attested: Sequence[records.Attested],
    types: Sequence[str],
) -> list[tuple[str, dict[str, Any]]]:
    """The succeeded results of the attested operations of `types` (`task_commits`): exactly the attested pair of
    operation and result event, opened again with its signature, whose signed header names the task and whose result
    has the exact shape of the type the hub named (`records.shaped`)."""
    found = await _attested(conn, task_id, wg_id=wg_id, storage_key=storage_key, attested=attested, types=types)
    return [(item.type, item.result) for item in found]


@dataclass(frozen=True)
class AttestedResult:
    """A succeeded result of another device (`_attested`): the operation, its type, the signed result and the session
    and time its signed header names."""

    operation_id: str
    type: str
    result: dict[str, Any]
    session_id: str
    at: str


async def _attested(
    conn: AsyncConnection[Any],
    task_id: str,
    *,
    wg_id: str,
    storage_key: bytes,
    attested: Sequence[records.Attested],
    types: Sequence[str],
) -> list[AttestedResult]:
    """`_attested_results` with the session and the time of each result's signed header, oldest first."""
    # each attested pair of operation and result event, with the type the hub named for it
    pairs = {(item.operation_id, item.result_event_id): item.type for item in attested if item.type in types}
    cur = await conn.execute(
        "SELECT operation_id::text, event_id::text, author_sig, sealed, sealed->'header'->>'session',"
        " sealed->'header'->>'ts' FROM runner.operation_result"
        " WHERE event_id = ANY(%s::uuid[]) AND wg_id = %s AND sealed->'header'->>'task' = %s",
        ([event for _operation, event in pairs], wg_id, str(task_id)),
    )
    found = []
    for operation_id, event_id, author_sig, sealed, session, at in await cur.fetchall():
        op_type = pairs.get((operation_id, event_id))
        if op_type is None:  # the event of another attested operation: exactly the attested pair counts
            continue
        body = await open_stored(conn, storage_key, wg_id, sealed, str(author_sig))
        outcome = None if body is None or body.get("operation_id") != operation_id else outcome_of(body)
        result = None if outcome is None else outcome.result
        # the signed result must show the type the hub named: its exact shape (`records.shaped`)
        if result is not None and records.shaped(op_type, result):
            found.append(AttestedResult(operation_id, op_type, result, str(session or ""), str(at or "")))
    return sorted(found, key=lambda item: (item.at, item.operation_id))


async def registered_outcome(
    context: Any, pool: Any, found: device_api.Registered, *, task_id: str, wg_id: str, storage_key: bytes
) -> Outcome | None:
    """The outcome of an operation of the task that another device ran, from exactly the result event the hub
    registered for it (`queries.device_api.registered`): fetched when this device does not keep it yet, opened again
    with its signature, its signed header naming the task and its body the operation. None without such an event."""
    if found.result_event_id is None:
        return None
    await fetch_named(context, pool, wg_id, {found.operation_id: found.result_event_id})
    async with store_session(pool) as conn:
        cur = await conn.execute(
            "SELECT author_sig, sealed FROM runner.operation_result WHERE event_id = %s AND operation_id = %s"
            " AND wg_id = %s AND sealed->'header'->>'task' = %s",
            (found.result_event_id, found.operation_id, wg_id, task_id),
        )
        stored = await cur.fetchone()
        body = None if stored is None else await open_stored(conn, storage_key, wg_id, stored[1], str(stored[0]))
    return None if body is None or body.get("operation_id") != found.operation_id else outcome_of(body)


VERDICT_TYPE = "review.verdict"
VERDICTS_READ = device_api.MAX_OPERATIONS
"""At most the newest registered verdicts of a task `task_verdicts` opens; more make its answer incomplete."""


@dataclass(frozen=True)
class TaskVerdicts:
    """The verdicts of a task on every device (`task_verdicts`) and whether every one the hub registered was read."""

    found: list[AttestedResult]
    complete: bool
    """False when the hub could not be read or a verdict it registered did not open with its signed result: the list
    may lack a verdict, and `github.list_reviews` says so (`truncated`), never silently."""


async def task_verdicts(context: Any, pool: Any, task_id: str, *, wg_id: str, storage_key: bytes) -> TaskVerdicts:
    """The succeeded `review.verdict` operations of the task that ran on any device of its workgroup, as the hub
    registered them (`queries.device_api.task_operations`), each with its signed result (`verdict_id`, `repo`,
    `number`, `head_sha`, `outcome`, `profile`) and the session and time of its signed header, oldest first.
    `github.list_reviews` read only this device's rows, so a verdict of a review subagent the hub placed on another
    device (ADR-631 section 7) or of an earlier session of the task on another device was missing from its answer
    (second live test of the coordinator mode, 2026-12-21: two verdicts of head `bf04fbf` not listed). A hub that
    cannot be read, more registered verdicts than `VERDICTS_READ` (the newest are read), or a registered verdict whose
    signed result this device cannot fetch or open, adds nothing and makes the answer incomplete
    (`TaskVerdicts.complete` False), which the caller shows."""
    every = await device_api.task_operations(context, task_id, (VERDICT_TYPE,))
    if every is None:
        return TaskVerdicts([], complete=False)
    if not every:
        return TaskVerdicts([], complete=True)
    attested = every[-VERDICTS_READ:]  # oldest first: the cut keeps the newest
    await fetch_named(context, pool, wg_id, {item.operation_id: item.result_event_id for item in attested})
    async with store_session(pool) as conn:
        found = await _attested(
            conn, task_id, wg_id=wg_id, storage_key=storage_key, attested=attested, types=(VERDICT_TYPE,)
        )
    read_all = len(every) == len(attested) and len(found) == len({item.operation_id for item in attested})
    return TaskVerdicts(found, complete=read_all)


async def fetch_named(context: Any, pool: Any, wg_id: str, operations: Mapping[str, str | None]) -> None:
    """The `operation.result` events of `operations` (operation ID -> the attested result event ID, or None for any
    result of it) this device does not keep yet, fetched as named (`ref` the operation, `inbox.pull.Inbox.fetch`): at
    or below the position this device began the workgroup's scope at (ADR-538 section 6a: it loaded no history), and
    above its cursor, whatever the pull still has before them. A fetch that fails is said
    (`runner.operations result_fetch_failed`) and adds nothing: the readers fail closed as with a hub that does not
    answer."""
    from agent_runner.inbox.pull import FetchFailed, inbox_for  # noqa: PLC0415 - the inbox imports the consumers

    inbox = inbox_for(context) if getattr(context, "identity", None) is not None else None
    if inbox is None or not operations:
        return
    async with store_session(pool) as conn:
        cur = await conn.execute(
            "SELECT operation_id::text, event_id::text FROM runner.operation_result"
            " WHERE operation_id = ANY(%s::uuid[]) AND wg_id = %s",
            (sorted(operations), wg_id),
        )
        kept = await cur.fetchall()
    for operation_id, wanted in sorted(operations.items()):
        if any(row[0] == operation_id and wanted in (None, row[1]) for row in kept):
            continue
        try:
            await inbox.fetch(wg_id, ("operation.result",), ref=operation_id, ahead=True)
        except FetchFailed as exc:
            context.log.write(f"runner.operations result_fetch_failed operation_id={operation_id} error={exc}\n")
            context.log.flush()


PULL_TYPE = "github.create_pull_request"
_PULL_URL_RE = re.compile(r"^https://[^/]+/([A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100})/pull/([1-9][0-9]{0,9})$")
PUSH_TYPE = "github.push"
_PUSH_URL_RE = re.compile(r"https?://[^/]+/([A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100})/tree/")
"""The page of a pushed branch; the group is the repository it was pushed to (`_pushed_for`)."""


async def task_pulls(
    context: Any, pool: Any, task_id: str, *, wg_id: str, storage_key: bytes, hub: bool = False
) -> set[tuple[str, int]]:
    """The pull requests of the task as `(repo in lower case, number)` (`github.rerun`, ADR-552): every pull request a
    `github.create_pull_request` of the task opened or found open (`existing`, the pull request a person or another
    device opened) on this device - a succeeded operation, or a duplicate whose original of its workgroup with its
    dedupe tag succeeded (`original_outcome`) - and, with `hub`, those of its operations the hub registered on another
    device of the workgroup (a session that moved devices; the repository from the pull request's `url` of the signed
    result, `_attested_results`). A hub that does not answer adds nothing (fail closed)."""
    found: set[tuple[str, int]] = set()
    async with store_session(pool) as conn:
        cur = await conn.execute(
            "SELECT params->>'repo', state, result, duplicate_of::text, wg_id::text, dedupe_tag FROM runner.operation"
            " WHERE task_id = %s AND type = %s"
            " AND (state = 'succeeded' OR (state = 'duplicate' AND duplicate_of IS NOT NULL))",
            (task_id, PULL_TYPE),
        )
        for repo, state, stored, duplicate_of, row_wg, tag in await cur.fetchall():
            result = stored
            if state == "duplicate":
                # the same rule as the pipeline's (`_original`): the original counts only in the duplicate's workgroup
                # and with its dedupe tag, so it is the request the hub matched, never another one it names
                original = await original_outcome(conn, storage_key, duplicate_of, wg_id=row_wg, tag=tag)
                result = None if original is None else original.result
            number = None if result is None else result.get("number")
            if type(number) is int:
                found.add((str(repo).lower(), number))
    if not hub:
        return found
    attested = await device_api.succeeded_operations(context, task_id, (PULL_TYPE,))
    await fetch_named(context, pool, wg_id, {item.operation_id: item.result_event_id for item in attested})
    async with store_session(pool) as conn:
        results = await _attested_results(
            conn, task_id, wg_id=wg_id, storage_key=storage_key, attested=attested, types=(PULL_TYPE,)
        )
    for _op_type, result in results:
        match = _PULL_URL_RE.fullmatch(str(result["url"]))
        if match is not None and int(match.group(2)) == result["number"]:
            found.add((match.group(1).lower(), int(result["number"])))
    return found


async def own_commits(
    context: Any, pool: Any, task_id: str, *, wg_id: str, storage_key: bytes, needed: str | None = None
) -> set[str]:
    """The commits of the task (`task_commits`, store `pool`): this device's rows first; the hub's registration of the
    task's operations (`queries.device_api.succeeded_operations`) is read only when `needed` is not among them (`None`:
    always), so a session that never moved costs no hub read. A hub that does not answer leaves this device's rows
    (fail closed)."""
    async with store_session(pool) as conn:
        found = await records.task_commits(conn, task_id)
    if needed is not None and needed in found:
        return found
    attested = await device_api.succeeded_operations(context, task_id, records.TASK_COMMIT_TYPES)
    await fetch_named(context, pool, wg_id, {item.operation_id: item.result_event_id for item in attested})
    async with store_session(pool) as conn:
        return await task_commits(conn, task_id, wg_id=wg_id, storage_key=storage_key, attested=attested)


class Unread(Exception):
    """What the task did on another device could not be read: the hub did not name its operations, or a result it named
    could not be fetched or opened. Never the same as an operation that is not there."""


async def _elsewhere(context: Any, pool: Any, task_id: str, types: Sequence[str]) -> list[records.Attested]:
    """The task's succeeded operations of `types` on another device as the hub registered them, in the order they ended
    (their result events are UUIDv7); `Unread` when the hub does not name them."""
    every = await device_api.task_operations(context, task_id, types)
    if every is None:
        raise Unread
    async with store_session(pool) as conn:
        here = await records.ran_here(conn, [item.operation_id for item in every])
    return sorted((item for item in every if item.operation_id not in here), key=lambda item: item.result_event_id)


async def commit_result(
    context: Any, pool: Any, task_id: str, sha: str, *, wg_id: str, storage_key: bytes, whole: bool = False
) -> dict[str, Any] | None:
    """The result of the task's `github.commit` that created `sha`, on whichever device it ran: this device's row
    first, else the attested signed result of another device, read as `own_commits` reads it (`_attested_results`).
    None for a commit of another type (`github.rebase`) and when the hub does not answer; with `whole`, a history that
    could not be read whole and does not name the commit is `Unread`."""
    async with store_session(pool) as conn:
        found = await records.commit_result(conn, task_id, sha)
    if found is not None:
        return found
    types = ("github.commit",)
    if whole:
        attested = await _elsewhere(context, pool, task_id, types)
    else:
        attested = await device_api.succeeded_operations(context, task_id, types)
    await fetch_named(context, pool, wg_id, {item.operation_id: item.result_event_id for item in attested})
    async with store_session(pool) as conn:
        remote = await _attested_results(
            conn, task_id, wg_id=wg_id, storage_key=storage_key, attested=attested, types=types
        )
    made = next((result for _type, result in reversed(remote) if result["commit_sha"] == sha), None)
    if made is None and whole and len(remote) < len(attested):
        raise Unread
    return made


def _pushed_for(result: Mapping[str, Any]) -> str:
    """The repository (`owner/name` in lower case) the branch of a `github.push` belongs to, from the signed result
    alone: a push to a fork names it (`fork_of`), one to the repository itself was pushed there (`url`). `Unread` for a
    fork's push of a runner of before `fork_of`: neither the fork's owner nor its name says what it is a fork of."""
    if "fork" in result:
        found = result.get("fork_of")
    else:
        match = _PUSH_URL_RE.match(str(result["url"]))
        found = None if match is None else match.group(1)
    if not isinstance(found, str):
        raise Unread
    return found.lower()


async def branch_fork(
    context: Any, pool: Any, task_id: str, repo: str, branch: str, *, wg_id: str, storage_key: bytes
) -> tuple[bool, str] | None:
    """Whether the task's newest write of `branch` was made in a fork of `repo`, with the ID of its `operation.result`
    event: facts for the hub, which decides where the branch goes on (`github.branch_home`). The newest counts on
    whichever device it ran: a session that came back to a device finds its older rows here (`records.branch_fork`), so
    the pushes on another device that ended later are read first, newest first, each from its attested signed result
    (`_attested_results`), which names the repository the branch belongs to (`_pushed_for`): another repository's branch
    of that name decides nothing. None without any write; `Unread` when the hub does not name them, or a later one could
    not be read or does not name its repository before the newest write of the branch was found."""
    async with store_session(pool) as conn:
        found = await records.branch_fork(conn, task_id, repo, branch)
    since = "" if found is None else found[1]
    types = (PUSH_TYPE,)
    for item in reversed(await _elsewhere(context, pool, task_id, types)):
        if item.result_event_id < since:
            break
        await fetch_named(context, pool, wg_id, {item.operation_id: item.result_event_id})
        async with store_session(pool) as conn:
            read = await _attested_results(
                conn, task_id, wg_id=wg_id, storage_key=storage_key, attested=[item], types=types
            )
        if not read:
            raise Unread
        result = read[0][1]
        if result["branch"] == branch and _pushed_for(result) == repo.lower():
            return "fork" in result, item.result_event_id
    return found
