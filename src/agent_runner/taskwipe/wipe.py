"""The wipe of a closed task from this device (ADR-776, 05-runner.md section 6.8).

When the hub's desired state names a task closed (`task_closed: true`, the flag ADR-080 section 5 already uses to
delete the task's work VMs), the device removes everything the task left here, once nothing of it still runs and
nothing of it is still owed to the hub. The encrypted history on the hub (events, checkpoints, logs) is not touched.

**Record.** `note` keeps one row per closed task in `runner.task_wipe` (store migration `0081_task_wipe`) and drops the
row of a task the desired state lists again as open (reopened: its next session runs as usual); of a reopened task
whose wipe made an attempt it also deletes the copies the task's key no longer opens (`drop_unreadable`: an attempt
destroyed the key and its commit failed). The desired state
lists only sessions that have not ended, in workgroups the device serves; so `sweep` also learns the closed tasks
without a listed session: at most every `SWEEP_S` it asks the hub (`GET /v1/device/tasks/{task}`, `taskwipe.hubstate`)
for the state of up to `SWEEP_BATCH` tasks the device still holds rows of (`HELD`: sessions, checkpoints and logs, the
kept chat, task whiteboard, title and agent name of a task that never ran here - `read_event`, `profile_event` kinds
`task.meta` and `task.agent_name` -, auto-merge attempts - `auto_merge_attempt`, also the row the watch writes for a
link it cannot open of a task the device holds nothing else of - and every task it holds a key of,
`taskkeys.TaskKeys.tasks`), none of them
listed and none recorded, in turn by task ID: an open task is
asked again only after every other candidate was, so the requests stay at `SWEEP_BATCH` per `SWEEP_S` however many
tasks the device holds rows of. `closed` records the task, and so does `gone` - the hub does not let the device read
it any more (`404`: the device was unassigned from its workgroup, or the task does not exist): what the device may no
longer read, it no longer keeps (also its unreported auto-merge attempts: the gate `auto_merge` holds no task learned
`gone`). `open` and an unreachable hub change nothing. This covers a task whose sessions all
ended before the close, a task that never ran on this device but whose chat, whiteboard or title it received, a task
the device holds only the auto-merge attempts of, a device unassigned from the workgroup, and the tasks closed before
this change. The row keeps
how the task was learned (`learned`): the hub refuses an audit item naming a task the device may not read, so the
audits of a `gone` task name it only as their target (`audit_body`) and the hub stores them as rows of the device. The
device may leave the workgroup while the wipe waits, so a task learned `closed` that the desired state no longer names
is asked about once more (`naming`), and recorded `gone` on that answer - only where an attempt writes an audit or the
gate `auto_merge` holds it: before its deleting transaction, once every precondition and the guests let it through,
before a failure with a new reason, and before every failure `held_auto_merge`, also with the same reason. An attempt
that waits asks nothing and an attempt asks at most once, so these questions follow the retry back-off
(`retry_delay`).

**Preconditions** (`GATES`, checked before every attempt and again inside the deleting transaction). The wipe waits
(`state` `waiting`, `reason` the first one that holds) while the desired state still lists a session of the task
(`listed`), while one of its sessions has not ended, while one of its work, browser or test VMs, a workgroup VM made
for it (ADR-112) or a dedicated Mac is live, while one of its operations runs, while a context checkpoint of it is due
or not uploaded, while the hub does not hold its newest checkpoint (a checkpoint or log the hub refused, for a quota
or a hub without the route, is the only copy: `upload` holds, it is never deleted silently), while usage of its
sessions is not written to the outbox, while the outbox still holds an item of the task (`outbox`: by its `task_tag`;
also an item the hub acknowledged, until the retention prunes it after `outbox.RETAIN_S`, and one held for a newer key
epoch - the item is sealed with the task's key, and a restored hub may ask for it again), while a pull-request link or
involvement of its operations is not registered at the hub, while a pull request the task opened has not been reported
ended to the hub (`pulls`: quietly, at most `PULLS_HOLD_S`, never a failure; `PULLS_GATE`), and while an auto-merge
attempt of the task
(`runner.auto_merge_attempt`) is not reported (`auto_merge`: an outcome the hub has not taken, or none yet; ADR-695
section 10). The watch ends such a row: it reports the outcome with the link's next report, and it names its
unreported rows to the hub after each round (`github.watch.settled`), which answers those it no longer awaits - their
outcomes taken although the report's answer was lost, or no link waiting for them any more (no auto-merge any more,
another device, the link removed) -, and marks those reported. Only a row the hub still awaits holds the wipe, and only
of a task learned `closed`: of a task learned `gone` the hub never ends the attempt (it assigns links only in workgroups
the device serves and answers no report of another), so its rows hold nothing and go with the wipe - what the device
may no longer read, it no longer keeps. A task learned `closed` whose workgroup the device left meanwhile is held until
a failure `held_auto_merge` asks about it again (`naming`, on every such failure) and records it `gone`; the next
attempt wipes it. Ending
those is the work of the existing paths (the reconcile step `workvm` deletes the task's VMs at once, the sessions stop,
the checkpoint and its upload run, the registrations retry, the retention prunes the outbox, the watch reports the
auto-merge outcomes and asks which the hub no longer awaits); the wipe only waits for them. It also waits (`guest`,
step 2)
while a guest still holds a session of the task: its workgroup VM is stopped, its guest does not know the purge yet,
the guest asks to be asked again, or it did not answer within the control timeout. A precondition that still holds
`HOLD_MAX_S` after the device first saw the task closed counts as a failed attempt (`held_<gate>`), retried like any
other.

**What goes**, in this order, so a failure leaves the IDs the next attempt needs:

1. The task's IDs (`collect`): the task, its sessions (every session row of the task and every session a row of the
   task names), its operations, its checkpoints and logs (`runner.context_object`) and its events (prompts, read
   events, operation results, platform prompts), and the workgroup VM each session ran on.
2. The session directories and journal rows in the guests of those workgroup VMs (`purge`, `taskwipe.guest`). A
   session a guest could not purge yet (`guest_left`) holds the attempt (`guest`) before anything else goes; a VM
   that is deleted took the session with its disk.
3. Every entry directly below each root (`<home>/tmp/`, the per-operation scratch, and `<home>/contexts/`, the
   checkpoint cache) whose name holds one of the IDs (`remove_files`), counted (paths, bytes) before it is removed and
   checked to be gone afterwards (`files_left`). Removing never follows a symbolic link. Then the repository caches
   only this task used (`_drop_cached`): each kept GitHub archive (`<home>/github-archives/<name>.tar`) and each blob
   of the encrypted blob store (`<contexts>/blobs`) that `runner.github_archive_use` or `runner.context_blob_use`
   names for the task and for no other task of the device; the blobs under the store's exclusive lock (a restore of
   a checkpoint sealed before 2026-12-12 that holds its shared lock holds the attempt: `blobs`; since the ADR-072
   addendum of 2026-12-12 no checkpoint records, writes or locks a blob). Their usage rows go in step 4. This runs in
   the bulk-file pool (`bulkio.run`), never on the event loop.
4. In one transaction, under the task's advisory lock (`taskseal.lock`, which the inbox holds while it keeps an event
   of the task): every row of every table of the schema `runner` (but `SKIPPED_TABLES`) one of whose owner
   columns (`OWNER_COLUMNS`: the row's own ID or the task, session, operation, checkpoint or event it belongs to)
   holds one of the IDs (`delete_rows`; the table list is read from the catalog, so a table added later is covered
   without a change here). A column that only refers to another object (a notice's `ref`, the checkpoint a session
   was restored from, a duplicate's original) is never matched: a row of an open task that names the closed one
   stays. Before the task's kept read events (prompts, outputs, task whiteboard) and its `task.meta` and
   `task.agent_name` go, each workgroup scope they lay in is marked (`queries.refetch.mark`, table `read_refetch`, by a
   digest of the task ID): a session that reads the task later - another task's, or the task's own once reopened -
   gets them from the hub again, only into memory; a digest of each prompt of the task this device withdrew is kept
   with the mark (`refetch.withdrawn_tags`), so that read leaves it out as before. What the workgroup's merge gate reads
   of the task is kept before its rows go (`reviews.gate_facts.keep`, table `merge_gate_fact`): per succeeded
   `review.verdict` the repository, number, head, outcome and profile, per commit its SHA, each with the session as a
   tag - references, no content, no ID of the task. Then, before the commit, the task's
   key (`agent_runner.taskkeys`, `keys.destroy`): the operation results and answers were sealed with it
   (`operations.records`), so what PostgreSQL keeps of the deleted rows - dead row versions, WAL records, a clone of
   the store - is ciphertext no key opens any more. Then the row of `task_wipe` and the outbox item `audit`
   `runner.task_wiped` with result `ok` and the counts only (`rows`, `entries`, `bytes`, `guest`, `guest_left` - 0,
   the attempt waited for them -, `attempts`, `reason` null) - never a path, a name or content.

**Failure** (`_fail`): any exception of an attempt is a failed attempt. The row becomes `failed` with a closed code
(`reason`: the runner error code, the error number's name or `error`), `attempts` grows and the next attempt waits
`RETRY_S * 2^(attempts-1)`, at most `RETRY_MAX_S`. Each failed attempt is loud: the log line `runner.alert
task_wipe_failed task_id=… attempts=… reason=…`, the device counter `agent_runner_device_task_wipe_failures_total`
(`stats`, alert rule `agent-runner-task-wipe-failed`) and, for the first failure and for each new reason, the audit
`runner.task_wiped` with result `failed`. It is retried until it succeeds.

**What stays** (ADR-776 section 4): the outbox items of other tasks and of none (the retention task deletes each an
hour after the hub acknowledged it; the wipe waits until no item of the task is left, `outbox`), events of other tasks
held for a newer key epoch (`outbox_held`: never touched, they still have to reach the hub), the GitHub archives and
blobs another task of the device also used (step 3; an archive taken by a caller without a task is not recorded and
goes with the first wipe of a task that used it, a later use downloads or stores it again), the daemon log (IDs and
codes only, rotated), the rows of open tasks that refer to the closed one and the merge gate's references with
session tags (`merge_gate_fact`, step 4: a rejection by a closed reviewing task still blocks its head, and a session
that wrote the pull request is still kept apart from its verdicts). No auto-merge attempt row of the task stays: each
goes in step 4 once the gate `auto_merge` lets the wipe through, also the row of a link the watch could not open of a
task the device holds nothing else of (`HELD` finds that task). The runner's PostgreSQL keeps
deleted rows as dead row versions in its data files and WAL until the space is reused (normal autovacuum; no `VACUUM
FULL`, which would not reach the WAL or a clone either); of an operation's result and answer, and of the task's event
copies, they hold only the ciphertext under the destroyed key next to the reference keys of its type
(`records.REFERENCES`) and the events' headers.
"""

