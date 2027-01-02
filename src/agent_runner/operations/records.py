"""Operation rows of the runner store (02-data-model.md section 4 `operation`, migration 0004; 05-runner.md section 12).

One row per `operation.request` the guest journaled, keyed by the guest's `operation_id`, with the plaintext
parameters (local only). States are those of the hub (`contracts/common.json#/$defs/operation_state`):

| State | Meaning on this device |
|---|---|
| `received` | journaled; formal checks, dedupe tag and registration at the hub are running |
| `rejected`, `denied` | the hub's decision (local rejections are registered as `rejected`); final |
| `duplicate` | the hub found an original holding the slot; final once the session got its answer |
| `accepted` | registered; the executor has not started |
| `executing` | the executor runs (`operation_transition executing` written) |
| `succeeded`, `failed` | the executor's outcome (`operation.result` event and transition written); final |
| `expired` | 10 min in `received` without a decision of the hub (`hub_unreachable`); final |

`answer` is the outcome given (or to be given) to the session's pending MCP call; `answered_at` is set once the guest
took it.

**Sealed with the task's key** (ADR-776 section 2a, migration `0083_sealed_results`): a result and an answer never reach
the store in plaintext. `update` seals the whole value with the key of the operation's task (`agent_runner.taskkeys`,
context `storage.operation_context`) into `result_ct` / `answer_ct`, and keeps in the plain columns only what other
rows are found by: `result` holds the reference keys of its type (`REFERENCES`: commit and pull request numbers, SHAs,
branch, run IDs - never content; `{}` for every other type, so `loki.query`, `dfx.debug`, `mail.find` and the like keep
nothing readable), `answer` only `{operation_id, status}`. `get` opens both again. The task's wipe destroys the key, so
every copy of the ciphertext - dead row versions, WAL, a clone of the store - stays unreadable. A row whose key is gone
(a store restored from before the wipe) reads with the reference keys and the short answer only. A row written before
this change has no ciphertext and reads as it was stored.

A **held** operation (KOR-25, migration 0015, 05-runner.md section 12 step 3) stays `received` with `held_reason`
(`github_connection`, or `github_access` with its next step `held_next`: migration 0019, KOR-65), `held_repo` (the
checked repository of its `session.status` `waiting` event, if any),
`held_until` (the request plus 15 min), `held_notified_at` (when its `waiting` event was written), `held_ended_at`
(when the hold ended: the task owner connected, the session ended, or `held_until` passed) and `held_credential`
(the GitHub generation of the device the last check refused, `credentials.identities.generation`, KOR-47). `actor_id`
is the acting user stamped at the receipt (migration 0016, HOT-14), kept for the audit only; `owner_id` is read with
the row: the task owner, whose released GitHub records alone the operation may open (ADR-636). It is held while
`held_until` is set and `held_ended_at` is not (`held`). `held_count` and `last_waiting` serve the flood limits per
session.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from agent_runner import bulkio, taskkeys
from agent_runner.crypto import storage
from agent_runner.crypto.errors import CryptoError

STATES = frozenset(
    {"received", "rejected", "accepted", "duplicate", "denied", "executing", "succeeded", "failed", "expired"}
)
FINAL = frozenset({"rejected", "denied", "duplicate", "succeeded", "failed", "expired"})
OPEN = ("received", "accepted", "executing")
JSON_COLUMNS = frozenset({"params", "result", "local_error", "checked", "registration", "answer", "held_next"})
COLUMNS = frozenset(
    {
        "state",
        "result",
        "error_code",
        "dedupe_tag",
        "attempt",
        "local_error",
        "checked",
        "registration",
        "duplicate_of",
        "child_session_id",
        "result_event_id",
        "retryable",
        "answer",
        "answered_at",
        "held_reason",
        "held_repo",
        "held_until",
        "held_notified_at",
        "held_ended_at",
        "held_credential",
        "held_next",
        "result_ct",
        "answer_ct",
    }
)
_SELECT = (
    "SELECT id::text AS id, session_id::text AS session_id, task_id::text AS task_id, wg_id::text AS wg_id,"
    " org_id::text AS org_id, vm_id, pending_id::text AS pending_id, type, state, params, result, error_code,"
    " dedupe_tag, attempt, requested_at, idempotency_key, local_error, checked, registration,"
    " duplicate_of::text AS duplicate_of, child_session_id::text AS child_session_id,"
    " result_event_id::text AS result_event_id, retryable, answer, answered_at, created_at,"
    " held_reason, held_repo, held_until, held_notified_at, held_ended_at, held_credential, held_next,"
    " actor_id::text AS actor_id, actor_typed, EXTRACT(EPOCH FROM (now() - created_at))::float8 AS age, result_ct,"
    " answer_ct,"
    " (SELECT s.credential_owner::text FROM runner.session s WHERE s.id = runner.operation.session_id) AS owner_id"
    " FROM runner.operation"
)


@dataclass(frozen=True)
class Operation:
    id: str
    session_id: str
    task_id: str
    wg_id: str
    org_id: str
    vm_id: str
    pending_id: str
    type: str
    state: str
    params: dict[str, Any]
    result: dict[str, Any] | None
    error_code: str | None
    dedupe_tag: str | None
    attempt: int
    requested_at: str
    idempotency_key: str | None
    local_error: dict[str, Any] | None
    checked: dict[str, Any] | None
    registration: dict[str, Any] | None
    duplicate_of: str | None
    child_session_id: str | None
    result_event_id: str | None
    retryable: bool | None
    answer: dict[str, Any] | None
    answered_at: datetime | None
    created_at: datetime
    held_reason: str | None
    held_repo: str | None
    held_until: datetime | None
    held_notified_at: datetime | None
    held_ended_at: datetime | None
    held_credential: int | None
    held_next: dict[str, Any] | None
    """The next step of an operation held for repository access (`github_access`, migration 0019, KOR-65)."""
    actor_id: str | None
    """The acting user stamped at the receipt (`credentials.acting`): the person the audit names as `triggered_by`;
    it decides nothing (KONZEPT E-72, ADR-636). None: nobody known."""
    actor_typed: bool
    """The turn the operation came from was typed into the pane (stamped at the receipt, migration
    `20261210131327_operation_actor_typed`): `actor_id` is then the attached writer, a guess for the audit (ADR-636
    point 5)."""
    age: float
    """Seconds since the row was written (store clock)."""
    owner_id: str | None = None
    """The task owner (`runner.session.credential_owner` of the operation's session): the only person whose GitHub
    records the operation may open, while released to its workgroup (`credentials.acting.identity_user`); None while
    the session is not known."""

    @property
    def held(self) -> bool:
        """The operation is held for its task owner's GitHub connection (KOR-25, HOT-14, ADR-636)."""
        return self.held_until is not None and self.held_ended_at is None


SEALED = ("result", "answer")
"""The columns sealed with the task's key (module docstring), each with its `<column>_ct`."""
ANSWER_KEYS = ("operation_id", "status")
"""What `answer` keeps in plaintext (`pending_work`, the pipeline's state of the answer)."""


async def task_key(task_id: str, *, create: bool = True) -> bytes | None:
    """The sealing key of the task (`taskkeys.TaskKeys.key`), read - and on its first use made - in the bulk-file
    pool, never on the event loop (`bulkio`). A writer loads it before its transaction (`update(conn, id, key, ...)`),
    so no file work runs while the transaction is open; a key this process already holds needs none at all."""
    keys = taskkeys.current()
    return keys.cached(task_id) or await bulkio.run(keys.key, task_id, create=create)


async def _row(data: Mapping[str, Any]) -> Operation:
    found = dict(data)
    blobs = {column: found.pop(f"{column}_ct", None) for column in SEALED}
    if any(blob is not None for blob in blobs.values()):
        key = await task_key(found["task_id"], create=False)
        for column, blob in blobs.items():
            opened = None if key is None or blob is None else _open(key, found["id"], column, bytes(blob))
            if opened is not None:
                found[column] = opened
    # a row whose sealed result does not open (another key, or none yet) keeps its plain references: the device-only
    # keys stay in the column, never in an `Operation`, the one form anything sent from here is made of (`DEVICE_ONLY`)
    if isinstance(found.get("result"), Mapping):
        found["result"] = stripped(found["result"])
    return Operation(**found)


def _open(key: bytes, operation_id: str, column: str, blob: bytes) -> dict[str, Any] | None:
    """The sealed value, None when the task's key is another one (a store restored from before a wipe)."""
    try:
        plain = storage.open_local(key, taskkeys.PURPOSE, storage.operation_context(operation_id, column), blob)
    except CryptoError:
        return None
    value = json.loads(plain)
    return value if isinstance(value, dict) else None


def references(op_type: str, result: Mapping[str, Any]) -> dict[str, Any]:
    """What `result` keeps in plaintext for `op_type` (`REFERENCES`); `{}` for a type without references."""
    kept = {key: result[key] for key in REFERENCES.get(op_type, ()) if key in result}
    head = kept.get("head")
    if isinstance(head, Mapping):
        kept["head"] = {key: head[key] for key in ("ref", "sha") if key in head}
    return kept


DEVICE_ONLY = ("head_repo_id", "head_repo_id_kept", "undecided_by")
"""The keys of a result only this device's plain `result` column keeps (`contexts.store.pull_of_branch`): GitHub's
immutable ID of the repository of the head, and whether the response cache gave it (`github.ops.confirmed`); and of a
pull request found after a lost answer that another session may have opened, the IDs of what that session sent
(`operations.creations`). The session's answer, the `operation.result` event and the sealed result never name them
(`stripped`), so no contract, no guest, no hub and no older runner sees a key it does not know. One rule: nothing
leaves the device without `stripped` - a fresh result in `pipeline._finish`, the sealed one in `_sealed`,
every `Operation` read from the store in `_row` (also a duplicate's original whose sealed result does not open,
answered from its plain references), and a central executor's result in `central.operations.Executor`; only SQL on
the plain column reads them."""


def stripped(result: Mapping[str, Any]) -> dict[str, Any]:
    """`result` without the `DEVICE_ONLY` keys: what the session, the event and the sealed row get."""
    return {key: value for key, value in result.items() if key not in DEVICE_ONLY}


async def _sealed(
    conn: AsyncConnection[Any], operation_id: str, fields: dict[str, object], key: bytes | None
) -> dict[str, object]:
    """`fields` with a result and an answer sealed into their `_ct` columns (module docstring); `key` is the task's
    (`task_key`), loaded here when the caller did not."""
    present = [column for column in SEALED if fields.get(column) is not None]
    if not present:
        return fields
    cur = await conn.execute("SELECT task_id::text, type FROM runner.operation WHERE id = %s", (operation_id,))
    row = await cur.fetchone()
    if row is None:
        return fields
    task_id, op_type = str(row[0]), str(row[1])
    if key is None:
        key = await task_key(task_id)
    assert key is not None
    out = dict(fields)
    for column in present:
        value = fields[column]
        assert isinstance(value, Mapping)
        sealed = stripped(value) if column == "result" else value  # the device-only keys stay in `result` alone
        plain = json.dumps(sealed, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        context = storage.operation_context(operation_id, column)
        out[f"{column}_ct"] = storage.seal_local(key, taskkeys.PURPOSE, context, plain)
        if column == "result":
            out[column] = references(op_type, value)
        else:
            out[column] = {key: value[key] for key in ANSWER_KEYS if key in value}
    return out


async def insert(
    conn: AsyncConnection[Any],
    *,
    operation_id: str,
    session_id: str,
    task_id: str,
    wg_id: str,
    org_id: str,
    vm_id: str,
    pending_id: str,
    op_type: str,
    params: Mapping[str, Any],
    requested_at: str,
    idempotency_key: str | None,
    local_error: Mapping[str, Any] | None,
    actor_id: str | None,
    actor_typed: bool = False,
) -> bool:
    """Record a journaled request in `received`; False when the operation ID is known already (a re-read page)."""
    cur = await conn.execute(
        "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, vm_id, pending_id, type, state, params,"
        " requested_at, idempotency_key, local_error, actor_id, actor_typed) VALUES (%s, %s, %s, %s, %s, %s, %s, %s,"
        " 'received', %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
        (
            operation_id,
            session_id,
            task_id,
            wg_id,
            org_id,
            vm_id,
            pending_id,
            op_type,
            Jsonb(dict(params)),
            requested_at,
            idempotency_key,
            None if local_error is None else Jsonb(dict(local_error)),
            actor_id,
            actor_typed,
        ),
    )
    return cur.rowcount == 1


async def get(conn: AsyncConnection[Any], operation_id: str) -> Operation | None:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_SELECT + " WHERE id = %s", (operation_id,))
        found = await cur.fetchone()
    return None if found is None else await _row(found)


async def update(
    conn: AsyncConnection[Any], operation_id: str, sealing_key: bytes | None = None, /, **fields: object
) -> None:
    """Set columns of `COLUMNS` (JSON columns as JSON) and `updated_at`; a result or an answer is sealed with the
    task's key (module docstring), `sealing_key` when the caller loaded it before its transaction (`task_key`)."""
    unknown = set(fields) - COLUMNS
    if unknown or not fields:
        raise ValueError(f"not updatable: {sorted(unknown)}")
    if "state" in fields and fields["state"] not in STATES:
        raise ValueError(f"unknown operation state: {fields['state']!r}")
    for column in SEALED:
        if column in fields and fields[column] is None:
            fields = {**fields, f"{column}_ct": None}
    fields = await _sealed(conn, operation_id, fields, sealing_key)
    names = sorted(fields)
    values = [
        Jsonb(fields[name]) if name in JSON_COLUMNS and fields[name] is not None else fields[name] for name in names
    ]
    assignments = ", ".join(f"{name} = %s" for name in names)
    await conn.execute(
        f"UPDATE runner.operation SET {assignments}, updated_at = now() WHERE id = %s",
        (*values, operation_id),
    )


async def pending_work(conn: AsyncConnection[Any], answer_window_s: float) -> list[str]:
    """IDs of the operations the pipeline still has to work on, oldest first: open states, and final ones younger
    than `answer_window_s` whose answer the guest has not taken yet."""
    cur = await conn.execute(
        "SELECT id::text FROM runner.operation WHERE state IN ('received', 'accepted', 'executing')"
        " OR (answered_at IS NULL AND (answer IS NOT NULL OR state = 'duplicate')"
        " AND created_at > now() - make_interval(secs => %s)) ORDER BY created_at, id",
        (answer_window_s,),
    )
    return [str(row[0]) for row in await cur.fetchall()]


async def key_conflict(conn: AsyncConnection[Any], op: Operation, *, epoch: int, tag: str, window_s: int) -> bool:
    """Whether another operation of the task and type registered the idempotency key of `op` with another dedupe tag
    of the same epoch within `window_s` and holds its slot (`accepted|executing|succeeded`, as H5 of 03-api.md section
    8.3; KOR-28). Tags of different epochs cannot be compared (04-crypto.md section 4.10)."""
    cur = await conn.execute(
        "SELECT 1 FROM runner.operation WHERE task_id = %s AND type = %s AND idempotency_key = %s AND id <> %s"
        " AND state IN ('accepted', 'executing', 'succeeded')"
        " AND dedupe_tag IS NOT NULL AND dedupe_tag <> %s AND registration->'dedupe'->'epoch' = %s"
        " AND created_at > now() - make_interval(secs => %s) LIMIT 1",
        (op.task_id, op.type, op.idempotency_key, op.id, tag, Jsonb(epoch), window_s),
    )
    return await cur.fetchone() is not None


REFERENCES: dict[str, tuple[str, ...]] = {
    "github.commit": ("commit_sha", "parent_sha", "tree_sha", "files_changed", "merge_parent", "fork"),
    "github.rebase": (
        *("branch", "onto", "upstream", "old_sha", "new_sha", "base_sha", "commits", "up_to_date", "url", "written"),
        *("head_repo_id", "head_repo_id_kept"),
    ),
    # `contexts.involvement.head_of`, `contexts.store.head_of_branch`; the repository it moved (`involvement.target`)
    "github.push": ("sha", "fork", "head_repo_id", "head_repo_id_kept"),
    "github.create_pull_request": (
        *("number", "url", "id", "draft", "existing", "fork"),
        *("head_repo_id", "undecided_by"),  # `operations.creations`: who opened it is undecided
    ),
    "github.create_branch": ("branch", "sha", "fork"),  # `watch.MOVED`: a fork's pull request moved into the repo
    "github.bundle": ("head_sha",),
    "github.checkout": ("commit_sha", "repo"),
    "github.comment": ("a38",),
    "github.get_pull_request": ("head", "state", "head_repo_id"),  # `contexts.store.pull_of_branch`: `open` or `closed`
    "github.get_issue": ("state", "pull_request"),  # the same, of an issue that is a pull request
    "github.merge_base": ("branch", "up_to_date", "head_repo_id"),  # `contexts.involvement.UNMOVED`
    "test.run": ("run_id",),
    "review.verdict": ("profile",),
}
"""The keys of a result kept in plaintext in `result` because rows are found by them in SQL (`reviews.store`,
`workvm.full_suite`, `contexts.store`, `github.watch` with `MOVED`, `ci.area`, ...) or read from the
plain column in Python (`contexts.involvement`, `reviews.store`): numbers, SHAs, branch and repository names, run IDs,
flags such as `up_to_date`, a pull request's state `open` or `closed` (#2439), the A38 check's `{run, head}` -
references, never content. Of `head` only `ref` and `sha` (`references`); `head_repo_id` and `undecided_by` are
`DEVICE_ONLY`. Every other type keeps `{}`. A key read in SQL that is not listed here fails
`test_every_result_key_the_runner_reads_in_sql_is_kept_in_plaintext`, one `contexts.involvement` reads
`test_every_result_key_the_involvement_reads_is_kept_in_plaintext`."""

TASK_COMMIT_TYPES = ("github.commit", "github.rebase")
"""The types whose succeeded results name a commit the task created (`task_commits`)."""
RESULT_KEYS = {
    "github.commit": (
        frozenset({"commit_sha", "parent_sha", "tree_sha", "files_changed"}),
        frozenset({"merge_parent", "fork"}),
    ),
    "github.rebase": (
        frozenset({"branch", "onto", "upstream", "old_sha", "new_sha", "base_sha", "commits", "up_to_date", "url"}),
        frozenset({"written"}),
    ),
    "github.create_pull_request": (
        frozenset({"number", "url", "id", "draft"}),
        frozenset({"existing", "fork", "fork_notice"}),
    ),
    "github.push": (
        frozenset({"branch", "sha", "url"}),
        frozenset({"fork", "fork_of", "commits", "before", "boundaries", "base"}),
    ),
    "review.verdict": (
        frozenset({"verdict_id", "repo", "number", "head_sha", "outcome", "profile"}),
        frozenset({"review_record"}),
    ),
}
"""The required and the further allowed keys of the results of `TASK_COMMIT_TYPES`, of `github.create_pull_request`, of
`github.push` and of `review.verdict` (`contracts/ops/objects.json` `result_github_commit`, `result_github_rebase`,
`result_github_create_pull_request`, `result_github_push`, `result_review_verdict`; all `additionalProperties: false`).
No other type's result has these shapes, so the signed result itself shows its type: a type named for it by someone else
(the hub, `results.task_commits`, `results.task_pulls`, `results.branch_fork`, `results.task_verdicts`) never makes
another result - a checkout's `commit_sha` - a commit, a pull request, a push or a verdict of the task."""


def shaped(op_type: str, result: Mapping[str, Any]) -> bool:
    """The result has exactly the keys of the result of `op_type` (`RESULT_KEYS`; False for another type)."""
    if op_type not in RESULT_KEYS:
        return False
    required, optional = RESULT_KEYS[op_type]
    return required <= result.keys() <= required | optional


def created_commit(op_type: str, result: Mapping[str, Any]) -> str | None:
    """The commit a succeeded result of `TASK_COMMIT_TYPES` created: `commit_sha` of `github.commit`, `new_sha` of a
    `github.rebase` that wrote commits (one that wrote none names the old head, never an upstream commit); else None.
    A result another device wrote is taken only with the shape of its type (`shaped`, `results.task_commits`)."""
    if op_type == "github.commit":
        found = result.get("commit_sha")
    elif op_type == "github.rebase":
        commits = result.get("commits")
        wrote = isinstance(commits, int) and not isinstance(commits, bool) and commits > 0
        found = result.get("new_sha") if wrote else None
    else:
        found = None
    return found if isinstance(found, str) else None


@dataclass(frozen=True)
class Attested:
    """A succeeded operation of a task as the hub registered it (`GET /v1/device/tasks/{task}`): its type and the
    `operation.result` event of the device that ran it (`queries.device_api.succeeded_operations`)."""

    operation_id: str
    type: str
    result_event_id: str


async def task_commits(conn: AsyncConnection[Any], task_id: str) -> set[str]:
    """`created_commit` of the task's succeeded `github.commit` and `github.rebase` operations **on this device**; the
    attribution across devices is `results.task_commits`."""
    cur = await conn.execute(
        "SELECT type, result FROM runner.operation WHERE task_id = %s AND type = ANY(%s) AND state = 'succeeded'"
        " AND result IS NOT NULL",
        (task_id, list(TASK_COMMIT_TYPES)),
    )
    found = {created_commit(str(row[0]), row[1]) for row in await cur.fetchall()}
    return {sha for sha in found if sha is not None}


async def commit_result(conn: AsyncConnection[Any], task_id: str, sha: str) -> dict[str, Any] | None:
    """The result of the task's succeeded `github.commit` that created `sha` **on this device**, the newest first; the
    one of another device is `results.commit_result`."""
    cur = await conn.execute(
        "SELECT result FROM runner.operation WHERE task_id = %s AND type = 'github.commit' AND state = 'succeeded'"
        " AND result->>'commit_sha' = %s ORDER BY id DESC LIMIT 1",
        (task_id, sha),
    )
    row = await cur.fetchone()
    return None if row is None else dict(row[0])


BRANCH_TYPES = ("github.create_branch", "github.commit", "github.push")
"""The types that write a task's branch where the acting identity may write: the repository or its fork (`fork`)."""


async def branch_fork(conn: AsyncConnection[Any], task_id: str, repo: str, branch: str) -> tuple[bool, str] | None:
    """Whether the task's newest succeeded write of the branch **on this device** (`BRANCH_TYPES`) was made in a fork of
    `repo`, with the ID of its `operation.result` event; None without one. The ID is a UUIDv7 made when the write ended,
    so it orders this device's writes among those of another device (`results.branch_fork`)."""
    cur = await conn.execute(
        "SELECT result->>'fork' IS NOT NULL, coalesce(result_event_id, id)::text FROM runner.operation"
        " WHERE task_id = %s AND type = ANY(%s)"
        " AND state = 'succeeded' AND lower(params->>'repo') = lower(%s) AND params->>'branch' = %s"
        " ORDER BY coalesce(result_event_id, id) DESC LIMIT 1",
        (task_id, list(BRANCH_TYPES), repo, branch),
    )
    row = await cur.fetchone()
    return None if row is None else (bool(row[0]), str(row[1]))


async def ran_here(conn: AsyncConnection[Any], operations: Sequence[str]) -> set[str]:
    """Those of `operations` that ran **on this device**: their rows are read, never their events."""
    cur = await conn.execute(
        "SELECT id::text FROM runner.operation WHERE id = ANY(%s::uuid[])",
        (list(operations),),
    )
    return {str(row[0]) for row in await cur.fetchall()}


async def pull_opener(conn: AsyncConnection[Any], task_id: str, repo: str, number: int) -> str | None:
    """The record the task opened the pull request with **on this device** (`github.create_pull_request`, not one it
    found open), None without such an operation (`github.branch_home.changes_here`)."""
    cur = await conn.execute(
        "SELECT checked->'data'->>'github_identity' FROM runner.operation WHERE task_id = %s"
        " AND type = 'github.create_pull_request' AND state = 'succeeded' AND lower(params->>'repo') = lower(%s)"
        " AND result->>'number' = %s AND result->'existing' IS NULL ORDER BY id DESC LIMIT 1",
        (task_id, repo, str(number)),
    )
    row = await cur.fetchone()
    return None if row is None or row[0] is None else str(row[0])


async def pull_read(conn: AsyncConnection[Any], task_id: str, repo: str, number: int) -> tuple[str, str] | None:
    """The task's newest succeeded `github.get_pull_request` of the pull request **on this device** and the head it
    showed (`REFERENCES`), one range of the index `operation_pull_state`; None without one. A read the hub hears nothing
    of (`contexts.involvement`, `skipped`, for example while the hub kept no pull request outside the core repositories)
    proves nothing there and is passed over."""
    cur = await conn.execute(
        "SELECT o.id::text, o.result->'head'->>'sha' FROM runner.operation o WHERE o.type = 'github.get_pull_request'"
        " AND o.state = 'succeeded' AND lower(o.params->>'repo') = lower(%s) AND (o.params->>'number') = %s"
        " AND o.task_id = %s AND o.result->'head'->>'sha' IS NOT NULL AND NOT EXISTS (SELECT 1"
        " FROM runner.context_pr_involvement i WHERE i.operation_id = o.id AND i.state = 'skipped')"
        " ORDER BY o.created_at DESC LIMIT 1",
        (repo, str(number), task_id),
    )
    row = await cur.fetchone()
    return None if row is None else (str(row[0]), str(row[1]).lower())


async def lock_session(conn: AsyncConnection[Any], session_id: str) -> None:
    """Serialise the holds of one session until the end of the transaction (flood limits, KOR-25)."""
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext('runner.operation.hold'), hashtext(%s))", (session_id,))


async def held_count(conn: AsyncConnection[Any], session_id: str) -> int:
    """Operations of the session held right now."""
    cur = await conn.execute(
        "SELECT count(*) FROM runner.operation WHERE session_id = %s AND state = 'received'"
        " AND held_until IS NOT NULL AND held_ended_at IS NULL",
        (session_id,),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def last_waiting(conn: AsyncConnection[Any], session_id: str, reason: str) -> datetime | None:
    """When the session's last `waiting` event for `reason` was written (device wall clock)."""
    cur = await conn.execute(
        "SELECT max(held_notified_at) FROM runner.operation WHERE session_id = %s AND held_reason = %s",
        (session_id, reason),
    )
    row = await cur.fetchone()
    assert row is not None
    found: datetime | None = row[0]
    return found