from __future__ import annotations

import errno
import fcntl
import os
import re
import shutil
import stat
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Any

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row

from agent_runner import bulkio, sealfile, taskkeys, taskseal
from agent_runner.contexts import gitpart
from agent_runner.errors import RunnerError
from agent_runner.queries import refetch
from agent_runner.reviews import gate_facts
from agent_runner.taskkeys import TaskKeys

ACTION = "runner.task_wiped"
STATS_ATTRIBUTE = "task_wipe_stats"
WAIT_S = 30.0
"""How often a waiting wipe checks its preconditions again (the reconcile period)."""
RETRY_S = 30.0
RETRY_MAX_S = 3600.0
HOLD_MAX_S = 86_400.0
"""A precondition that holds this long after the device first saw the task closed is a failed attempt."""
SKIPPED_TABLES = frozenset({"task_wipe", "schema_version", "outbox_held"})
"""Never touched by the wipe: its own record, the migrations, and the sealed items held for a newer key epoch, which
must still reach the hub (they leave with the outbox's retention once pushed)."""
OWNER_COLUMNS = frozenset(
    {
        "id",
        "task_id",
        "dedicated_task_id",
        "session_id",
        "session_key",
        "operation_id",
        "object_id",
        "event_id",
        "prompt_id",
    }
)
"""The columns that identify a row or the task, session, operation, checkpoint or event it belongs to: a row whose
owner column holds one of the task's IDs is the task's. Every other column (a reference such as `ref`,
`restored_object_id`, `duplicate_of`, `child_session_id`, `parent_id`, `wake_ref`, an author or actor) is never
matched."""
SWEEP_S = 600.0
"""How often the device asks the hub for the state of the tasks it holds rows of without a listed session."""
SWEEP_BATCH = 20
"""How many such tasks one sweep asks about (in turn, by task ID)."""
HELD = (
    "SELECT task_id::text AS task FROM runner.session"
    " UNION SELECT task_id::text FROM runner.context_object"
    " UNION SELECT task_id::text FROM runner.read_event WHERE task_id IS NOT NULL"
    " UNION SELECT object_id::text FROM runner.profile_event WHERE kind = ANY(%(profile_kinds)s)"
    " UNION SELECT task_id::text FROM runner.auto_merge_attempt"
)
"""The tasks the device holds rows of (the sweep's candidates): sessions, checkpoints and logs, and - for a task that
never ran here - its kept chat and task whiteboard (`read_event`) and its title and agent name (`profile_event` kinds
`task.meta`, `task.agent_name`), and its auto-merge attempts (`auto_merge_attempt`: the watch records the attempt of a
link it cannot open under the link's task, also of a task the device holds nothing else of; ADR-695 section 10). The
sweep adds every task the device holds a key of (`TaskKeys.tasks`): its event copies are sealed with it."""
STATES = frozenset({"closed", "gone", "open"})
"""The answers of a sweep's question: closed, gone (the device does not read the task: unassigned from its workgroup,
or the task does not exist) or open; None while the hub cannot be asked."""
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

_SESSIONS = "(SELECT id FROM runner.session WHERE task_id = %(task)s)"
_OPERATIONS = "(SELECT id FROM runner.operation WHERE task_id = %(task)s)"
_TAG = f"sha256('\\x{taskseal.TAG_PREFIX.hex()}'::bytea || convert_to(%(task)s::text, 'UTF8'))"
"""`taskseal.tag` of the task in SQL: the outbox names a task only by it."""
GATES: tuple[tuple[str, str], ...] = (
    ("session", "SELECT 1 FROM runner.session WHERE task_id = %(task)s AND state NOT IN ('stopped', 'failed')"),
    ("workvm", "SELECT 1 FROM runner.workvm WHERE task_id = %(task)s AND state <> 'deleted'"),
    ("vm", "SELECT 1 FROM runner.vm WHERE dedicated_task_id = %(task)s AND state <> 'deleted'"),
    ("browser", "SELECT 1 FROM runner.browser_session WHERE task_id = %(task)s AND state = 'open'"),
    ("test_run", "SELECT 1 FROM runner.test_run WHERE task_id = %(task)s AND state = 'running'"),
    (
        "mac",
        # released and followed by an erase its source confirmed (`mac.records.erased_since_use`)
        "SELECT 1 FROM runner.mac m WHERE m.task_id = %(task)s AND (m.state <> 'released' OR NOT EXISTS"
        " (SELECT 1 FROM runner.mac_erase e WHERE e.box_id = m.box_id AND e.confirmed_at IS NOT NULL"
        " AND e.started_at >= m.released_at))",
    ),
    (
        "operation",
        "SELECT 1 FROM runner.operation WHERE task_id = %(task)s AND state IN ('received', 'accepted', 'executing')",
    ),
    ("checkpoint", "SELECT 1 FROM runner.context_session WHERE task_id = %(task)s AND due_at IS NOT NULL"),
    (
        "upload",
        # not uploaded yet, a log the hub refused, or a refused checkpoint without a newer one the hub holds: the local
        # copy is the only one and is never deleted silently
        "SELECT 1 FROM runner.context_object o WHERE o.task_id = %(task)s AND (o.state = 'sealed'"
        " OR (o.state = 'refused' AND (o.kind <> 'context' OR NOT EXISTS (SELECT 1 FROM runner.context_object n"
        " WHERE n.task_id = o.task_id AND n.kind = 'context' AND n.state = 'committed'"
        " AND (n.created_at, n.object_id) > (o.created_at, o.object_id)))))",
    ),
    ("usage", f"SELECT 1 FROM runner.usage_pending WHERE session_id IN {_SESSIONS}"),
    (
        "outbox",
        # an outbox item of the task, or one held for a newer key epoch: its body is sealed with the task's key
        # (`taskseal`), which the wipe destroys. Also an acknowledged one, until the retention pruned it (`RETAIN_S`):
        # a restored hub may ask for it again (`rewind`), and only the task's key opens it for that push
        f"SELECT 1 FROM runner.outbox WHERE task_tag = {_TAG}"
        f" UNION ALL SELECT 1 FROM runner.outbox_held WHERE task_tag = {_TAG}",
    ),
    ("pr_link", f"SELECT 1 FROM runner.context_pr_link WHERE state = 'pending' AND operation_id IN {_OPERATIONS}"),
    (
        "pr_involvement",
        f"SELECT 1 FROM runner.context_pr_involvement WHERE state = 'pending' AND operation_id IN {_OPERATIONS}",
    ),
    # an auto-merge attempt not reported yet (`github.automerge`, ADR-695 section 10): the row is the only record of a
    # merge the device may have made; it is reported once the hub took its outcome or answered it no longer awaits it.
    # Not for a task learned `gone`: the hub never ends an attempt of a task the device may no longer read (it assigns
    # links only in workgroups the device serves), so the row would hold the wipe for ever - what it may not read, the
    # device no longer keeps
    (
        "auto_merge",
        "SELECT 1 FROM runner.auto_merge_attempt WHERE task_id = %(task)s AND reported_at IS NULL"
        " AND NOT EXISTS (SELECT 1 FROM runner.task_wipe w WHERE w.task_id = %(task)s AND w.learned = 'gone')",
    ),
    # a pull request the task opened whose end the hub has not taken yet (`contexts.outcomes`): only this device reads
    # it, with the records the wipe deletes; held quietly for at most `PULLS_HOLD_S` (`PULLS_GATE`)
    (
        "pulls",
        "SELECT 1 FROM runner.operation o JOIN runner.context_pr_link l ON l.operation_id = o.id AND l.state = 'done'"
        " LEFT JOIN runner.pr_outcome p ON p.operation_id = o.id WHERE o.task_id = %(task)s"
        " AND o.type = 'github.create_pull_request' AND o.state = 'succeeded' AND o.org_id IS NOT NULL"
        " AND jsonb_typeof(o.result->'number') = 'number' AND jsonb_typeof(o.params->'repo') = 'string'"
        " AND (p.task_state IS NULL OR p.task_state = 'open')",
    ),
)
"""The preconditions of a wipe: each query finds a row while its precondition holds (module docstring)."""
PULLS_GATE = "pulls"
"""The gate of the pull requests the task opened whose end the hub has not taken (`GATES`; the work of
`contexts.outcomes.WORK` whose `task_state` is not final). A person may close a task before its pull request is merged;
the device that opened it is the only one that can still read it, with the task's records, so the wipe waits for the
read and its report (2026-12-22: such links stayed open on the hub for ever). It waits quietly - no failure after
`HOLD_MAX_S`, a pull request may stay open for days - and for at most `PULLS_HOLD_S` after the device saw the task
closed; then the wipe goes on, and the hub keeps the link open (its state was never read as ended, so it is never
dropped as finished)."""
PULLS_HOLD_S = 7 * 86_400.0
"""How long the gate `pulls` holds a wipe at most (`PULLS_GATE`)."""
GUEST_GATE = "guest"
"""The precondition the guests answer: a session of the task is still on a workgroup VM that runs or may run again
(stopped, an older guest, the guest asks to be asked again or did not answer in time; `taskwipe.guest`)."""
BLOB_GATE = "blobs"
"""A restore of a checkpoint sealed before 2026-12-12 (`git.json` v1) holds the blob store's shared lock: the blobs
only the task used go in a later attempt. No checkpoint uses the store since the ADR-072 addendum of 2026-12-12."""


class WipeFailed(Exception):
    """An attempt that cannot finish; `reason` is a closed code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Held(Exception):
    def __init__(self, gate: str) -> None:
        super().__init__(gate)
        self.gate = gate


class _Forgotten(Exception):
    """The task's row went while the attempt ran (it was reopened): nothing is deleted from the store."""


@dataclass(frozen=True)
class Ids:
    """The IDs of one task on this device (module docstring, step 1)."""

    task: str
    sessions: frozenset[str] = frozenset()
    operations: frozenset[str] = frozenset()
    objects: frozenset[str] = frozenset()
    events: frozenset[str] = frozenset()
    vms: tuple[tuple[str, str], ...] = ()
    """`(session ID, VM ID)` of each session of the task that ran on a workgroup VM."""

    @property
    def all(self) -> frozenset[str]:
        return frozenset({self.task}) | self.sessions | self.operations | self.objects | self.events

    def union(self, other: Ids) -> Ids:
        return Ids(
            task=self.task,
            sessions=self.sessions | other.sessions,
            operations=self.operations | other.operations,
            objects=self.objects | other.objects,
            events=self.events | other.events,
            vms=tuple(sorted(set(self.vms) | set(other.vms))),
        )


@dataclass(frozen=True)
class Row:
    task_id: str
    closed_at: datetime
    state: str
    reason: str | None
    attempts: int
    next_at: datetime
    learned: str = "closed"
    """`closed` (the hub named the task closed) or `gone` (the hub no longer lets the device read the task)."""


@dataclass
class Stats:
    """What the wipes of this daemon did; `failures` feeds `agent_runner_device_task_wipe_failures_total`."""

    wiped: int = 0
    failures: int = 0


def stats(context: Any) -> Stats:
    """The wipe counts of this daemon (created on first use)."""
    found = vars(context).get(STATS_ATTRIBUTE)
    if isinstance(found, Stats):
        return found
    created = Stats()
    vars(context)[STATS_ATTRIBUTE] = created
    return created


def failures_total(context: Any, _dropped: int) -> int:
    """`agent_runner_device_task_wipe_failures_total` (`metrics.counters`)."""
    return stats(context).failures


def code_of(exc: BaseException) -> str:
    """A closed code for a failed attempt: the runner error code, the error number's name or `error`."""
    if isinstance(exc, WipeFailed):
        return exc.reason
    if isinstance(exc, RunnerError) and _CODE_RE.fullmatch(exc.code):
        return exc.code
    number = exc.errno if isinstance(exc, OSError) else None
    return errno.errorcode[number].lower() if number in errno.errorcode and number is not None else "error"


# -- the IDs ---------------------------------------------------------------------------------------------------------


async def columns(conn: AsyncConnection[Any]) -> dict[str, dict[str, str]]:
    """`{table: {column: data type}}` of every base table of the schema `runner`."""
    cursor = await conn.execute(
        "SELECT c.table_name, c.column_name, c.data_type FROM information_schema.columns c"
        " JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name"
        " WHERE c.table_schema = 'runner' AND t.table_type = 'BASE TABLE' ORDER BY c.table_name, c.ordinal_position"
    )
    found: dict[str, dict[str, str]] = {}
    for table, column, kind in await cursor.fetchall():
        found.setdefault(str(table), {})[str(column)] = str(kind)
    return found


async def _texts(conn: AsyncConnection[Any], query: sql.Composed | str, params: Mapping[str, Any]) -> set[str]:
    cursor = await conn.execute(query, params)
    return {str(row[0]) for row in await cursor.fetchall() if row[0] is not None}


def _with(tables: Mapping[str, Mapping[str, str]], *names: str) -> list[str]:
    """The tables that have every column of `names` as `uuid`."""
    return [table for table, cols in tables.items() if all(cols.get(name) == "uuid" for name in names)]


async def collect(conn: AsyncConnection[Any], task_id: str) -> Ids:
    """The IDs of the task on this device (module docstring, step 1)."""
    tables = await columns(conn)
    params: dict[str, Any] = {"task": task_id}
    sessions = await _texts(conn, "SELECT id FROM runner.session WHERE task_id = %(task)s", params)
    for table in _with(tables, "task_id", "session_id"):
        query = sql.SQL("SELECT session_id FROM runner.{} WHERE task_id = %(task)s").format(sql.Identifier(table))
        sessions |= await _texts(conn, query, params)
    params["sessions"] = sorted(sessions)
    of_task = "task_id = %(task)s OR session_id = ANY(%(sessions)s::uuid[])"
    operations = await _texts(conn, f"SELECT id FROM runner.operation WHERE {of_task}", params)
    for table in _with(tables, "task_id", "operation_id"):
        query = sql.SQL("SELECT operation_id FROM runner.{} WHERE task_id = %(task)s").format(sql.Identifier(table))
        operations |= await _texts(conn, query, params)
    params["operations"] = sorted(operations)
    objects = await _texts(conn, f"SELECT object_id FROM runner.context_object WHERE {of_task}", params)
    events: set[str] = set()
    for text in (
        "SELECT event_id FROM runner.prompt_event WHERE task_id = %(task)s",
        f"SELECT event_id FROM runner.prompt_delivery WHERE {of_task}",
        "SELECT event_id FROM runner.read_event WHERE task_id = %(task)s",
        "SELECT event_id FROM runner.operation_result WHERE operation_id = ANY(%(operations)s::uuid[])",
        "SELECT result_event_id FROM runner.operation WHERE id = ANY(%(operations)s::uuid[])",
        "SELECT prompt_id FROM runner.platform_prompt WHERE session_id = ANY(%(sessions)s::uuid[])",
    ):
        events |= await _texts(conn, text, params)
    cursor = await conn.execute(
        "SELECT id::text, vm_id FROM runner.session WHERE task_id = %(task)s AND vm_id IS NOT NULL ORDER BY id", params
    )
    vms = tuple((str(row[0]), str(row[1])) for row in await cursor.fetchall())
    return Ids(
        task=task_id,
        sessions=frozenset(sessions),
        operations=frozenset(operations),
        objects=frozenset(objects),
        events=frozenset(events),
        vms=vms,
    )


# -- the store -------------------------------------------------------------------------------------------------------


def _id_columns(cols: Mapping[str, str]) -> list[tuple[str, str]]:
    """The columns of a table that can hold an ID of a task at all (the coverage check of the tests: such a table is
    either wiped or named as holding no task's data)."""
    return [
        (name, kind)
        for name, kind in cols.items()
        if kind == "uuid" or (kind == "text" and (name.endswith("_id") or name.endswith("_key")))
    ]


def owner_columns(cols: Mapping[str, str]) -> list[tuple[str, str]]:
    """The columns of a table that say whose a row is (`OWNER_COLUMNS`, module docstring step 4). A reference to
    another object (`ping.ref`, `context_session.restored_object_id`, `operation.duplicate_of`, ...) never makes a
    row the task's: the row of an open task that names the closed one stays."""
    return [(name, kind) for name, kind in _id_columns(cols) if name in OWNER_COLUMNS]


def naming(table: str, cols: Mapping[str, str]) -> sql.Composed | None:
    """`FROM runner.<table> WHERE <one of its owner columns holds one of %(ids)s>`, None for a table without one."""
    found = owner_columns(cols)
    if not found:
        return None
    predicate = sql.SQL(" OR ").join(
        sql.SQL("{} = ANY(%(ids)s::{}[])").format(sql.Identifier(name), sql.SQL(kind)) for name, kind in found
    )
    return sql.SQL("FROM runner.{} WHERE (").format(sql.Identifier(table)) + predicate + sql.SQL(")")


# The rows of a marked scope a wipe deletes: only those up to its mark (`refetch.mark`, `%(tag)s` the task's digest).
# An event committed after the mark read its scope's cursor stays (a later round marks and deletes it), so no event
# is deleted that a later read would not ask the hub for again.
def _up_to_mark(table: str) -> sql.Composed:
    return sql.SQL(
        "EXISTS (SELECT 1 FROM runner.read_refetch m WHERE m.task_tag = %(tag)s AND m.scope_id = runner.{t}.scope_id"
        " AND runner.{t}.scope_seq <= m.upto_seq)"
    ).format(t=sql.Identifier(table))


UP_TO_MARK = {
    # the rows the mark covers: the task's events of a workgroup scope
    "read_event": sql.SQL(" AND (scope <> 'wg' OR task_id IS DISTINCT FROM %(task)s::uuid OR {})").format(
        _up_to_mark("read_event")
    ),
    # the task's title and agent name; a title kept without its position cannot be ordered and goes
    "profile_event": sql.SQL(
        " AND (kind <> ALL(%(kinds)s) OR object_id <> %(task)s::uuid OR scope_seq IS NULL OR {})"
    ).format(_up_to_mark("profile_event")),
}


KEPT_EVENTS = ("read_event", "operation_result", "remote_child_event", "child_params")
"""The tables that keep a task's events sealed with its key as well (`taskseal.wrap_event`)."""


async def drop_unreadable(conn: AsyncConnection[Any], task_id: str) -> int:
    """The copies of a reopened task that its key no longer opens (ADR-776 section 4): an attempt destroyed the key in
    step 4 and its commit failed, so the rows came back while the key did not. Under the task's lock (the inbox keeps
    none of its events meanwhile): when one of its kept read events does not open, its scopes are marked and its read
    events up to the mark deleted as a wipe deletes them (a read asks the hub for them again, `refetch`); then every
    kept event of the task that does not open is deleted. The rows deleted; none while the key opens them all. Runs in
    the caller's transaction; the key must be in memory already (`TaskKeys.key` before it)."""
    await taskseal.lock(conn, task_id)
    removed = 0
    cursor = await conn.execute("SELECT sealed FROM runner.read_event WHERE task_id = %s", (task_id,))
    if any(taskseal.unwrap_event(row[0]) is None for row in await cursor.fetchall()):
        await refetch.mark(conn, task_id)
        cursor = await conn.execute(
            sql.SQL("DELETE FROM runner.read_event WHERE task_id = %(task)s AND scope = 'wg' AND {}").format(
                _up_to_mark("read_event")
            ),
            {"task": task_id, "tag": refetch.tag(task_id)},
        )
        removed += cursor.rowcount
    for table in KEPT_EVENTS:
        cursor = await conn.execute(
            sql.SQL("SELECT event_id::text, sealed FROM runner.{} WHERE sealed->'header'->>'task' = %s").format(
                sql.Identifier(table)
            ),
            (task_id,),
        )
        gone = [event_id for event_id, sealed in await cursor.fetchall() if taskseal.unwrap_event(sealed) is None]
        if gone:
            cursor = await conn.execute(
                sql.SQL("DELETE FROM runner.{} WHERE event_id = ANY(%s::uuid[])").format(sql.Identifier(table)),
                (gone,),
            )
            removed += cursor.rowcount
    return removed


async def referencing_first(conn: AsyncConnection[Any], tables: Iterable[str]) -> list[str]:
    """`tables` ordered so that a table comes before every table it references (foreign keys of the schema
    `runner`): a cascade then never deletes rows the count of their own table's statement would miss."""
    cursor = await conn.execute(
        "SELECT t.relname, r.relname FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid"
        " JOIN pg_class r ON r.oid = c.confrelid JOIN pg_namespace n ON n.oid = t.relnamespace"
        " WHERE n.nspname = 'runner' AND c.contype = 'f'"
    )
    edges = {(str(child), str(parent)) for child, parent in await cursor.fetchall()}
    remaining = set(tables)
    order: list[str] = []
    while remaining:
        free = {table for table in remaining if not any(c in remaining and c != p for c, p in edges if p == table)}
        ready = sorted(free) or sorted(remaining)  # a cycle of references takes any order
        order += ready
        remaining -= set(ready)
    return order


async def delete_rows(conn: AsyncConnection[Any], ids: Iterable[str], task_id: str) -> int:
    """Delete every row of the schema `runner` that names one of `ids` (module docstring, step 4), of the read and
    profile events of the task's marked scopes only those up to its mark (`UP_TO_MARK`); the row count."""
    params: dict[str, Any] = {
        "ids": sorted(ids),
        "task": task_id,
        "tag": refetch.tag(task_id),
        "kinds": [refetch.TITLE, refetch.AGENT_NAME],
    }
    # an ended erase keeps its box's record; only its link to the task's Mac goes
    await conn.execute(
        "UPDATE runner.mac_erase SET mac_id = NULL WHERE mac_id IN"
        " (SELECT id FROM runner.mac WHERE task_id = ANY(%(ids)s::uuid[]))",
        params,
    )
    tables = await columns(conn)
    total = 0
    for table in await referencing_first(conn, tables):
        found = None if table in SKIPPED_TABLES else naming(table, tables[table])
        if found is None:
            continue
        if table in UP_TO_MARK:
            found += UP_TO_MARK[table]
        cursor = await conn.execute(sql.SQL("DELETE ") + found, params)
        total += cursor.rowcount
    return total


async def rows_naming(conn: AsyncConnection[Any], ids: Iterable[str]) -> dict[str, int]:
    """`{table: rows}` of the tables with rows that name one of `ids` (the check of the tests and of `doctor`)."""
    params = {"ids": sorted(ids)}
    found: dict[str, int] = {}
    for table, cols in (await columns(conn)).items():
        query = naming(table, cols)
        if query is None:
            continue
        cursor = await conn.execute(sql.SQL("SELECT count(*) ") + query, params)
        row = await cursor.fetchone()
        if row is not None and row[0]:
            found[table] = int(row[0])
    return found


# -- the files -------------------------------------------------------------------------------------------------------


def _entries(root: Path) -> list[os.DirEntry[str]]:
    try:
        with os.scandir(root) as found:
            return list(found)
    except FileNotFoundError:
        return []


def _named(name: str, ids: frozenset[str]) -> bool:
    return not ids.isdisjoint(_UUID_RE.findall(name))


def _measure(entry: os.DirEntry[str]) -> tuple[int, int]:
    """(paths, bytes) of an entry and, for a directory, everything below it (links are counted, never followed)."""
    if not entry.is_dir(follow_symlinks=False):
        return 1, entry.stat(follow_symlinks=False).st_size
    paths, size = 1, 0
    for parent, dirs, files in os.walk(entry.path):
        for name in (*dirs, *files):
            info = os.lstat(os.path.join(parent, name))
            paths += 1
            size += 0 if stat.S_ISDIR(info.st_mode) else info.st_size
    return paths, size


def remove_files(roots: Sequence[Path], ids: frozenset[str]) -> tuple[int, int]:
    """Remove each entry directly below `roots` whose name holds one of `ids`; (paths, bytes) removed. A failure
    raises (`OSError`); runs in the bulk-file pool."""
    paths = size = 0
    for root in roots:
        for entry in _entries(root):
            if not _named(entry.name, ids):
                continue
            count, total = _measure(entry)
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path)
                sealfile.unbind(entry.path)  # a scratch directory bound to a seal (`sealfile`, ADR-776 section 2b)
            else:
                os.unlink(entry.path)
            paths += count
            size += total
    return paths, size


def blob_lock(root: Path) -> IO[bytes] | None:
    """The blob store's exclusive lock (`gitpart.Blobs.in_use`: no restore of a checkpoint sealed before 2026-12-12
    reads it while it is held - no checkpoint uses the store any more); None when there is no store;
    `_Held(BLOB_GATE)` while one holds the shared lock. Runs in the bulk-file pool. Only a missing store is none: any
    other error of the open (an unreadable store) raises, on every supported Python version."""
    try:
        handle = (root / gitpart.LOCK).open("a+b")
    except FileNotFoundError:
        return None
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise _Held(BLOB_GATE) from None
    return handle


def remove_cached(archives: Path, blobs: Path, names: Iterable[str], shas: Iterable[str]) -> tuple[int, int]:
    """Remove the kept GitHub archives `names` and the blobs `shas` (module docstring, step 3); (paths, bytes)
    removed. The names and SHAs are hex digests (checked by the store). Runs in the bulk-file pool."""
    paths = size = 0
    for path in [archives / f"{name}.tar" for name in names] + [blobs / sha[:2] / sha for sha in shas]:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            continue
        os.unlink(path)
        paths += 1
        size += info.st_size
    return paths, size


def _only_task(table: str, column: str) -> sql.Composed:
    """The values of `column` of `table` the task used and no other task (`%(task)s`)."""
    return sql.SQL(
        "SELECT u.{c} FROM runner.{t} u WHERE u.task_id = %(task)s AND NOT EXISTS"
        " (SELECT 1 FROM runner.{t} o WHERE o.{c} = u.{c} AND o.task_id <> u.task_id)"
    ).format(t=sql.Identifier(table), c=sql.Identifier(column))


def files_naming(roots: Sequence[Path], ids: frozenset[str]) -> list[str]:
    """The entries directly below `roots` whose name holds one of `ids` (the check after `remove_files`)."""
    return [entry.path for root in roots for entry in _entries(root) if _named(entry.name, ids)]


# -- the wiper -------------------------------------------------------------------------------------------------------

Enqueue = Callable[[AsyncConnection[Any], str, Mapping[str, object]], Awaitable[int]]
Purge = Callable[[Sequence[tuple[str, str]], str], Awaitable[tuple[int, int]]]
Ask = Callable[[str], Awaitable[str | None]]
"""The state of a task at the hub: one of `STATES`, None while it cannot be told (`taskwipe.hubstate.task_state`)."""


def audit_body(task_id: str, result: str, detail: Mapping[str, object], *, learned: str) -> dict[str, object]:
    """The outbox item `audit` `runner.task_wiped` (counts and a closed code only). A task the device learned `gone`
    is one the hub no longer lets it read: it would refuse the item with the task's ID (`not_found`, `forbidden`), so
    the item names the task only as its target and the hub stores it as a row of the device."""
    body: dict[str, object] = {
        "action": ACTION,
        "result": result,
        "target_kind": "task",
        "target_id": task_id,
        "detail": dict(detail),
    }
    if learned != "gone":
        body["task_id"] = task_id
    return body


def retry_delay(attempts: int) -> float:
    """The wait before the next attempt after `attempts` failed ones."""
    return min(RETRY_S * float(1 << min(max(attempts - 1, 0), 20)), RETRY_MAX_S)


class Wiper:
    """The wipes of one daemon (module docstring)."""

    def __init__(
        self,
        *,
        pool: Any,
        enqueue: Enqueue,
        roots: Sequence[Path],
        archives: Path,
        blobs: Path,
        purge: Purge,
        wall: Callable[[], float],
        log: Any,
        stats: Stats,
        keys: TaskKeys | None = None,
    ) -> None:
        self.pool = pool
        self.keys = keys if keys is not None else taskkeys.current()
        """The task keys whose key of the task the wipe destroys (`agent_runner.taskkeys`)."""
        self.enqueue = enqueue
        self.roots = tuple(roots)
        self.archives = archives
        """`<home>/github-archives` (`github.archives.root`)."""
        self.blobs = blobs
        """`<contexts>/blobs` (`contexts.env.ContextEnv.blobs`)."""
        self.purge = purge
        self.wall = wall
        self.log = log
        self.stats = stats
        self.swept_at: float | None = None
        self.cursor = ""
        """The last task ID a full sweep batch reached: the next sweep goes on after it ("" from the start)."""

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.wall(), UTC)

    def line(self, text: str) -> None:
        self.log.write(f"{text}\n")
        self.log.flush()

    async def note(self, closed: Sequence[str], reopened: Iterable[str], *, learned: str = "closed") -> None:
        """Record the closed (or, with `learned="gone"`, unreadable) tasks; forget the wipe of a task listed open
        again - and, of one whose wipe made an attempt, the copies its key no longer opens (`drop_unreadable`)."""
        now = self.now()
        reopened = sorted(reopened)
        async with self.pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT task_id::text FROM runner.task_wipe WHERE task_id = ANY(%s::uuid[]) AND attempts > 0",
                (reopened,),
            )
            attempted = [str(row[0]) for row in await cursor.fetchall()]
        for task_id in attempted:  # file work before the transaction (`taskkeys`): the key, if the task still has one
            await bulkio.run(self.keys.key, task_id, create=False)
        async with self.pool.connection() as conn, conn.transaction():
            for task_id in closed:
                cursor = await conn.execute(
                    "INSERT INTO runner.task_wipe (task_id, closed_at, next_at, learned) VALUES (%s, %s, %s, %s)"
                    " ON CONFLICT (task_id) DO NOTHING",
                    (task_id, now, now, learned),
                )
                if cursor.rowcount:
                    self.line(f"runner.task_wipe noted task_id={task_id}")
            cursor = await conn.execute(
                "DELETE FROM runner.task_wipe WHERE task_id = ANY(%s::uuid[]) RETURNING task_id::text, attempts",
                (reopened,),
            )
            for task_id, attempts in await cursor.fetchall():
                self.line(f"runner.task_wipe reopened task_id={task_id}")
                if attempts and str(task_id) in attempted:
                    dropped = await drop_unreadable(conn, str(task_id))
                    if dropped:
                        self.line(f"runner.task_wipe unreadable_dropped task_id={task_id} rows={dropped}")

    async def due(self, limit: int) -> list[Row]:
        async with self.pool.connection() as conn:
            cursor = conn.cursor(row_factory=dict_row)
            await cursor.execute(
                "SELECT task_id::text, closed_at, state, reason, attempts, next_at, learned FROM runner.task_wipe"
                " WHERE next_at <= %s ORDER BY next_at, task_id LIMIT %s",
                (self.now(), limit),
            )
            return [Row(**row) for row in await cursor.fetchall()]

    async def sweep(self, listed: frozenset[str], ask: Ask) -> list[str]:
        """Ask the hub for the state of the tasks held here without a listed session and record those that are closed
        or gone (module docstring); at most every `SWEEP_S`. Returns the recorded tasks."""
        now = self.wall()
        if self.swept_at is not None and now - self.swept_at < SWEEP_S:
            return []
        self.swept_at = now
        keyed = await bulkio.run(self.keys.tasks)
        async with self.pool.connection() as conn:
            cursor = await conn.execute(
                f"SELECT held.task FROM ({HELD} UNION SELECT unnest(%(keyed)s::text[])) held"
                " WHERE held.task <> ALL(%(listed)s::text[])"
                " AND held.task > %(after)s"
                " AND NOT EXISTS (SELECT 1 FROM runner.task_wipe w WHERE w.task_id::text = held.task)"
                " ORDER BY held.task LIMIT %(batch)s",
                {
                    "listed": sorted(listed),
                    "after": self.cursor,
                    "batch": SWEEP_BATCH,
                    "profile_kinds": [refetch.TITLE, refetch.AGENT_NAME],
                    # the tasks this device holds a key of: their kept event copies are sealed with it
                    "keyed": keyed,
                },
            )
            found = [str(row[0]) for row in await cursor.fetchall()]
        self.cursor = found[-1] if len(found) == SWEEP_BATCH else ""
        learned: dict[str, list[str]] = {"closed": [], "gone": []}
        for task_id in found:
            state = await ask(task_id)
            if state in learned:
                self.line(f"runner.task_wipe learned task_id={task_id} state={state}")
                learned[state].append(task_id)
        for state, tasks in learned.items():
            await self.note(tasks, [], learned=state)
        return [*learned["closed"], *learned["gone"]]

    async def gate(self, conn: AsyncConnection[Any], task_id: str, closed_at: datetime | None = None) -> str | None:
        """The first precondition that holds for the task, None when none does; the gate `pulls` only within
        `PULLS_HOLD_S` after `closed_at` (the time the device saw the task closed; None: always)."""
        for name, query in GATES:
            if name == PULLS_GATE and closed_at is not None and self._past_pulls_hold(closed_at):
                continue
            cursor = await conn.execute(query + " LIMIT 1", {"task": task_id})
            if await cursor.fetchone() is not None:
                return name
        return None

    def _past_pulls_hold(self, closed_at: datetime) -> bool:
        return (self.now() - closed_at).total_seconds() >= PULLS_HOLD_S

    async def naming(self, row: Row, named: frozenset[str], ask: Ask | None) -> Row:
        """The row as its audits name the task: a task learned `closed` that the desired state no longer names
        (`named`: the tasks it lists, open or closed - the device may have left the task's workgroup since) is asked
        about again, and one the hub answers `gone` is recorded `gone`, so its audits name it only as their target
        (`audit_body`); without an answer it stays as it was."""
        if row.learned != "closed" or row.task_id in named or ask is None:
            return row
        if await ask(row.task_id) != "gone":
            return row
        async with self.pool.connection() as conn:
            await conn.execute("UPDATE runner.task_wipe SET learned = 'gone' WHERE task_id = %s", (row.task_id,))
        self.line(f"runner.task_wipe learned task_id={row.task_id} state=gone")
        return replace(row, learned="gone")

    async def attempt(
        self, row: Row, listed: frozenset[str], *, named: frozenset[str] | None = None, ask: Ask | None = None
    ) -> str:
        """One attempt: `done`, `waiting`, `failed` or `reopened` (the row went meanwhile). With `named` and `ask` the
        task's naming in its audits is checked (`naming`) only where the attempt writes an audit or the gate
        `auto_merge` holds it: right before the deleting transaction, once every gate and the guests let it through,
        before a failure with a new reason, and before every failure `held_auto_merge` (a task learned `gone` is held
        by no unreported attempt). An attempt that waits asks nothing, and an attempt asks at most once (the first
        answer serves its later step), so the hub is asked as often as the retry back-off allows (`retry_delay`), never
        per `WAIT_S`."""
        asked: list[Row] = []

        async def audited(current: Row) -> Row:
            if named is None:
                return current
            if not asked:
                asked.append(await self.naming(current, named, ask))
            return asked[0]

        try:
            if row.task_id in listed:
                raise _Held("listed")
            async with self.pool.connection() as conn:
                held = await self.gate(conn, row.task_id, row.closed_at)
            if held is not None:
                raise _Held(held)
            await self._wipe(row, audited)
        except _Held as wait:
            # the gate `pulls` waits quietly and ends itself after `PULLS_HOLD_S` (`gate`)
            if wait.gate == PULLS_GATE or (self.now() - row.closed_at).total_seconds() < HOLD_MAX_S:
                await self._wait(row, wait.gate)
                return "waiting"
            await self._fail(row, f"held_{wait.gate}", audited)
            return "failed"
        except _Forgotten:
            return "reopened"
        except Exception as exc:
            await self._fail(row, code_of(exc), audited)
            return "failed"
        return "done"

    async def _wipe(self, row: Row, audited: Callable[[Row], Awaitable[Row]]) -> None:
        task_id = row.task_id
        async with self.pool.connection() as conn:
            ids = await collect(conn, task_id)
        guest, guest_left = await self.purge(ids.vms, task_id)
        if guest_left:
            raise _Held(GUEST_GATE)
        paths, size = await bulkio.run(remove_files, self.roots, ids.all)
        if await bulkio.run(files_naming, self.roots, ids.all):
            raise WipeFailed("files_left")
        cached, cached_size = await self._drop_cached(task_id)
        paths, size = paths + cached, size + cached_size
        row = await audited(row)  # the audit of this attempt is near: how it names the task, outside the transaction
        async with self.pool.connection() as conn, conn.transaction():
            cursor = await conn.execute("SELECT 1 FROM runner.task_wipe WHERE task_id = %s FOR UPDATE", (task_id,))
            if await cursor.fetchone() is None:
                raise _Forgotten
            # the inbox keeps the task's events under this lock: none commits between the mark and the key's end
            await taskseal.lock(conn, task_id)
            held = await self.gate(conn, task_id, row.closed_at)
            if held is not None:
                raise _Held(held)
            ids = ids.union(await collect(conn, task_id))
            await refetch.mark(conn, task_id)  # its read and profile events: a later read asks the hub again
            # what the workgroup's merge gate reads of the task stays, as references with session tags (ADR-776 4)
            await gate_facts.keep(conn, task_id)
            rows = await delete_rows(conn, ids.all, task_id)
            # the task's key goes before the commit (ADR-776 section 2a): what PostgreSQL keeps of the deleted rows -
            # dead row versions, WAL, a clone of the store - is ciphertext no key opens any more; a failed commit
            # leaves rows nobody can open, and the next attempt deletes them
            await bulkio.run(self.keys.destroy, task_id)
            sealfile.forget(task_id)  # and no seal of a scratch directory keeps it in memory (ADR-776 section 2b)
            await conn.execute("DELETE FROM runner.task_wipe WHERE task_id = %s", (task_id,))
            detail = {
                "rows": rows,
                "entries": paths,
                "bytes": size,
                "guest": guest,
                "guest_left": guest_left,
                "attempts": row.attempts + 1,
                "reason": None,
            }
            await self.enqueue(conn, "audit", audit_body(task_id, "ok", detail, learned=row.learned))
        self.stats.wiped += 1
        self.line(
            f"runner.task_wipe done task_id={task_id} rows={rows} entries={paths} bytes={size} guest={guest}"
            f" guest_left={guest_left} attempts={row.attempts + 1}"
        )

    async def _drop_cached(self, task_id: str) -> tuple[int, int]:
        """Remove the GitHub archives and blobs only the task used (module docstring, step 3); (paths, bytes). The
        blob store's exclusive lock is held from before the usage is read until the blobs went, so no restore of a
        checkpoint sealed before 2026-12-12 reads a blob while it goes. Since the ADR-072 addendum of 2026-12-12 no
        checkpoint records or writes a blob (until then a checkpoint recorded its blobs before it took the shared
        lock). Without a store no blob is removed."""
        lock = await bulkio.run(blob_lock, self.blobs)
        try:
            async with self.pool.connection() as conn:
                params = {"task": task_id}
                names = await _texts(conn, _only_task("github_archive_use", "name"), params)
                shas = await _texts(conn, _only_task("context_blob_use", "sha"), params) if lock else set()
            return await bulkio.run(remove_cached, self.archives, self.blobs, sorted(names), sorted(shas))
        finally:
            if lock is not None:
                lock.close()

    async def _wait(self, row: Row, gate: str) -> None:
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(
                "UPDATE runner.task_wipe SET state = 'waiting', reason = %s, next_at = %s WHERE task_id = %s",
                (gate, self.now() + timedelta(seconds=WAIT_S), row.task_id),
            )
        if (row.state, row.reason) != ("waiting", gate):
            self.line(f"runner.task_wipe waiting task_id={row.task_id} reason={gate}")

    async def _fail(self, row: Row, reason: str, audited: Callable[[Row], Awaitable[Row]]) -> None:
        attempts = row.attempts + 1
        audits = (row.state, row.reason) != ("failed", reason)
        if audits or reason == "held_auto_merge":
            # only a failure with a new reason writes an audit, so only then is the hub asked - and on every failure
            # `held_auto_merge`: of a task whose workgroup the device left after the first one, the hub never ends the
            # attempt, and only the answer `gone` lets the gate through
            row = await audited(row)
        async with self.pool.connection() as conn, conn.transaction():
            cursor = await conn.execute(
                "UPDATE runner.task_wipe SET state = 'failed', reason = %s, attempts = %s, next_at = %s"
                " WHERE task_id = %s RETURNING learned",
                (reason, attempts, self.now() + timedelta(seconds=retry_delay(attempts)), row.task_id),
            )
            stored = await cursor.fetchone()
            if stored is not None and audits:
                # as recorded: an earlier step of this attempt may have learned the task `gone`
                row = replace(row, learned=str(stored[0]))
                detail = {
                    "rows": 0,
                    "entries": 0,
                    "bytes": 0,
                    "guest": 0,
                    "guest_left": 0,
                    "attempts": attempts,
                    "reason": reason,
                }
                await self.enqueue(conn, "audit", audit_body(row.task_id, "failed", detail, learned=row.learned))
        self.stats.failures += 1
        self.line(f"runner.alert task_wipe_failed task_id={row.task_id} attempts={attempts} reason={reason}")
