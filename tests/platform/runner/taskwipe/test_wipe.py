"""U-RUN-taskwipe (ADR-776): a closed task leaves nothing on the runner device.

The proof (`test_nothing_of_a_closed_task_remains_on_the_device`): every kind of artefact the runner keeps of a task -
its rows in every store table that can hold one (sessions, operations and their results, prompts and read events,
checkpoints and logs with their cache files, work, browser and test VMs, a dedicated Mac, a workgroup VM made for the
task, modes, merge preparations, branch keeper rounds, pull-request links, pauses, profiles, ...) and its files below
the runner home (per-operation scratch, checkpoint cache, a symbolic link) - is created for the task and for a second
task that stays open. After the close the wipe runs; then a dump of every table of the schema `runner` and a walk of
the whole runner home (names and contents) find none of the closed task's IDs, the open task keeps every row and file,
and the only outbox item that names the task is the audit `runner.task_wiped` with its counts. A table added later
must be named here (`test_every_table_with_an_id_column_is_covered`), so it cannot escape the wipe unnoticed.

Real PostgreSQL; the guests are a fake (`taskwipe.guest` has its own tests).
"""

from __future__ import annotations

import asyncio
import errno
import fcntl
import io
import json
import os
import shutil
import stat
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from agent_runner import bulkio, sealfile, taskkeys, taskseal
from agent_runner.contexts.cache import Cache
from agent_runner.crypto import event as crypto_event
from agent_runner.crypto import storage
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import Identity
from agent_runner.errors import RunnerError
from agent_runner.github import automerge
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.operations import records, results
from agent_runner.operations.settings import MergeCriteria
from agent_runner.queries import projection, refetch
from agent_runner.reviews import criteria, gate_facts
from agent_runner.reviews import store as review_store
from agent_runner.store.pool import open_pool
from agent_runner.subagents import results as subagent_results
from agent_runner.sync import outbox
from agent_runner.taskwipe import wipe
from agent_runner.taskwipe.wipe import Ids, Row, Stats, Wiper

KEY = bytes(range(32))
WALL = 1_795_000_000.0
SHA = "a" * 40
DIGEST = "b" * 64


@dataclass
class TaskIds:
    """Every ID of one task's artefacts in this test."""

    task: str = field(default_factory=uuid7)
    org: str = field(default_factory=uuid7)
    wg: str = field(default_factory=uuid7)
    user: str = field(default_factory=uuid7)
    main: str = field(default_factory=uuid7)
    child: str = field(default_factory=uuid7)
    op_main: str = field(default_factory=uuid7)
    op_child: str = field(default_factory=uuid7)
    op_pull: str = field(default_factory=uuid7)
    prompt: str = field(default_factory=uuid7)
    read: str = field(default_factory=uuid7)
    result_event: str = field(default_factory=uuid7)
    continuation: str = field(default_factory=uuid7)
    checkpoint: str = field(default_factory=uuid7)
    log: str = field(default_factory=uuid7)
    ping: str = field(default_factory=uuid7)
    merge: str = field(default_factory=uuid7)
    meta_event: str = field(default_factory=uuid7)
    notice: str = field(default_factory=uuid7)
    remote: str = field(default_factory=uuid7)
    remote_event: str = field(default_factory=uuid7)
    suffix: str = "01"

    @property
    def own(self) -> set[str]:
        """The IDs that name this task's artefacts (not the shared organization, workgroup and person)."""
        shared = {self.org, self.wg, self.user}
        return {value for key, value in vars(self).items() if key != "suffix" and value not in shared}


@dataclass
class Rig:
    pool: Any
    home: Path
    log: io.StringIO
    clock: list[float]
    stats: Stats
    purged: list[tuple[tuple[str, str], ...]] = field(default_factory=list)
    purged_tasks: list[str] = field(default_factory=list)
    purge_answer: Callable[[Sequence[tuple[str, str]]], Awaitable[tuple[int, int]]] | None = None
    wiper: Wiper | None = None

    @property
    def roots(self) -> tuple[Path, Path]:
        return (self.home / "tmp", self.home / "contexts")

    def advance(self, seconds: float) -> None:
        self.clock[0] += seconds

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.clock[0], UTC)

    async def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            cursor = await conn.execute(query, params or None)
            return list(await cursor.fetchall())

    async def execute(self, query: str, *params: object) -> None:
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(query, params or None)

    async def audits(self) -> list[dict[str, Any]]:
        found = await self.rows("SELECT origin_seq, item_kind, body_ct FROM runner.outbox ORDER BY origin_seq")
        items = [outbox.open_item(KEY, seq, kind, bytes(blob)) for seq, kind, blob in found]
        return [item for item in items if item.get("action") == wipe.ACTION]

    async def row(self, task_id: str) -> Row:
        async with self.pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT task_id::text, closed_at, state, reason, attempts, next_at, learned FROM runner.task_wipe"
                " WHERE task_id = %s",
                (task_id,),
            )
            found = await cursor.fetchone()
        assert found is not None
        return Row(*found)


@asynccontextmanager
async def rig_for(dsn: str, home: Path) -> AsyncIterator[Rig]:
    pool = await open_pool(dsn, max_size=4)
    clock = [WALL]
    rig = Rig(pool=pool, home=home, log=io.StringIO(), clock=clock, stats=Stats())

    async def enqueue(conn: Any, kind: str, body: Any) -> int:
        return await outbox.enqueue(conn, KEY, kind, body)

    async def purge(vms: Sequence[tuple[str, str]], task_id: str) -> tuple[int, int]:
        rig.purged.append(tuple(vms))
        rig.purged_tasks.append(task_id)
        if rig.purge_answer is not None:
            return await rig.purge_answer(vms)
        return len(vms), 0

    rig.wiper = Wiper(
        pool=pool,
        enqueue=enqueue,
        roots=rig.roots,
        blobs=home / "contexts" / "blobs",
        purge=purge,
        wall=lambda: clock[0],
        log=rig.log,
        stats=rig.stats,
    )
    try:
        yield rig
    finally:
        await pool.close()


def run(dsn: str, home: Path, body: Callable[[Rig], Awaitable[None]]) -> None:
    async def main() -> None:
        async with rig_for(dsn, home) as rig:
            await body(rig)

    asyncio.run(main())


def wiper(rig: Rig) -> Wiper:
    assert rig.wiper is not None
    return rig.wiper


# -- the artefacts of a task -------------------------------------------------------------------------------------------

AT = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
COVERED = [
    *("branch_keeper", "browser_session", "context_blob_use", "context_object", "context_pr_involvement"),
    *("context_pr_link", "creation_post", "github_archive_use"),
    *("context_session", "credit_pause", "git_tree", "github_selection", "golden_switch_hold", "mac", "mac_erase"),
    *("mac_mirror", "merge_prep", "model_pause", "mode_driver", "moved_target", "operation", "operation_result"),
    *("operator_binding", "operator_origin", "orchestrator", "orchestrator_state", "ping", "platform_prompt"),
    *("pr_outcome", "profile_event", "prompt_delivery", "prompt_event", "prompt_withdrawal", "read_event", "session"),
    *("session_profile", "subagent_instruction", "task_mode", "test_run", "turn_retry", "vm", "workspace_state"),
    *("telegram_out", "telegram_poll", "telegram_question", "telegram_update", "workvm", "workvm_mirror"),
    "relay_grant",
    *("remote_child", "remote_child_event", "auto_merge_attempt"),
    "session_question_rule",  # ADR-2194: what a main session's start handed its guest of the question rule
    "session_turn",  # #2310: the number of prompts a main session's guest accepted
    "session_question_attempt",  # #2335: a start of a main session prepared and not acknowledged, with its rule
    "test_run_files",  # ADR-2488: the size and times of a run's kept result files
    "placed_result",  # ADR-1776: the sealed result of a run placed on this device, kept until its source took it
    "orchestrator_session",  # #5641: the mark of a session that is or was the main orchestrator
]
"""Every table the artefacts of `store_task` fill."""
NOT_PER_TASK = {
    "run_grant": "a central executor's grant of a placed run: the IDs of the grant and the attempt, a digest, a count"
    " and times, no ID of a task or session (ADR-2970)",
    "merge_gate_fact": "what the merge gate reads of a wiped task: references and session tags, no ID of a task"
    " (ADR-776 section 4, `reviews.gate_facts`)",
    "child_params": "a parent's instruction to a child placed here, named by the parent's session and operation on"
    " another device; kept a day (`subagents.remote.KEEP_PARAMS`) and sealed with the task's key (ADR-776 section 4)",
    "access_limit": "a model access key's limit (own:<person>, operator:<file>, dfxkey:<key>)",
    "billing_meter": "the runtime measured per workgroup VM",
    "credential_cache": "a person's credential records",
    "device_request": "a person's device requests (logins, checks)",
    "dfx_key": "an organization's DFX key",
    "dfx_key_issued": "the DFX keys issued by this device",
    "github_default": "the default GitHub identity of an organization or workgroup",
    "github_enablement": "the workgroups a GitHub identity is enabled for",
    "github_identity_cache": "GitHub identity records",
    "github_minted": "hashes of minted GitHub tokens",
    "golden_switch": "a workgroup VM's move to a newer golden",
    "golden_switch_attempt": "the attempts of that move",
    "golden_switch_request": "an operator's request of that move",
    "guest_cursor": "the journal position of a workgroup VM",
    "inbox_cursor": "the inbox position of a scope",
    "inbox_begin": "how far a begin of a workgroup scope came that did not end yet (ADR-538 section 6a)",
    "inbox_start": "the position a device began a workgroup scope at (ADR-538 section 6a)",
    "log_entry": "an organization's membership log",
    "log_head": "an organization's membership log head",
    "mac_box": "a dedicated Mac box of the device (its `host_key`); its Macs are rows of `mac`",
    "mailbox_seen": "the mailbox records seen",
    "outbox_held": "sealed items waiting for a newer key epoch (pushed and pruned by the retention)",
    "read_refetch": "the scopes a wiped task's reads ask the hub for again, by a digest of the task ID (`refetch.tag`)",
    "scope_key": "the keys of organizations, workgroups and persons",
    "skill_settings": "the skill source settings of an organization or workgroup (ADR-433)",
    "subscription_cache": "subscription records",
    "subscription_generation": "when a subscription record was stored again, keyed by its ID, no session or task",
    "subscription_renewal": "renewed subscription tokens owed to the hub",
    # 20261214101500_credential_renewal (#1070): keyed by the owner and the record kind, no session or task
    "credential_renewal": "an owner's renewed program login owed to the hub, like subscription_renewal",
    "program_renewal": "a renewed login of the second program owed to the hub, like subscription_renewal",
    "login_refusal": "what the usage endpoint refused, keyed by the record ID of a login, no session or task",
    # 20261216230556_central_kept: only a central executor writes them, for sessions of other devices
    "central_kept_copy": "a central executor's sealed copy of a result for a session on another device; gone 30"
    " minutes after the hub ended its operation (`central.operations.KEEP_S`)",
    "central_kept_params": "a central executor's sealed items of a pre-check for a session on another device; gone 30"
    " minutes after they came (`central.operations.KEEP_S`)",
    # the execution of ADR-538 P4 part 6: only a central executor writes it, for operations of other devices' sessions
    "central_ended": "a central executor's record that it ended an operation of a session on another device; gone 30"
    " minutes after it was written once the hub no longer lists the operation (`central.execution.Ended.prune`)",
    "telegram_notice": "the one-time notice per linked Telegram account of a person",
    "usage_pending": "usage owed to the hub: a precondition of the wipe (`usage`), never deleted before it is written",
    "vm_broken": "a workgroup VM set aside",
    "vm_cordon": "a workgroup VM closed for new sessions",
    "vm_replace_request": "an operator's replacement of a workgroup VM",
    "workgroup_settings": "a workgroup's settings",
    # 20261227132219_workvm_placement_end: a placement without a VM row
    "workvm_placement_end": "the end of a placement the hub has not taken yet, keyed by the placement, no session or"
    " task; the row goes once the hub took it",
    # 20261231221100_workvm_unheard: keyed by the work VM, whose row takes it along (ON DELETE CASCADE)
    "workvm_unheard": "a failure of a work VM for its next call, the platform's own sentence; it goes after that call"
    " and with the VM's row, which the wipe deletes",
    "task_wipe": "the wipe's own row, deleted in the transaction that deletes the task's last rows",
}


SHARED_ARCHIVE = "c" * 64
SHARED_BLOB = "ab" + "0" * 38


def own_archive(ids: TaskIds) -> str:
    return "a" * 62 + ids.suffix


def own_blob(ids: TaskIds) -> str:
    return "b" * 38 + ids.suffix


def blob_path(home: Path, sha: str) -> Path:
    return home / "contexts" / "blobs" / sha[:2] / sha


async def store_task(rig: Rig, ids: TaskIds, home: Path) -> None:
    """Every kind of artefact of one task, rows and files; its sessions have ended and its VMs are gone."""
    s = ids.suffix
    statements: list[tuple[str, tuple[object, ...]]] = [
        (
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, state, depth, parent_id)"
            " VALUES (%s, %s, %s, %s, %s, 'stopped', 0, NULL), (%s, %s, %s, %s, %s, 'failed', 1, %s)",
            (
                ids.main,
                ids.task,
                ids.org,
                ids.wg,
                f"vm-0000{s}01",
                ids.child,
                ids.task,
                ids.org,
                ids.wg,
                f"vm-0000{s}01",
                ids.main,
            ),
        ),
        (
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, result,"
            " result_event_id, child_session_id) VALUES"
            " (%s, %s, %s, %s, 'dfx.debug', 'succeeded', %s, %s, %s, NULL),"
            " (%s, %s, %s, %s, 'test.run', 'failed', '{}', NULL, NULL, NULL),"
            " (%s, %s, %s, %s, 'github.create_pull_request', 'succeeded', '{}', '{}', NULL, %s)",
            (
                ids.op_main,
                ids.main,
                ids.task,
                ids.wg,
                Jsonb({"table": "buy_crypto"}),
                Jsonb({"rows": [{"id": 7}]}),
                ids.result_event,
                ids.op_child,
                ids.child,
                ids.task,
                ids.wg,
                ids.op_pull,
                ids.main,
                ids.task,
                ids.wg,
                ids.child,
            ),
        ),
        (
            "INSERT INTO runner.operation_result (operation_id, event_id, org_id, wg_id, author_sig, sealed)"
            " VALUES (%s, %s, %s, %s, 'sig', '{}')",
            (ids.op_main, ids.result_event, ids.org, ids.wg),
        ),
        (
            "INSERT INTO runner.prompt_event (event_id, org_id, wg_id, task_id, scope_seq, author_sig, sealed)"
            " VALUES (%s, %s, %s, %s, 1, 'sig', '{}')",
            (ids.prompt, ids.org, ids.wg, ids.task),
        ),
        (
            "INSERT INTO runner.prompt_delivery (event_id, session_id, state, task_id) VALUES (%s, %s, 'accepted', %s)",
            (ids.prompt, ids.main, ids.task),
        ),
        ("INSERT INTO runner.prompt_withdrawal (event_id) VALUES (%s)", (ids.prompt,)),
        (
            "INSERT INTO runner.read_event (event_id, kind, org_id, scope, scope_id, scope_seq, task_id, ref,"
            " author_id, ts, received_at, author_sig, sealed)"
            " VALUES (%s, 'session.output', %s, 'wg', %s, 2, %s, %s, %s, 't', 't', 'sig', '{}')",
            (ids.read, ids.org, ids.wg, ids.task, ids.main, ids.user),
        ),
        (
            "INSERT INTO runner.platform_prompt (prompt_id, session_id, cause) VALUES (%s, %s, 'retry')",
            (ids.continuation, ids.main),
        ),
        (
            "INSERT INTO runner.context_session (session_id, task_id, org_id, wg_id, restored_object_id)"
            " VALUES (%s, %s, %s, %s, %s)",
            (ids.main, ids.task, ids.org, ids.wg, ids.checkpoint),
        ),
        (
            "INSERT INTO runner.context_object (object_id, task_id, session_id, org_id, wg_id, source, state,"
            " manifest, sig, bytes, created_at, kind) VALUES"
            " (%s, %s, %s, %s, %s, 'local', 'committed', '{}', 'sig', 10, %s, 'context'),"
            " (%s, %s, %s, %s, %s, 'local', 'committed', '{}', 'sig', 10, %s, 'log')",
            (
                ids.checkpoint,
                ids.task,
                ids.main,
                ids.org,
                ids.wg,
                AT,
                ids.log,
                ids.task,
                ids.child,
                ids.org,
                ids.wg,
                AT,
            ),
        ),
        ("INSERT INTO runner.context_pr_link (operation_id, state) VALUES (%s, 'done')", (ids.op_pull,)),
        ("INSERT INTO runner.context_pr_involvement (operation_id, state) VALUES (%s, 'done')", (ids.op_pull,)),
        (
            "INSERT INTO runner.creation_post (id, operation_id, session_id, repo, head, base, sent_at)"
            " VALUES (%s, %s, %s, 'o/r', 'o:h', 'main', %s)",
            (uuid7(), ids.op_pull, ids.main, AT),
        ),
        ("INSERT INTO runner.pr_outcome (operation_id, outcome) VALUES (%s, 'open')", (ids.op_pull,)),
        (
            "INSERT INTO runner.workvm (id, lima_name, slot, scope, task_id, session_id, requested_by, org_id, wg_id,"
            " size, cpus, memory_mib, disk_gib, image, state, created_at, last_used_at, deleted_at, delete_reason)"
            " VALUES (%s, %s, %s, 'session', %s, %s, %s, %s, %s, 'standard', 4, 8192, 50, 'img', 'deleted', %s, %s,"
            " %s, 'task_closed')",
            (f"wvm-0000{s}01", f"lima-{s}", int(s), ids.task, ids.main, ids.user, ids.org, ids.wg, AT, AT, AT),
        ),
        (
            "INSERT INTO runner.workvm_mirror (workvm_id, session_id, root, manifest, updated_at)"
            " VALUES (%s, %s, '/workspace', '{}', %s)",
            (f"wvm-0000{s}01", ids.main, AT),
        ),
        (
            "INSERT INTO runner.test_run (run_id, operation_id, session_id, task_id, org_id, wg_id, kind, command,"
            " cwd, size, timeout_seconds, state, started_at) VALUES (%s, %s, %s, %s, %s, %s, 'unit', 'pytest', '.',"
            " 'standard', 60, 'passed', %s)",
            (f"tr-00000000{s}01", ids.op_child, ids.child, ids.task, ids.org, ids.wg, AT),
        ),
        # the kept result files of that run (ADR-2488)
        (
            "INSERT INTO runner.test_run_files (run_id, task_id, bytes, kept_at, kept_until)"
            " VALUES (%s, %s, 10, %s, %s::timestamptz + interval '1 day')",
            (f"tr-00000000{s}01", ids.task, AT, AT),
        ),
        (
            "INSERT INTO runner.browser_session (browser_id, operation_id, session_id, task_id, org_id, wg_id, state,"
            " idle_seconds, implicit, opened_at, last_call_at, closed_at, close_reason)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'closed', 600, false, %s, %s, %s, 'task_closed')",
            (f"br-00000000{s}01", ids.op_main, ids.main, ids.task, ids.org, ids.wg, AT, AT, AT),
        ),
        (
            "INSERT INTO runner.mac_box (id, name, host, ssh_port, serial, model, chip, cpus, memory_gib, disk_gib,"
            " erase_method, state, state_since, added_at)"
            " VALUES (%s, %s, 'h', 22, 's', 'm', 'c', 8, 16, 256, 'mdm', 'free', %s, %s)",
            (f"mb-0000{s}01", f"box-{s}", AT, AT),
        ),
        (
            "INSERT INTO runner.mac (id, box_id, scope, task_id, requested_by, org_id, wg_id, purpose, account,"
            " state, created_at, last_used_at, until, released_at, release_reason)"
            " VALUES (%s, %s, 'task', %s, %s, %s, %s, 'build the app of the task', %s, 'released', %s, %s, %s, %s,"
            " 'task_closed')",
            (
                f"mac-0000{s}01",
                f"mb-0000{s}01",
                ids.task,
                ids.user,
                ids.org,
                ids.wg,
                f"agent-0000{s}01",
                AT,
                AT,
                AT,
                AT,
            ),
        ),
        (
            "INSERT INTO runner.mac_mirror (mac_id, session_id, root, manifest, updated_at)"
            " VALUES (%s, %s, '/workspace', '{}', %s)",
            (f"mac-0000{s}01", ids.main, AT),
        ),
        (
            "INSERT INTO runner.mac_erase (box_id, mac_id, method, started_at, ended_at, outcome, confirmed_at)"
            " VALUES (%s, %s, 'mdm', %s, %s, 'erased', %s)",
            (f"mb-0000{s}01", f"mac-0000{s}01", AT, AT, AT),
        ),
        (
            "INSERT INTO runner.vm (id, lima_name, golden_version, wg_id, org_id, state, control_token_hash, cpus,"
            " memory_mib, dedicated_task_id) VALUES (%s, %s, 'g', %s, %s, 'deleted', 'h', 4, 8192, %s)",
            (f"vm-0000{s}02", f"vm-lima-{s}", ids.wg, ids.org, ids.task),
        ),
        (
            "INSERT INTO runner.subagent_instruction (operation_id, child_session_id, parent_session_id, created_at)"
            " VALUES (%s, %s, %s, %s)",
            (ids.op_pull, ids.child, ids.main, AT),
        ),
        # a child of the main session placed on another device (ADR-631) and one of its kept outputs
        (
            "INSERT INTO runner.remote_child (session_id, parent_id, task_id, org_id, wg_id, operation_id)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (ids.remote, ids.main, ids.task, ids.org, ids.wg, ids.op_child),
        ),
        (
            "INSERT INTO runner.remote_child_event (event_id, session_id, kind, scope_seq, author_sig, sealed)"
            " VALUES (%s, %s, 'session.output', 1, 's', '{}')",
            (ids.remote_event, ids.remote),
        ),
        (
            "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, due_at)"
            " VALUES (%s, 'overloaded', %s, %s)",
            (ids.main, AT, AT),
        ),
        # the Telegram bridge of a hosted orchestrator's task: its main session, a prompt's event, a mirrored message
        (
            "INSERT INTO runner.telegram_poll (owner_id, session_id, session_created_at) VALUES (%s, %s, %s)",
            (ids.user, ids.main, AT),
        ),
        (
            "INSERT INTO runner.telegram_update (owner_id, update_id, state, event_id) VALUES (%s, 7, 'answered', %s)",
            (ids.user, ids.prompt),
        ),
        (
            "INSERT INTO runner.telegram_out (session_id, message_id, chat_id, state) VALUES (%s, 'm-1', 42, 'sent')",
            (ids.main,),
        ),
        # a question of the main session sent as a poll (ADR-993); its texts are sealed with the storage key
        (
            "INSERT INTO runner.telegram_question (owner_id, chat_id, message_id, session_id, draft_id, bot_id, kind,"
            " poll_id, sent_date, texts_ct) VALUES (%s, 42, 1, %s, 'd-1', 9, 'poll', 'p-1', 1, '\\x00')",
            (ids.user, ids.main),
        ),
        # the session grant a central executor issued for the main session (ADR-538 section 3a): only its digest
        (
            "INSERT INTO runner.relay_grant (grant_id, session_id, boot_key, token_digest, issued_at, ended_at)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (uuid7(), ids.main, "k" * 43, b"\x01" * 32, AT, AT),
        ),
        (
            "INSERT INTO runner.ping (id, session_id, kind, ref) VALUES (%s, %s, 'operation.finished', %s)",
            (ids.ping, ids.main, ids.op_main),
        ),
        (
            "INSERT INTO runner.task_mode (task_id, mode, version, chosen_by, way, changed_at)"
            " VALUES (%s, 'test', 1, %s, 'web', %s)",
            (ids.task, ids.user, AT),
        ),
        (
            "INSERT INTO runner.mode_driver (task_id, mode, step, counters, updated_at)"
            " VALUES (%s, 'test', 'done', '{}', %s)",
            (ids.task, AT),
        ),
        (
            "INSERT INTO runner.merge_prep (id, session_id, repo, number, branch, head_sha, base_sha, merge_base_sha,"
            " changed, conflicts, sides, markers, state)"
            " VALUES (%s, %s, 'example-org/example-repo', 1, 'b', %s, %s, %s, '[]', '[]', '{}', '{}', 'pushed')",
            (ids.merge, ids.main, SHA, SHA, SHA),
        ),
        (
            "INSERT INTO runner.workspace_state (session_id, dir, digest) VALUES (%s, 'repos/a/b', %s)",
            (ids.main, DIGEST),
        ),
        (
            "INSERT INTO runner.git_tree (session_id, dir, commit_sha, repo, files, pushed)"
            " VALUES (%s, 'repos/a/b', %s, 'example-org/example-repo', '\\x00', true)",
            (ids.main, SHA),
        ),
        (
            "INSERT INTO runner.branch_keeper (session_id, repo, number, base_sha, head_sha, outcome)"
            " VALUES (%s, 'example-org/example-repo', 1, %s, %s, 'merged')",
            (ids.main, SHA, SHA),
        ),
        (
            "INSERT INTO runner.moved_target (session_id, message_id, final) VALUES (%s, 'm', true)",
            (ids.main,),
        ),
        (
            # its outcome taken by the hub (`reported_at`): an unreported one holds the wipe (gate `auto_merge`)
            "INSERT INTO runner.auto_merge_attempt (id, task_id, wg_id, epoch, tag, outcome, done_at, reported_at)"
            " VALUES (%s, %s, %s, 1, 't', 'merged', now(), now())",
            (uuid7(), ids.task, ids.wg),
        ),
        ("INSERT INTO runner.github_selection (session_id, task_id) VALUES (%s, %s)", (ids.main, ids.task)),
        ("INSERT INTO runner.session_profile (session_id, created_at) VALUES (%s, %s)", (ids.main, AT)),
        ("INSERT INTO runner.session_question_rule (session_id, reasons) VALUES (%s, %s)", (ids.main, '["sign_in"]')),
        ("INSERT INTO runner.session_turn (session_id, turn) VALUES (%s, 3)", (ids.main,)),
        (
            "INSERT INTO runner.session_question_attempt (attempt_id, session_id, reasons, ack_form)"
            " VALUES (%s, %s, %s, 'attempt')",
            (uuid7(), ids.main, '["sign_in"]'),
        ),
        # the result of the child's test run placed on this device (ADR-1776), sealed to its source and not taken yet
        (
            "INSERT INTO runner.placed_result (placement_id, operation_id, session_id, source, sealed, sig, outcome,"
            " kept_at) VALUES (%s, %s, %s, %s, %s, %s, 'passed', %s)",
            (uuid7(), ids.op_child, ids.child, uuid7(), b"\x00" * 48, "s" * 86, AT),
        ),
        (
            "INSERT INTO runner.model_pause (session_id, kind, interrupted, paused_at, from_access)"
            " VALUES (%s, 'wait', false, %s, 'platform')",
            (ids.main, AT),
        ),
        (
            "INSERT INTO runner.credit_pause (session_id, org_id, interrupted, paused_at) VALUES (%s, %s, false, %s)",
            (ids.child, ids.org, AT),
        ),
        ("INSERT INTO runner.operator_binding (session_id, file_name) VALUES (%s, 'pool')", (ids.main,)),
        ("INSERT INTO runner.operator_origin (session_id) VALUES (%s)", (ids.child,)),
        (
            "INSERT INTO runner.orchestrator (session_id, pairing_id, state, registered_at)"
            " VALUES (%s, %s, 'ended', %s)",
            (ids.main, ids.ping, AT),
        ),
        ("INSERT INTO runner.orchestrator_session (session_id, marked_at) VALUES (%s, %s)", (ids.main, AT)),
        (
            "INSERT INTO runner.orchestrator_state (session_id, pairing_id, owner_id, epoch, ct, vm_id, saved_at)"
            " VALUES (%s, %s, %s, 1, '\\x00', 'vm-00000001', %s)",
            (ids.main, ids.ping, ids.user, AT),
        ),
        (
            "INSERT INTO runner.golden_switch_hold (vm_id, reason, session_key, since)"
            " VALUES (%s, 'checkpoint_due', %s, %s)",
            (f"vm-0000{s}01", ids.main, AT),
        ),
        (
            "INSERT INTO runner.profile_event (kind, org_id, object_id, event_id, ts, author_sig, sealed, scope_id)"
            " VALUES ('task.meta', %s, %s, %s, 't', 'sig', '{}', %s)",
            (ids.org, ids.task, ids.meta_event, ids.wg),
        ),
        # the GitHub archives (rows of an earlier version) and blobs the task used: its own and the shared ones
        (
            "INSERT INTO runner.github_archive_use (name, task_id) VALUES (%s, %s), (%s, %s)",
            (own_archive(ids), ids.task, SHARED_ARCHIVE, ids.task),
        ),
        (
            "INSERT INTO runner.context_blob_use (sha, task_id) VALUES (%s, %s), (%s, %s)",
            (own_blob(ids), ids.task, SHARED_BLOB, ids.task),
        ),
    ]
    async with rig.pool.connection() as conn, conn.transaction():
        for query, params in statements:
            await conn.execute(query, params)
    blob = blob_path(home, own_blob(ids))
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"sealed blob of the task " + ids.suffix.encode())
    # the files: per-operation scratch (nested), the checkpoint cache, a link that must not be followed
    scratch = home / "tmp" / f"op-{ids.op_main}" / "export"
    scratch.mkdir(parents=True)
    (scratch / "result.json").write_text(f'{{"rows": [{{"id": 7}}], "task": "{ids.task}"}}', encoding="utf-8")
    (home / "tmp" / f"op-{ids.op_child}").write_bytes(b"x" * 100)
    for object_id in (ids.checkpoint, ids.log):
        (home / "contexts" / object_id).mkdir(parents=True)
        (home / "contexts" / object_id / "0").write_bytes(b"sealed chunk")


async def dump(rig: Rig) -> dict[str, list[str]]:
    """`{table: the text of each row}` of every table of the schema `runner`."""
    async with rig.pool.connection() as conn:
        tables = await wipe.columns(conn)
        found: dict[str, list[str]] = {}
        for table in tables:
            cursor = await conn.execute(sql.SQL("SELECT t::text FROM runner.{} t").format(sql.Identifier(table)))
            found[table] = sorted(str(row[0]) for row in await cursor.fetchall())
    return found


def naming(rows: dict[str, list[str]], values: set[str]) -> dict[str, list[str]]:
    """The rows that name one of `values`, per table (tables without such a row left out)."""
    found = {table: [row for row in texts if any(value in row for value in values)] for table, texts in rows.items()}
    return {table: texts for table, texts in found.items() if texts}


def walk(home: Path) -> list[tuple[str, bytes]]:
    """Every path below `home` with the content of each regular file (links are not followed)."""
    found: list[tuple[str, bytes]] = []
    for parent, dirs, files in os.walk(home):
        for name in (*dirs, *files):
            path = Path(parent, name)
            content = path.read_bytes() if path.is_file() and not path.is_symlink() else b""
            found.append((str(path), content))
    return found


async def store_both(rig: Rig, closed: TaskIds, kept: TaskIds, home: Path, outside: Path) -> None:
    """The artefacts of both tasks, a link out of the home, the shared blob store and an event of the closed task held
    for a newer key epoch."""
    await store_task(rig, closed, home)
    await store_task(rig, kept, home)
    (home / "tmp" / f"op-{closed.op_pull}").symlink_to(outside)  # removed, never followed
    # a blob both tasks used: it stays (ADR-776 §4)
    blob_path(home, SHARED_BLOB).parent.mkdir(parents=True, exist_ok=True)
    blob_path(home, SHARED_BLOB).write_bytes(b"blob")
    # an event of the task held for a newer key epoch: it must still reach the hub
    await rig.execute(
        "INSERT INTO runner.outbox_held (scope, scope_id, item_kind, event_id, body_ct, created_at)"
        " VALUES ('wg', %s, 'operation_transition', %s, '\\x00', %s)",
        closed.wg,
        closed.result_event,
        AT,
    )
    # rows of the open task that refer to the closed one: a pending notice of a whiteboard entry of the closed task and
    # a session restored from its checkpoint (a successor) - references, never the closed task's own rows
    await rig.execute(
        "INSERT INTO runner.ping (id, session_id, kind, level, ref) VALUES (%s, %s, 'whiteboard.entry', 'task', %s)",
        kept.notice,
        kept.main,
        closed.task,
    )
    await rig.execute(
        "UPDATE runner.context_session SET restored_object_id = %s WHERE session_id = %s", closed.checkpoint, kept.main
    )


def assert_nothing_left(
    before: dict[str, list[str]], after: dict[str, list[str]], closed: TaskIds, kept: TaskIds
) -> None:
    """No table names the closed task but the held event, which stays as it was, and the open task's rows that refer
    to it; the open task keeps every row."""
    referring = {"ping": [closed.task], "context_session": [closed.checkpoint]}
    for table, texts in after.items():
        left = sorted(value for value in closed.own if any(value in text for text in texts))
        if table == "outbox_held":  # the held event goes to the hub as it is
            assert left == [closed.result_event]
            continue
        if table in referring:  # a reference of the open task's row, never a row of the closed task
            assert left == referring[table], (table, left)
            rows = [text for text in texts if any(value in text for value in left)]
            assert len(rows) == 1, (table, rows)
            assert kept.main in rows[0], (table, rows)
            continue
        assert left == [], f"runner.{table} still names the closed task: {left}"
    assert after["outbox_held"] == before["outbox_held"]
    kept_before = naming(before, kept.own)
    assert naming(after, kept.own) == kept_before  # the open task keeps every row
    assert sorted(set(COVERED) - set(kept_before) - {"mac_erase"}) == []  # each table held the open task too


async def assert_caches(rig: Rig, home: Path, closed: TaskIds, kept: TaskIds) -> None:
    """The blob only the closed task used went; the shared one and the open task's stay, with the open task's usage rows
    only."""
    assert not blob_path(home, own_blob(closed)).exists()
    assert blob_path(home, SHARED_BLOB).is_file()
    assert blob_path(home, own_blob(kept)).is_file()
    assert await rig.rows("SELECT name, task_id::text FROM runner.github_archive_use ORDER BY name") == [
        (own_archive(kept), kept.task),
        (SHARED_ARCHIVE, kept.task),
    ]
    assert await rig.rows("SELECT sha, task_id::text FROM runner.context_blob_use ORDER BY sha") == [
        (SHARED_BLOB, kept.task),
        (own_blob(kept), kept.task),
    ]


async def cluster_bytes(rig: Rig) -> bytes:
    """Every file of the store's database and every WAL segment of its cluster, after a checkpoint wrote the pages:
    what a copy of the disk would hold, read through the server (`pg_read_binary_file`, superuser of the test)."""
    async with rig.pool.connection() as conn:
        await conn.execute("CHECKPOINT")
        cursor = await conn.execute(
            "SELECT 'base/' || d.oid || '/' || f FROM pg_database d, pg_ls_dir('base/' || d.oid) f"
            " WHERE d.datname = current_database()"
            " UNION ALL SELECT 'pg_wal/' || name FROM pg_ls_waldir()"
        )
        paths = [str(row[0]) for row in await cursor.fetchall()]
        found = []
        for path in paths:
            cursor = await conn.execute("SELECT pg_read_binary_file(%s, true)", (path,))
            row = await cursor.fetchone()
            if row is not None and row[0] is not None:
                found.append(bytes(row[0]))
    return b"".join(found)


def test_no_plaintext_of_a_result_outlives_the_wipe_in_the_database_or_wal(store_dsn: str, tmp_path: Path) -> None:
    """ADR-776 section 2a: a production log line in a `loki.query` result never reaches PostgreSQL in plaintext - not
    in the database files, not in the WAL - and once the task is wiped its key is gone, so the ciphertext a copy of the
    disk keeps (dead row versions, WAL, a clone of the store) opens no more. The query text in the parameters, which
    the store keeps in plaintext, shows that the scan does find what a row holds, also after the wipe."""
    task = TaskIds()
    line = f"log line {uuid7()} card 4111"
    query = f'{{app="api"}} |= "{uuid7()}"'

    async def body(rig: Rig) -> None:
        await rig.execute(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, state, depth) VALUES"
            " (%s, %s, %s, %s, 'vm-00000901', 'stopped', 0)",
            task.main, task.task, task.org, task.wg,
        )  # fmt: skip
        result = {"result_type": "streams", "entries": [{"ts": "1", "line": line}], "rows_total": 1}
        async with rig.pool.connection() as conn, conn.transaction():
            assert await records.insert(
                conn, operation_id=task.op_main, session_id=task.main, task_id=task.task, wg_id=task.wg,
                org_id=task.org, vm_id="vm-00000901", pending_id=task.op_child, op_type="loki.query",
                params={"query": query, "since_minutes": 5}, requested_at="2026-12-09T10:00:00.000Z",
                idempotency_key=None, local_error=None, actor_id=None,
            )  # fmt: skip
            await records.update(
                conn,
                task.op_main,
                state="succeeded",
                result=result,
                answer={"operation_id": task.op_main, "status": "succeeded", "result": result},
            )
        async with rig.pool.connection() as conn:
            stored = await records.get(conn, task.op_main)
        assert stored is not None
        # the session's answer and the result read whole, from the ciphertext
        answer = {"operation_id": task.op_main, "status": "succeeded", "result": result}
        assert (stored.result, stored.answer) == (result, answer)
        [(plain, sealed)] = await rig.rows("SELECT result, result_ct FROM runner.operation WHERE id = %s", task.op_main)
        assert plain == {}  # a `loki.query` keeps no reference key
        keys = taskkeys.current()
        context = storage.operation_context(task.op_main, "result")
        assert keys.path(task.task).is_file()
        copies = await local_copies(rig, task, result)  # the event copies: outbox, operation_result, read_event

        before = await cluster_bytes(rig)
        assert query.encode() in before  # the scan sees the plaintext a row holds
        assert line.encode() not in before  # the log line never reached the store in plaintext
        for copy in copies:  # while the task's key exists, each copy opens to the log line
            assert line in copy.opened(), copy.where
        assert task.result_event in await local_drafts(rig)  # the readers of the local drafts see it
        disk = await file_copies(rig, tmp_path, task, line.encode())

        await wiper(rig).note([task.task], [])
        assert await wiper(rig).attempt(await rig.row(task.task), frozenset()) == "waiting"  # the hub lacks an item
        async with rig.pool.connection() as conn, conn.transaction():
            later = await outbox.enqueue(conn, KEY, "audit", AUDIT)  # an item of no task after the task's draft
            await outbox.acknowledge(conn, later)
        # acknowledged, but kept for the retention: a restored hub may ask for it again (`rewind`), and only the task's
        # key opens it for that push
        assert await wiper(rig).attempt(await rig.row(task.task), frozenset()) == "waiting"
        assert (await rig.row(task.task)).reason == "outbox"
        async with rig.pool.connection() as conn, conn.transaction():
            assert await outbox.prune(conn, retain_s=0) >= 1  # every acknowledged item but the newest
        assert await wiper(rig).attempt(await rig.row(task.task), frozenset()) == "done"

        after = await cluster_bytes(rig)
        assert line.encode() not in after
        assert query.encode() in after  # deleted rows stay as dead row versions and in the WAL
        assert bytes(sealed) in after  # so does the ciphertext of the result ...
        assert not keys.path(task.task).exists()
        with pytest.raises(taskkeys.KeyGone):  # ... and no key opens it any more
            keys.open(task.task, context, bytes(sealed))
        # every local copy as a dead row version keeps it: with the keys the device still holds - its storage key and
        # the workgroup's epoch key - none of them opens to the log line any more
        for copy in copies:
            assert copy.opened() == "", copy.where
        disk.assert_gone(task.task)

    run(store_dsn, tmp_path / "home", body)


@dataclass
class FileCopies:
    scratch: Path
    """A copy of the bytes of a scratch file of the task, as its blocks stay on the disk after the file went."""
    cache: Cache
    object_id: str
    """The cached chunk `<cache>/<object_id>/0`: left in place, as its blocks would be."""
    bound: tuple[Path, Path]
    """A commit pre-check's scratch of the task the operation never used, and a directory bound to the task that went
    without `unbind`."""

    def assert_gone(self, task_id: str) -> None:
        """After the wipe: the cached chunk reads as missing, the scratch file opens with no key of the task (a new
        one included), the pre-check's scratch is gone and no seal of the task - its key - stays in memory."""
        assert self.cache.read_chunk(task_id, self.object_id, 0) is None
        with pytest.raises(CryptoError):
            sealfile.read_bytes(self.scratch, sealfile.task_seal(task_id))
        pre_check, stray = self.bound
        assert not pre_check.exists()
        assert (sealfile.seal_for(pre_check / "blobs"), sealfile.seal_for(stray / "file")) == (None, None)


async def file_copies(rig: Rig, tmp_path: Path, task: TaskIds, content: bytes) -> FileCopies:
    """ADR-776 section 2b: `content` written as the runner writes a scratch file of the task (a checkpoint's
    export, `bulkio.scratch_dir` and `FileSink`) and as a cached checkpoint chunk, each read back whole while the
    task's key exists; a copy of the scratch file's bytes is kept after its directory went. Neither holds `content` in
    plaintext."""
    task_id = task.task
    disk = tmp_path / "disk"
    disk.mkdir()
    async with bulkio.scratch_dir(disk, task_id) as scratch:
        async with bulkio.FileSink(scratch / "context.tar") as sink:
            await sink.write(content)
        assert b"".join([piece async for piece in bulkio.read_chunks(scratch / "context.tar")]) == content
        copy = disk / "blocks-of-context.tar"
        copy.write_bytes((scratch / "context.tar").read_bytes())
    assert not scratch.exists()
    cache = Cache(disk / "contexts")
    object_id = str(uuid7())
    cache.write_chunk(task_id, object_id, 0, content)
    assert cache.read_chunk(task_id, object_id, 0) == content
    for raw in (copy.read_bytes(), (cache.directory(object_id) / "0").read_bytes()):
        assert content not in raw
    pre_check, stray = rig.roots[0] / f"op-{task.op_main}", tmp_path / "stray"
    for directory in (pre_check, stray):
        directory.mkdir(parents=True)
        sealfile.bind(directory, sealfile.task_seal(task_id))
    stray.rmdir()
    return FileCopies(copy, cache, object_id, (pre_check, stray))


AUDIT = {
    "action": "runner.alert",
    "result": "failed",
    "target_kind": "outbox",
    "target_id": "origin_seq_gap",
    "detail": {"alert": outbox.LOST_ALERT, "value": 1},
}
"""An outbox item of no task (the body `outbox.realign` writes)."""


def test_a_draft_whose_key_is_gone_opens_no_more(store_dsn: str, tmp_path: Path) -> None:
    """A draft of a task whose key is gone (the wipe waits for the outbox, so only a copy the device kept otherwise) is
    left out of the local drafts, and the outbox's readers get its body still sealed."""
    task = TaskIds()

    async def body(rig: Rig) -> None:
        draft = outbox.event_draft(
            id=task.prompt, org=task.org, scope="wg", scope_id=task.wg, kind="session.output",
            ts="2026-12-09T10:00:01.000Z", body={"text": "secret"}, wg=task.wg, task=task.task, session=task.main,
        )  # fmt: skip
        async with rig.pool.connection() as conn, conn.transaction():
            seq = await outbox.enqueue(conn, KEY, "event", draft)
        assert task.prompt in await local_drafts(rig)
        taskkeys.current().destroy(task.task)
        assert task.prompt not in await local_drafts(rig)
        async with rig.pool.connection() as conn:
            [item] = await outbox.load_batch(conn, KEY, seq - 1, 1)
        assert set(item.body["body"]) == {taskseal.TASK_CT}

    run(store_dsn, tmp_path / "home", body)


async def local_drafts(rig: Rig) -> list[str]:
    """The IDs of the event drafts `outbox.event_drafts` yields (the final text of a subagent, the Telegram mirror)."""
    async with rig.pool.connection() as conn:
        return [str(draft["header"]["id"]) async for draft in outbox.event_drafts(conn, KEY, AT - timedelta(days=3650))]


WG_KEY = bytes(range(32, 64))
"""The workgroup's epoch key of `local_copies`: the device keeps it after the wipe."""


@dataclass
class Copy:
    """One local copy of the result as its row holds it, and how the device would open it with its lasting keys."""

    where: str
    stored: Any
    opener: Callable[[Any], str]
    seq: int = 0

    def opened(self) -> str:
        """The plaintext the device reaches from the stored copy now ("" when no key it holds opens it)."""
        return self.opener(self.stored)


def _with_lasting_keys(stored: Any, author: Any) -> str:
    """A sealed event copy opened with the workgroup key - after the task's key opened it, if it still can."""
    event = taskseal.unwrap_event(stored)
    if event is None:
        return ""
    try:
        return crypto_event.open_event(WG_KEY, event, author).decode()
    except (CryptoError, KeyError, TypeError, ValueError):
        return ""


async def local_copies(rig: Rig, task: TaskIds, result: dict[str, Any]) -> list[Copy]:
    """The `operation.result` event of the task as the device keeps it beyond `runner.operation`: its draft and its
    sealed copy in the outbox, the verified copy (`operation_result`), a `session.output` that quotes it in the kept
    chat (`read_event`) and the kept result text of a subagent that quotes it (`subagent_instruction.final_text`,
    ADR-088 amendment PR-5819); each copy's stored form is read back from its row."""
    author = Identity.generate()
    body = {"operation_id": task.op_main, "status": "succeeded", "result": result}
    plain = json.dumps(body, separators=(",", ":"))

    def sealed_event(kind: str, event_id: str, payload: str) -> dict[str, Any]:
        header = crypto_event.new_header(
            id=event_id, org=task.org, scope="wg", scope_id=task.wg, epoch=1, author=task.user, kind=kind,
            ts="2026-12-09T10:00:01.000Z", lh=0, wg=task.wg, task=task.task, session=task.main,
            ref=task.op_main if kind == "operation.result" else "",
        )  # fmt: skip
        return crypto_event.seal_event(WG_KEY, header, payload.encode(), author.sig)

    result_event = sealed_event("operation.result", task.result_event, plain)
    output = sealed_event("session.output", task.read, json.dumps({"text": f"the logs say {result}"}))
    draft = outbox.event_draft(
        id=task.result_event, org=task.org, scope="wg", scope_id=task.wg, kind="operation.result",
        ts="2026-12-09T10:00:01.000Z", body=body, wg=task.wg, task=task.task, session=task.main, ref=task.op_main,
    )  # fmt: skip
    public = author.sig.public_key().public_bytes_raw()
    async with rig.pool.connection() as conn, conn.transaction():
        seq = await outbox.enqueue(conn, KEY, "event", draft)
        await outbox.store_sealed(conn, seq, result_event)
        await results.keep(
            conn, operation_id=task.op_main, event_id=task.result_event, org_id=task.org, wg_id=task.wg,
            author_sig=b64u_encode(public), sealed=result_event,
        )  # fmt: skip
        await projection.keep(
            conn, header=output["header"], scope_seq=7, received_at="2026-12-09T10:00:02.000Z",
            author_sig=b64u_encode(public), sealed=output,
        )  # fmt: skip
        await conn.execute(
            "INSERT INTO runner.subagent_instruction (operation_id, child_session_id, parent_session_id, created_at)"
            " VALUES (%s, %s, %s, now())",
            (task.op_child, task.child, task.main),
        )
        await subagent_results.keep(conn, task.task, task.op_child, f"the logs say {result}")
    [(kept_text,)] = await rig.rows(
        "SELECT final_text FROM runner.subagent_instruction WHERE operation_id = %s", task.op_child
    )
    [(blob, stored_sealed)] = await rig.rows("SELECT body_ct, sealed FROM runner.outbox WHERE origin_seq = %s", seq)
    by_event = "SELECT sealed FROM runner.{} WHERE event_id = %s"
    [(kept_result,)] = await rig.rows(by_event.format("operation_result"), task.result_event)
    [(kept_output,)] = await rig.rows(by_event.format("read_event"), task.read)

    def draft_body(stored: Any) -> str:
        opened = taskseal.unwrap_draft(outbox.open_item(KEY, seq, "event", bytes(stored)))
        return "" if opened is None else json.dumps(opened["body"])

    def subagent_result(stored: Any) -> str:
        return taskseal.unwrap_text(task.task, subagent_results.KEPT + task.op_child, stored) or ""

    return [
        Copy("outbox draft", blob, draft_body, seq),
        Copy("outbox sealed event", stored_sealed, lambda stored: _with_lasting_keys(stored, public)),
        Copy("operation_result", kept_result, lambda stored: _with_lasting_keys(stored, public)),
        Copy("read_event", kept_output, lambda stored: _with_lasting_keys(stored, public)),
        Copy("subagent result", kept_text, subagent_result),
    ]


def test_a_reopened_task_whose_failed_attempt_destroyed_its_key_drops_the_copies_that_no_longer_open(
    store_dsn: str, tmp_path: Path
) -> None:
    """An attempt destroys the task's key in step 4 and its commit fails - the rows come back, the key does not - and
    the task is listed open again (Review 2 of 16fe066e): the copies its key no longer opens go, the kept chat marked
    first, so a read asks the hub for it again; a reopened task whose key still opens its copies keeps them all."""
    task, kept = TaskIds(), TaskIds(suffix="02")

    async def body(rig: Rig) -> None:
        for ids in (task, kept):
            await local_copies(rig, ids, {"rows": 1})
            await wiper(rig).note([ids.task], [])
            await rig.execute("UPDATE runner.task_wipe SET attempts = 1 WHERE task_id = %s", ids.task)
        assert taskkeys.current().destroy(task.task)  # the failed attempt's step 4
        await wiper(rig).note([], [task.task, kept.task])
        assert await rig.rows("SELECT task_id::text FROM runner.task_wipe") == []
        by_task = "SELECT count(*) FROM runner.{} WHERE sealed->'header'->>'task' = %s"
        for table in ("read_event", "operation_result"):
            assert await rig.rows(by_task.format(table), task.task) == [(0,)], table
            assert await rig.rows(by_task.format(table), kept.task) == [(1,)], table
        async with rig.pool.connection() as conn:
            assert await refetch.marked(conn, task.wg, task.task) is not None
            assert await refetch.marked(conn, kept.wg, kept.task) is None
        assert f"runner.task_wipe unreadable_dropped task_id={task.task} rows=2" in rig.log.getvalue()

    run(store_dsn, tmp_path / "home", body)


def test_a_row_whose_key_is_gone_reads_its_references_only(store_dsn: str, tmp_path: Path) -> None:
    """A store restored from before a wipe (the clone of an update rolled back) holds rows whose key is gone: they read
    with the reference keys of their type and the short answer; a row from before the sealing reads as stored."""
    task = TaskIds()

    async def body(rig: Rig) -> None:
        result = {"number": 7, "url": "https://github.com/o/r/pull/7", "id": 9, "draft": False}
        async with rig.pool.connection() as conn, conn.transaction():
            for op_id, op_type in ((task.op_main, "github.create_pull_request"), (task.op_child, "dfx.debug")):
                await records.insert(
                    conn, operation_id=op_id, session_id=task.main, task_id=task.task, wg_id=task.wg,
                    org_id=task.org, vm_id="vm-00000901", pending_id=op_id, op_type=op_type, params={},
                    requested_at="2026-12-09T10:00:00.000Z", idempotency_key=None, local_error=None, actor_id=None,
                )  # fmt: skip
            await records.update(conn, task.op_main, state="succeeded", result={**result, "title": "x"})
            # an operation the store does not hold (deleted meanwhile): nothing is sealed, nothing is written
            await records.update(conn, task.op_pull, result={"rows": []})
            answer = {"operation_id": task.op_child, "status": "succeeded", "result": {"rows": []}}
            await records.update(conn, task.op_child, state="succeeded", result=None, answer=answer)
        assert taskkeys.current().destroy(task.task)
        async with rig.pool.connection() as conn:
            gone = await records.get(conn, task.op_main)
        assert gone is not None
        assert gone.result == result
        await records.task_key(task.task)  # the task was reopened: its new key is another one
        async with rig.pool.connection() as conn:
            pull, debug = await records.get(conn, task.op_main), await records.get(conn, task.op_child)
        assert pull is not None
        assert debug is not None
        assert (pull.result, debug.result, debug.answer) == (
            result,
            None,
            {"operation_id": task.op_child, "status": "succeeded"},
        )
        legacy_row = "UPDATE runner.operation SET result = %s, result_ct = NULL WHERE id = %s"
        await rig.execute(legacy_row, Jsonb({"rows": [1]}), task.op_child)
        async with rig.pool.connection() as conn:
            legacy = await records.get(conn, task.op_child)
        assert legacy is not None
        assert legacy.result == {"rows": [1]}

    run(store_dsn, tmp_path / "home", body)


def test_nothing_of_a_closed_task_remains_on_the_device(store_dsn: str, tmp_path: Path) -> None:
    home = tmp_path / "home"
    closed, kept = TaskIds(suffix="01"), TaskIds(suffix="02")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("not the runner's", encoding="utf-8")

    async def body(rig: Rig) -> None:
        await store_both(rig, closed, kept, home, outside)
        named = [path for path, _ in walk(home) if any(value in path for value in closed.own)]
        sizes = sum(os.lstat(path).st_size for path in named if not stat.S_ISDIR(os.lstat(path).st_mode))
        entries = len(named)
        assert entries == 9  # two scratch entries (one nested), two cached objects with a chunk each, one link
        # the blob only the closed task used goes too
        entries += 1
        sizes += blob_path(home, own_blob(closed)).stat().st_size
        before = await dump(rig)

        # both tasks' sessions ended before the close, so the desired state lists neither: the device learns the
        # close from the hub (`sweep`), and the open task stays
        asked: list[str] = []

        async def ask(task_id: str) -> str | None:
            asked.append(task_id)
            return "closed" if task_id == closed.task else "open"

        assert await wiper(rig).sweep(frozenset(), ask) == [closed.task]
        assert sorted(asked) == sorted([closed.task, kept.task])
        [row] = await wiper(rig).due(4)
        assert await wiper(rig).attempt(row, frozenset()) == "done"

        after = await dump(rig)
        assert_nothing_left(before, after, closed, kept)
        for path, content in walk(home):
            assert not any(value in path for value in closed.own), path
            assert not any(value.encode() in content for value in closed.own), path
        assert (outside / "keep.txt").read_text(encoding="utf-8") == "not the runner's"
        await assert_caches(rig, home, closed, kept)
        assert (home / "tmp" / f"op-{kept.op_main}" / "export" / "result.json").is_file()
        # each session of the task purged in its guest, which drops that task's draft pull-request state with it
        assert ([sorted(vms) for vms in rig.purged], rig.purged_tasks) == (
            [sorted([(closed.main, "vm-00000101"), (closed.child, "vm-00000101")])],
            [closed.task],
        )
        # the erase record of the Mac's box stays, without the link to the task's Mac
        assert await rig.rows("SELECT mac_id FROM runner.mac_erase WHERE box_id = 'mb-00000101'") == [(None,)]
        [audit] = await rig.audits()
        rows = sum(
            len(before[table]) - len(after[table])
            for table in before
            if table not in ("outbox", "read_refetch", "read_refetch_withdrawn")
        )
        assert len(after["outbox"]) == len(before["outbox"]) + 1  # the audit item
        closed_rows = [
            text
            for table, texts in naming(before, closed.own).items()
            if table != "outbox_held"
            for text in texts
            if not any(value in text for value in kept.own)  # the open task's rows that refer to the closed one stay
        ]
        assert rows == len(closed_rows)
        assert audit["detail"]["rows"] == rows, audit["detail"]
        assert audit == {
            "action": "runner.task_wiped",
            "result": "ok",
            "task_id": closed.task,
            "target_kind": "task",
            "target_id": closed.task,
            "detail": {
                "rows": rows,
                "entries": entries,
                "bytes": sizes,
                "guest": 2,
                "guest_left": 0,
                "attempts": 1,
                "reason": None,
            },
        }
        assert await rig.rows("SELECT * FROM runner.task_wipe") == []
        # its read events and title go; a later read asks the hub for them again (by a digest, never the ID)
        assert await rig.rows("SELECT scope_id::text, task_tag, from_seq, upto_seq FROM runner.read_refetch") == [
            (closed.wg, refetch.tag(closed.task), 1, 2)
        ]
        # its withdrawn prompt stays out of a refetched chat: a digest of the event ID, never the ID
        assert await rig.rows("SELECT event_tag FROM runner.read_refetch_withdrawn") == [
            (projection.withdrawn_tag(closed.prompt),)
        ]
        assert rig.stats.wiped == 1
        log = rig.log.getvalue()
        assert f"runner.task_wipe learned task_id={closed.task} state=closed\n" in log
        assert f"runner.task_wipe noted task_id={closed.task}\n" in log
        assert kept.task not in log
        assert f"runner.task_wipe done task_id={closed.task} rows={rows} entries={entries}" in log

    run(store_dsn, home, body)


def test_every_table_with_an_id_column_is_covered(store_dsn: str, tmp_path: Path) -> None:
    """A table that can hold an ID of a task is either filled by `store_task` (and so proven wiped) or named here as
    holding no task's data; a new table fails this test until it is one of them."""

    async def body(rig: Rig) -> None:
        async with rig.pool.connection() as conn:
            tables = await wipe.columns(conn)
        with_ids = {table for table, cols in tables.items() if wipe._id_columns(cols)}
        assert with_ids - set(wipe.SKIPPED_TABLES) == (set(COVERED) | set(NOT_PER_TASK)) - set(wipe.SKIPPED_TABLES)
        assert {"outbox_held", "task_wipe"} <= with_ids & set(wipe.SKIPPED_TABLES)
        # every covered table is deleted by an owner column (`mac_erase` keeps its box and loses its link instead)
        assert [table for table in COVERED if not wipe.owner_columns(tables[table])] == ["mac_erase"]

    run(store_dsn, tmp_path / "home", body)


# -- preconditions -----------------------------------------------------------------------------------------------------

LIVE: dict[str, str] = {
    "session": "UPDATE runner.session SET state = 'working' WHERE id = %(main)s",
    "workvm": "UPDATE runner.workvm SET state = 'running' WHERE task_id = %(task)s",
    "vm": "UPDATE runner.vm SET state = 'running' WHERE dedicated_task_id = %(task)s",
    "browser": "UPDATE runner.browser_session SET state = 'open', closed_at = NULL, close_reason = NULL"
    " WHERE task_id = %(task)s",
    "test_run": "UPDATE runner.test_run SET state = 'running' WHERE task_id = %(task)s",
    # the erase after the release failed: its source never confirmed it
    "mac": "UPDATE runner.mac_erase SET outcome = 'failed', confirmed_at = NULL WHERE box_id = 'mb-00000101'",
    "operation": "UPDATE runner.operation SET state = 'executing' WHERE id = %(op_main)s",
    # of a session that never was the main orchestrator: a request of one that was is never taken and holds nothing
    "checkpoint": "WITH unmarked AS (DELETE FROM runner.orchestrator_session WHERE session_id = %(main)s),"
    " unregistered AS (DELETE FROM runner.orchestrator WHERE session_id = %(main)s)"
    " UPDATE runner.context_session SET due_at = now() WHERE session_id = %(main)s",
    "upload": "UPDATE runner.context_object SET state = 'sealed' WHERE object_id = %(checkpoint)s",
    "usage": "INSERT INTO runner.usage_pending (session_id, item, first_wall) VALUES (%(child)s, '{}', 1)",
    "runtime": "INSERT INTO runner.billing_item (body) VALUES (jsonb_build_object('session_id', %(child)s::text))",
    # an outbox item of the task held for a newer key epoch (its body is sealed with the task's key); the other half of
    # the gate, an item the hub has not acknowledged, holds the first attempt of the proof test of the local copies
    "outbox": "INSERT INTO runner.outbox_held (scope, scope_id, item_kind, event_id, body_ct, created_at, task_tag)"
    f" VALUES ('wg', %(wg)s, 'event', %(read)s, '\\x00'::bytea, now(), {wipe._TAG})",
    "pr_link": "UPDATE runner.context_pr_link SET state = 'pending' WHERE operation_id = %(op_pull)s",
    "pr_involvement": "UPDATE runner.context_pr_involvement SET state = 'pending' WHERE operation_id = %(op_pull)s",
    # an auto-merge outcome the hub has not taken yet (ADR-695 section 10)
    "auto_merge": "UPDATE runner.auto_merge_attempt SET reported_at = NULL WHERE task_id = %(task)s",
}


def test_every_precondition_is_tested() -> None:
    assert [name for name, _ in wipe.GATES] == list(LIVE)


@pytest.mark.parametrize("gate", list(LIVE))
def test_a_wipe_waits_while_a_precondition_holds_and_fails_loudly_after_the_hold(
    store_dsn: str, tmp_path: Path, gate: str
) -> None:
    home = tmp_path / "home"
    ids = TaskIds()

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        async with rig.pool.connection() as conn, conn.transaction():
            await conn.execute(LIVE[gate], vars(ids))
        await wiper(rig).note([ids.task], [])
        row = await rig.row(ids.task)
        assert await wiper(rig).attempt(row, frozenset()) == "waiting"
        waiting = await rig.row(ids.task)
        assert (waiting.state, waiting.reason, waiting.attempts) == ("waiting", gate, 0)
        assert waiting.next_at == rig.now() + timedelta(seconds=wipe.WAIT_S)
        assert await wiper(rig).attempt(waiting, frozenset()) == "waiting"  # logged once per reason
        assert rig.log.getvalue().count(f"runner.task_wipe waiting task_id={ids.task} reason={gate}\n") == 1
        assert (home / "contexts" / ids.checkpoint).is_dir()  # nothing went
        assert await rig.audits() == []
        rig.advance(wipe.HOLD_MAX_S)
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "failed"
        failed = await rig.row(ids.task)
        assert (failed.state, failed.reason, failed.attempts) == ("failed", f"held_{gate}", 1)
        [audit] = await rig.audits()
        assert (audit["result"], audit["detail"]["reason"], audit["detail"]["attempts"]) == (
            "failed",
            f"held_{gate}",
            1,
        )
        assert rig.stats.failures == 1
        assert f"runner.alert task_wipe_failed task_id={ids.task} attempts=1 reason=held_{gate}\n" in (
            rig.log.getvalue()
        )

    run(store_dsn, home, body)


def test_only_an_auto_merge_attempt_of_the_task_the_hub_has_not_taken_holds_the_wipe(
    store_dsn: str, tmp_path: Path
) -> None:
    """Gate `auto_merge` (ADR-695 section 10): an attempt of the task without an outcome yet (its daemon stopped during
    the merge call) holds the wipe like one whose outcome is not reported; an unreported attempt of another task and a
    reported one of the task hold nothing, and once the hub took the outcome the wipe ends with the row gone."""
    home = tmp_path / "home"
    ids = TaskIds()
    other, unsettled = uuid7(), uuid7()

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        insert = "INSERT INTO runner.auto_merge_attempt (id, task_id, wg_id, epoch, tag) VALUES (%s, %s, %s, 1, %s)"
        async with rig.pool.connection() as conn, conn.transaction():
            await conn.execute(insert, (uuid7(), other, ids.wg, "o"))
        async with rig.pool.connection() as conn:
            assert await wiper(rig).gate(conn, ids.task) is None
        async with rig.pool.connection() as conn, conn.transaction():
            await conn.execute(insert, (unsettled, ids.task, ids.wg, "t"))
        await wiper(rig).note([ids.task], [])
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "waiting"
        assert (await rig.row(ids.task)).reason == "auto_merge"
        async with rig.pool.connection() as conn, conn.transaction():
            await conn.execute(
                "UPDATE runner.auto_merge_attempt SET outcome = 'merged', done_at = now(), reported_at = now()"
                " WHERE id = %s",
                (unsettled,),
            )
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "done"
        async with rig.pool.connection() as conn:
            cursor = await conn.execute("SELECT task_id::text FROM runner.auto_merge_attempt")
            assert [row[0] for row in await cursor.fetchall()] == [other]

    run(store_dsn, home, body)


def test_an_attempt_the_hub_no_longer_awaits_frees_the_wipe_also_without_an_outcome(
    store_dsn: str, tmp_path: Path
) -> None:
    """Defect 1 of Review 2 on 5c16404: a row the hub no longer awaits (its outcome taken although the report's answer
    was lost, or no link waiting for it any more) is marked reported by the watch (`automerge.SETTLE`) - also a row
    without an outcome (store migration `20261212064007_auto_merge_attempt_settled`) - and the wipe goes on."""
    home = tmp_path / "home"
    ids = TaskIds()
    attempt = uuid7()

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        insert = "INSERT INTO runner.auto_merge_attempt (id, task_id, wg_id, epoch, tag) VALUES (%s, %s, %s, 1, %s)"
        async with rig.pool.connection() as conn, conn.transaction():
            await conn.execute(insert, (attempt, ids.task, ids.wg, "t"))
        await wiper(rig).note([ids.task], [])
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "waiting"
        async with rig.pool.connection() as conn, conn.transaction():
            await conn.execute(automerge.SETTLE, ([attempt],))
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "done"
        async with rig.pool.connection() as conn:
            cursor = await conn.execute("SELECT count(*) FROM runner.auto_merge_attempt")
            assert await cursor.fetchone() == (0,)

    run(store_dsn, home, body)


def test_a_session_a_guest_still_holds_keeps_the_wipe_open_and_fails_loudly_after_the_hold(
    store_dsn: str, tmp_path: Path
) -> None:
    """A guest that cannot purge yet (a stopped VM, an older guest, unacknowledged journal records, a user not removed
    yet, no answer within the control timeout) holds the attempt
    before anything goes; held beyond `HOLD_MAX_S` it is a loud failure `held_guest`; once the guest purged (or the VM
    was deleted) the wipe ends `ok` with nothing left."""
    home = tmp_path / "home"
    ids = TaskIds()
    left = [1]

    async def purge(vms: Sequence[tuple[str, str]]) -> tuple[int, int]:
        return len(vms) - left[0], left[0]

    async def body(rig: Rig) -> None:
        rig.purge_answer = purge
        await store_task(rig, ids, home)
        await wiper(rig).note([ids.task], [])
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "waiting"
        waiting = await rig.row(ids.task)
        assert (waiting.state, waiting.reason, waiting.attempts) == ("waiting", wipe.GUEST_GATE, 0)
        assert await rig.rows("SELECT count(*) FROM runner.session WHERE task_id = %s", ids.task) == [(2,)]
        assert (home / "contexts" / ids.checkpoint).is_dir()  # nothing went
        assert await rig.audits() == []
        rig.advance(wipe.HOLD_MAX_S)
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "failed"
        failed = await rig.row(ids.task)
        assert (failed.state, failed.reason, failed.attempts) == ("failed", "held_guest", 1)
        assert [item["detail"]["reason"] for item in await rig.audits()] == ["held_guest"]
        assert f"runner.alert task_wipe_failed task_id={ids.task} attempts=1 reason=held_guest\n" in rig.log.getvalue()
        left[0] = 0
        rig.advance(wipe.RETRY_S)
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "done"
        audit = (await rig.audits())[-1]
        assert (audit["result"], audit["detail"]["guest"], audit["detail"]["guest_left"]) == ("ok", 2, 0)
        assert await rig.rows("SELECT count(*) FROM runner.session WHERE task_id = %s", ids.task) == [(0,)]

    run(store_dsn, home, body)


@pytest.mark.parametrize("kind", ["context", "log"])
def test_a_copy_the_hub_refused_holds_the_wipe_and_fails_loudly_after_the_hold(
    store_dsn: str, tmp_path: Path, kind: str
) -> None:
    """A checkpoint or log the hub refused (quota, a hub without the route) is the only copy: it holds the wipe, which
    fails loudly as `held_upload` after the hold and is retried - the copy is never deleted silently."""
    home = tmp_path / "home"
    ids = TaskIds()
    object_id = ids.checkpoint if kind == "context" else ids.log

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        await rig.execute("UPDATE runner.context_object SET state = 'refused' WHERE object_id = %s", object_id)
        await wiper(rig).note([ids.task], [])
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "waiting"
        assert (await rig.row(ids.task)).reason == "upload"
        rig.advance(wipe.HOLD_MAX_S)
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "failed"
        assert (await rig.row(ids.task)).reason == "held_upload"
        rig.advance(wipe.RETRY_S)
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "failed"  # retried, still held
        assert (await rig.row(ids.task)).attempts == 2
        assert (home / "contexts" / object_id / "0").read_bytes() == b"sealed chunk"
        assert await rig.rows("SELECT state FROM runner.context_object WHERE object_id = %s", object_id) == [
            ("refused",)
        ]
        assert rig.stats.failures == 2

    run(store_dsn, home, body)


def test_a_request_of_a_session_that_was_the_orchestrator_holds_no_wipe(store_dsn: str, tmp_path: Path) -> None:
    """Red before: a session whose takeover failed keeps the mark and has no row of an orchestrator, so nothing ever
    ended a request still due, and the wipe of its closed task waited for it for good."""
    home = tmp_path / "home"
    ids = TaskIds()

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        await rig.execute("DELETE FROM runner.orchestrator WHERE session_id = %s", ids.main)
        marked = await rig.rows("SELECT 1 FROM runner.orchestrator_session WHERE session_id = %s", ids.main)
        assert marked == [(1,)]
        await rig.execute("UPDATE runner.context_session SET due_at = now() WHERE session_id = %s", ids.main)
        await wiper(rig).note([ids.task], [])
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "done"

    run(store_dsn, home, body)


def test_a_refused_checkpoint_the_hub_holds_a_newer_one_of_goes(store_dsn: str, tmp_path: Path) -> None:
    """An older checkpoint the hub refused is not needed once the hub holds a newer one of the task: the wipe goes
    on."""
    home = tmp_path / "home"
    ids = TaskIds()
    older = uuid7()

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        await rig.execute(
            "INSERT INTO runner.context_object (object_id, task_id, session_id, org_id, wg_id, source, state, manifest,"
            " sig, bytes, created_at, kind) VALUES (%s, %s, %s, %s, %s, 'local', 'refused', '{}', 'sig', 10, %s,"
            " 'context')",
            older,
            ids.task,
            ids.main,
            ids.org,
            ids.wg,
            AT - timedelta(hours=1),
        )
        (home / "contexts" / older).mkdir(parents=True)
        await wiper(rig).note([ids.task], [])
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "done"
        assert not (home / "contexts" / older).exists()
        assert await rig.rows("SELECT count(*) FROM runner.context_object WHERE task_id = %s", ids.task) == [(0,)]

    run(store_dsn, home, body)


def test_a_task_the_desired_state_still_lists_waits(store_dsn: str, tmp_path: Path) -> None:
    home = tmp_path / "home"
    ids = TaskIds()

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        await wiper(rig).note([ids.task], [])
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset({ids.task})) == "waiting"
        assert (await rig.row(ids.task)).reason == "listed"
        assert rig.purged == []

    run(store_dsn, home, body)


# -- failure, retry, alert ---------------------------------------------------------------------------------------------


def test_a_failed_wipe_is_loud_and_retried_until_it_succeeds(store_dsn: str, tmp_path: Path) -> None:
    home = tmp_path / "home"
    ids = TaskIds()
    # a refusal the real purge raises (`taskwipe.guest`): the attempt fails
    refused = GuestRefused("control", 409, "state_conflict")
    answers: list[BaseException | None] = [refused, refused, None]

    async def purge(vms: Sequence[tuple[str, str]]) -> tuple[int, int]:
        failure = answers.pop(0)
        if failure is not None:
            raise failure
        return 1, 0

    async def body(rig: Rig) -> None:
        rig.purge_answer = purge
        await store_task(rig, ids, home)
        await wiper(rig).note([ids.task], [])
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "failed"
        first = await rig.row(ids.task)
        assert (first.state, first.reason, first.attempts) == ("failed", "guest_refused", 1)
        assert first.next_at == rig.now() + timedelta(seconds=wipe.RETRY_S)
        assert await wiper(rig).due(4) == []  # not before its time
        rig.advance(wipe.RETRY_S)
        [again] = await wiper(rig).due(4)
        assert await wiper(rig).attempt(again, frozenset()) == "failed"
        second = await rig.row(ids.task)
        assert (second.attempts, second.next_at) == (2, rig.now() + timedelta(seconds=2 * wipe.RETRY_S))
        assert [item["detail"]["reason"] for item in await rig.audits()] == ["guest_refused"]  # the same reason
        rig.advance(2 * wipe.RETRY_S)
        [last] = await wiper(rig).due(4)
        assert await wiper(rig).attempt(last, frozenset()) == "done"
        audits = await rig.audits()
        assert [(item["result"], item["detail"]["attempts"]) for item in audits] == [("failed", 1), ("ok", 3)]
        assert (audits[1]["detail"]["guest"], audits[1]["detail"]["guest_left"]) == (1, 0)
        assert rig.stats.failures == 2
        assert rig.stats.wiped == 1
        assert rig.log.getvalue().count("runner.alert task_wipe_failed") == 2
        assert await rig.rows("SELECT * FROM runner.task_wipe") == []

    run(store_dsn, home, body)


def test_a_file_that_cannot_be_removed_fails_the_attempt(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    ids = TaskIds()

    original = shutil.rmtree

    def refused(path: str) -> None:
        raise PermissionError(errno.EACCES, "denied")

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        await wiper(rig).note([ids.task], [])
        monkeypatch.setattr(shutil, "rmtree", refused)
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "failed"
        assert (await rig.row(ids.task)).reason == "eacces"
        assert await rig.rows("SELECT count(*) FROM runner.session WHERE task_id = %s", ids.task) == [(2,)]
        monkeypatch.setattr(shutil, "rmtree", original)
        rig.advance(wipe.RETRY_S)
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "done"

    run(store_dsn, home, body)


def test_files_left_after_the_removal_fail_the_attempt(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    ids = TaskIds()

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        await wiper(rig).note([ids.task], [])
        monkeypatch.setattr(wipe, "remove_files", lambda roots, found: (0, 0))
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "failed"
        assert (await rig.row(ids.task)).reason == "files_left"

    run(store_dsn, home, body)


def test_a_precondition_that_appears_during_the_attempt_deletes_nothing(store_dsn: str, tmp_path: Path) -> None:
    home = tmp_path / "home"
    ids = TaskIds()

    async def body(rig: Rig) -> None:
        async def late(vms: Sequence[tuple[str, str]]) -> tuple[int, int]:
            await rig.execute("UPDATE runner.operation SET state = 'received' WHERE id = %s", ids.op_main)
            return 0, 0

        rig.purge_answer = late
        await store_task(rig, ids, home)
        await wiper(rig).note([ids.task], [])
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "waiting"
        assert (await rig.row(ids.task)).reason == "operation"
        assert await rig.rows("SELECT count(*) FROM runner.operation WHERE task_id = %s", ids.task) == [(3,)]

    run(store_dsn, home, body)


def test_a_task_reopened_during_the_attempt_keeps_its_rows(store_dsn: str, tmp_path: Path) -> None:
    home = tmp_path / "home"
    ids = TaskIds()

    async def body(rig: Rig) -> None:
        async def reopened(vms: Sequence[tuple[str, str]]) -> tuple[int, int]:
            await wiper(rig).note([], [ids.task])
            return 0, 0

        rig.purge_answer = reopened
        await store_task(rig, ids, home)
        await wiper(rig).note([ids.task], [])
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "reopened"
        assert await rig.rows("SELECT count(*) FROM runner.session WHERE task_id = %s", ids.task) == [(2,)]
        assert rig.stats.failures == 0
        assert f"runner.task_wipe reopened task_id={ids.task}\n" in rig.log.getvalue()

    run(store_dsn, home, body)


def test_note_records_each_closed_task_once(store_dsn: str, tmp_path: Path) -> None:
    ids = TaskIds()

    async def body(rig: Rig) -> None:
        await wiper(rig).note([ids.task], [])
        rig.advance(60)
        await wiper(rig).note([ids.task], [ids.child])  # a task the device never recorded: nothing to drop
        row = await rig.row(ids.task)
        assert row.closed_at == datetime.fromtimestamp(WALL, UTC)
        assert rig.log.getvalue().count("runner.task_wipe noted") == 1
        assert "reopened" not in rig.log.getvalue()

    run(store_dsn, tmp_path / "home", body)


def test_an_unexpected_failure_is_named_by_a_closed_code(store_dsn: str, tmp_path: Path) -> None:
    ids = TaskIds()

    async def body(rig: Rig) -> None:
        async def broken(vms: Sequence[tuple[str, str]]) -> tuple[int, int]:
            raise ValueError("no code")

        rig.purge_answer = broken
        await wiper(rig).note([ids.task], [])
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "failed"
        assert (await rig.row(ids.task)).reason == "error"

    run(store_dsn, tmp_path / "home", body)


def test_codes_of_failures() -> None:
    assert wipe.code_of(wipe.WipeFailed("files_left")) == "files_left"
    assert wipe.code_of(RunnerError("store_unavailable")) == "store_unavailable"
    assert wipe.code_of(OSError(errno.ENOSPC, "full")) == "enospc"
    assert wipe.code_of(OSError("no number")) == "error"
    assert wipe.code_of(KeyError("x")) == "error"
    assert [wipe.retry_delay(n) for n in (0, 1, 2, 3, 20)] == [30.0, 30.0, 60.0, 120.0, wipe.RETRY_MAX_S]


def test_the_ids_of_a_task_unite() -> None:
    first = Ids(task="t", sessions=frozenset({"s1"}), vms=(("s1", "vm-1"),))
    second = Ids(
        task="t",
        operations=frozenset({"o1"}),
        objects=frozenset({"c1"}),
        events=frozenset({"e1"}),
        vms=(("s1", "vm-1"), ("s2", "vm-1")),
    )
    both = first.union(second)
    assert both.all == frozenset({"t", "s1", "o1", "c1", "e1"})
    assert both.vms == (("s1", "vm-1"), ("s2", "vm-1"))


def test_the_files_of_missing_roots_are_none(tmp_path: Path) -> None:
    ids = frozenset({uuid7()})
    assert wipe.remove_files([tmp_path / "absent"], ids) == (0, 0)
    assert wipe.files_naming([tmp_path / "absent"], ids) == []


def test_the_stats_live_on_the_context() -> None:
    context = type("Context", (), {})()
    found = wipe.stats(context)
    found.failures += 3
    assert wipe.stats(context) is found
    assert wipe.failures_total(context, 0) == 3


def test_rows_naming_counts_the_rows_of_each_table(store_dsn: str, tmp_path: Path) -> None:
    home = tmp_path / "home"
    ids = TaskIds()

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        async with rig.pool.connection() as conn:
            found = await wipe.rows_naming(conn, [ids.task])
            assert found["session"] == 2
            assert await wipe.rows_naming(conn, [uuid7()]) == {}

    run(store_dsn, home, body)


# -- tasks learned from the hub ----------------------------------------------------------------------------------------


async def held_task(rig: Rig, *, object_only: bool = False) -> str:
    """A task this device holds an ended session (or only a checkpoint) of, recorded for no wipe."""
    task = uuid7()
    if object_only:
        await rig.execute(
            "INSERT INTO runner.context_object (object_id, task_id, session_id, org_id, wg_id, source, state, manifest,"
            " sig, bytes, created_at) VALUES (%s, %s, %s, %s, %s, 'fetched', 'committed', '{}', 's', 1, %s)",
            uuid7(),
            task,
            uuid7(),
            uuid7(),
            uuid7(),
            AT,
        )
    else:
        await rig.execute(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, state) VALUES (%s, %s, %s, %s, 'stopped')",
            uuid7(),
            task,
            uuid7(),
            uuid7(),
        )
    return task


def test_the_sweep_learns_closed_and_unreadable_tasks_without_a_listed_session(store_dsn: str, tmp_path: Path) -> None:
    """A task whose sessions all ended before its close, a task of a workgroup the device was unassigned from (the hub
    answers `404`, `gone`), a task closed before this change (rows from before, no record) and a task known only by
    a checkpoint: each is recorded; an open task, one the hub cannot tell about, a listed one and one recorded
    already are not."""

    async def body(rig: Rig) -> None:
        ended, unassigned, older, other_open, still_open, unknown, listed = [await held_task(rig) for _ in range(7)]
        checkpoint_only = await held_task(rig, object_only=True)
        recorded = await held_task(rig)
        await wiper(rig).note([recorded], [])
        answers = {
            ended: "closed",
            unassigned: "gone",
            older: "closed",
            other_open: "open",
            checkpoint_only: "closed",
            still_open: "open",
            unknown: None,
        }
        asked: list[str] = []

        async def ask(task_id: str) -> str | None:
            asked.append(task_id)
            return answers[task_id]

        found = await wiper(rig).sweep(frozenset({listed}), ask)
        assert sorted(found) == sorted([ended, unassigned, older, checkpoint_only])
        assert sorted(asked) == sorted(answers)  # neither the listed nor the recorded task is asked about
        rows = await rig.rows("SELECT task_id::text, learned FROM runner.task_wipe")
        assert sorted(rows) == sorted(
            [
                (recorded, "closed"),
                (ended, "closed"),
                (unassigned, "gone"),
                (older, "closed"),
                (checkpoint_only, "closed"),
            ]
        )
        assert f"runner.task_wipe learned task_id={unassigned} state=gone\n" in rig.log.getvalue()
        assert await wiper(rig).sweep(frozenset(), ask) == []  # not again before SWEEP_S
        assert len(asked) == len(answers)

    run(store_dsn, tmp_path / "home", body)


def test_the_sweep_asks_in_batches_and_goes_on_after_the_last_one(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wipe, "SWEEP_BATCH", 2)

    async def body(rig: Rig) -> None:
        tasks = sorted([await held_task(rig) for _ in range(3)])
        asked: list[str] = []

        async def ask(task_id: str) -> str | None:
            asked.append(task_id)
            return "open"

        assert await wiper(rig).sweep(frozenset(), ask) == []
        assert asked == tasks[:2]
        assert wiper(rig).cursor == tasks[1]
        rig.advance(wipe.SWEEP_S)
        await wiper(rig).sweep(frozenset(), ask)
        assert asked == tasks  # the rest, then from the start again
        assert wiper(rig).cursor == ""
        rig.advance(wipe.SWEEP_S)
        await wiper(rig).sweep(frozenset(), ask)
        assert asked == [*tasks, *tasks[:2]]

    run(store_dsn, tmp_path / "home", body)


async def read_only_task(rig: Rig, *, chat: bool = True) -> str:
    """A task that never ran on this device: only its chat (`read_event`) and its title and agent name
    (`profile_event`) reached it through the inbox; `chat=False`: its title only."""
    task, org, wg = uuid7(), uuid7(), uuid7()
    if chat:
        await rig.execute(
            "INSERT INTO runner.read_event (event_id, kind, org_id, scope, scope_id, scope_seq, task_id, author_id, ts,"
            " received_at, author_sig, sealed) VALUES (%s, 'prompt', %s, 'wg', %s, 1, %s, %s, 't', 't', 'sig', '{}')",
            uuid7(),
            org,
            wg,
            task,
            uuid7(),
        )
        await rig.execute(
            "INSERT INTO runner.profile_event (kind, org_id, object_id, event_id, ts, author_sig, sealed, scope_id,"
            " scope_seq) VALUES ('task.agent_name', %s, %s, %s, 't', 'sig', '{}', %s, 2)",
            org,
            task,
            uuid7(),
            wg,
        )
    await rig.execute(
        "INSERT INTO runner.profile_event (kind, org_id, object_id, event_id, ts, author_sig, sealed, scope_id)"
        " VALUES ('task.meta', %s, %s, %s, 't', 'sig', '{}', %s)",
        org,
        task,
        uuid7(),
        wg,
    )
    return task


def test_the_sweep_wipes_the_chat_and_title_of_a_closed_task_that_never_ran_here(
    store_dsn: str, tmp_path: Path
) -> None:
    """A device keeps the chat, whiteboard, title and agent name of every task of the workgroups it serves (the inbox),
    also of tasks that never ran on it: one sweep learns such a closed task and its wipe removes them; an open task's
    rows stay, and a member's profile (`profile_event` of another kind) is never asked about."""

    async def body(rig: Rig) -> None:
        closed = await read_only_task(rig)
        title_only = await read_only_task(rig, chat=False)
        still_open = await read_only_task(rig)
        member = uuid7()
        await rig.execute(
            "INSERT INTO runner.profile_event (kind, org_id, object_id, event_id, ts, author_sig, sealed, scope_id)"
            " VALUES ('member.profile', %s, %s, %s, 't', 'sig', '{}', %s)",
            uuid7(),
            member,
            uuid7(),
            uuid7(),
        )
        asked: list[str] = []

        async def ask(task_id: str) -> str | None:
            asked.append(task_id)
            return "open" if task_id == still_open else "closed"

        assert sorted(await wiper(rig).sweep(frozenset(), ask)) == sorted([closed, title_only])
        assert sorted(asked) == sorted([closed, title_only, still_open])  # never the member
        for row in await wiper(rig).due(4):
            assert await wiper(rig).attempt(row, frozenset()) == "done"
        held = "SELECT count(*) FROM runner.read_event WHERE task_id = %s"
        profiles = "SELECT count(*) FROM runner.profile_event WHERE object_id = %s"
        for task in (closed, title_only):
            assert await rig.rows(held, task) == [(0,)]
            assert await rig.rows(profiles, task) == [(0,)]
        assert await rig.rows(held, still_open) == [(1,)]
        assert await rig.rows(profiles, still_open) == [(2,)]
        assert await rig.rows(profiles, member) == [(1,)]
        assert len(await rig.rows("SELECT * FROM runner.read_refetch")) == 2  # both are read from the hub again
        assert len(await rig.audits()) == 2
        # the open task is asked again in a later round, never twice in one
        rig.advance(wipe.SWEEP_S)
        assert await wiper(rig).sweep(frozenset(), ask) == []
        assert asked.count(still_open) == 2

    run(store_dsn, tmp_path / "home", body)


def test_the_sweep_wipes_the_attempt_of_an_unopened_link_of_a_task_the_device_holds_nothing_else_of(
    store_dsn: str, tmp_path: Path
) -> None:
    """Defect 1 of Review 2 on 0bd038a: the watch records the attempt of a link it cannot open under the link's task
    (`automerge.UNBEGUN`), also when the device holds nothing else of that task (its wipe ran before). The sweep finds
    the task by that row (`HELD`), reported or not; the gate `auto_merge` holds its wipe while the row is not reported,
    and once the hub answered it no longer awaits the attempt (`automerge.SETTLE`) the wipe removes it. Another task's
    row stays."""

    async def body(rig: Rig) -> None:
        task, reported, other, attempt, taken = uuid7(), uuid7(), uuid7(), uuid7(), uuid7()
        for ident, owner in ((attempt, task), (taken, reported), (uuid7(), other)):
            await rig.execute(automerge.UNBEGUN, ident, owner, uuid7(), 1, "t" * 43)
        await rig.execute(automerge.ACKNOWLEDGE, [taken])  # the hub took its outcome before the sweep
        asked: list[str] = []

        async def ask(task_id: str) -> str | None:
            asked.append(task_id)
            return "open" if task_id == other else "closed"

        assert sorted(await wiper(rig).sweep(frozenset(), ask)) == sorted([task, reported])
        assert sorted(asked) == sorted([task, reported, other])
        assert await wiper(rig).attempt(await rig.row(task), frozenset()) == "waiting"
        assert (await rig.row(task)).reason == "auto_merge"
        assert await wiper(rig).attempt(await rig.row(reported), frozenset()) == "done"
        await rig.execute(automerge.SETTLE, [attempt])
        assert await wiper(rig).attempt(await rig.row(task), frozenset()) == "done"
        assert await rig.rows("SELECT task_id::text FROM runner.auto_merge_attempt") == [(other,)]
        assert len(await rig.audits()) == 2

    run(store_dsn, tmp_path / "home", body)


async def placed_run(rig: Rig, task: str) -> str:
    """What a device keeps of a test run the hub placed on it for a session of another device (ADR-1776,
    `runplace.target`): the run VM's row with the task and the session (`WorkVms.obtain`, deleted with the run), the
    task's key (the run's scratch is sealed with it) and the result sealed to the source, not taken yet
    (`runner.placed_result`); no session, operation or test run of the task. Returns the run's session."""
    session = uuid7()
    await rig.execute(
        "INSERT INTO runner.workvm (id, lima_name, slot, scope, task_id, session_id, requested_by, org_id, wg_id,"
        " size, cpus, memory_mib, disk_gib, image, state, created_at, last_used_at, deleted_at, delete_reason)"
        " VALUES (%s, %s, 7, 'run', %s, %s, %s, %s, %s, 'standard', 4, 8192, 50, 'img', 'deleted', %s, %s, %s,"
        " 'run_ended')",
        f"wvm-{session[-8:]}",
        f"lima-{session}",
        task,
        session,
        session,
        uuid7(),
        uuid7(),
        AT,
        AT,
        AT,
    )
    assert taskkeys.current().key(task, create=True) is not None
    await rig.execute(
        "INSERT INTO runner.placed_result (placement_id, operation_id, session_id, source, sealed, sig, outcome,"
        " kept_at) VALUES (%s, %s, %s, %s, %s, %s, 'passed', %s)",
        uuid7(),
        uuid7(),
        session,
        uuid7(),
        b"\x00" * 48,
        "s" * 86,
        AT,
    )
    return session


def test_the_wipe_removes_the_result_of_a_run_placed_here_for_a_session_of_another_device(
    store_dsn: str, tmp_path: Path
) -> None:
    """A device a run was placed on holds no session row of the run's task (`placed_run`): the sweep learns the closed
    task by its key (`Wiper.sweep`), `collect` finds the run's session by the run VM's row, and the wipe removes the
    kept result with it, also one its source has not taken yet; the result of an open task's run stays."""

    async def body(rig: Rig) -> None:
        closed, still_open = uuid7(), uuid7()
        await placed_run(rig, closed)
        kept = await placed_run(rig, still_open)

        async def ask(task_id: str) -> str | None:
            return "closed" if task_id == closed else "open"

        assert await wiper(rig).sweep(frozenset(), ask) == [closed]
        assert await wiper(rig).attempt(await rig.row(closed), frozenset()) == "done"
        assert await rig.rows("SELECT session_id::text FROM runner.placed_result") == [(kept,)]
        assert await rig.rows("SELECT task_id::text FROM runner.workvm") == [(still_open,)]
        assert taskkeys.current().key(closed, create=False) is None

    run(store_dsn, tmp_path / "home", body)


def test_the_wipe_removes_the_result_text_of_a_child_placed_here_for_a_parent_of_another_device(
    store_dsn: str, tmp_path: Path
) -> None:
    """Review 1 of #5819: on the device of a child whose parent runs elsewhere the instruction's operation has no row,
    and the child's session alone says whose the instruction is (`wipe.TABLE_OWNERS`). The wipe deletes the row with its
    sealed result text; that of an open task's child stays."""

    async def body(rig: Rig) -> None:
        closed, still_open = uuid7(), uuid7()
        for task in (closed, still_open):
            child, operation = uuid7(), uuid7()
            await rig.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, parent_id)"
                " VALUES (%s, %s, %s, %s, 'stopped', 1, %s)",
                *(child, task, uuid7(), uuid7(), uuid7()),
            )
            await rig.execute(
                "INSERT INTO runner.subagent_instruction (operation_id, child_session_id, parent_session_id,"
                " created_at) VALUES (%s, %s, %s, %s)",
                *(operation, child, uuid7(), AT),
            )
            async with rig.pool.connection() as conn, conn.transaction():
                await subagent_results.keep(conn, task, operation, "the result")
            if task == still_open:
                kept = operation
        await wiper(rig).note([closed], [])
        assert await wiper(rig).attempt(await rig.row(closed), frozenset()) == "done"
        left = await rig.rows("SELECT operation_id::text, final_text IS NOT NULL FROM runner.subagent_instruction")
        assert left == [(kept, True)]

    run(store_dsn, tmp_path / "home", body)


def test_an_unreported_attempt_of_a_task_learned_gone_holds_no_wipe(store_dsn: str, tmp_path: Path) -> None:
    """Finding of Review 1 on 54e161e: the hub never ends an attempt of a task the device may no longer read (it
    assigns links only in workgroups the device serves), so the gate `auto_merge` does not hold a task learned `gone`:
    its unreported row goes with the wipe. The same row of a task learned `closed` still waits on `auto_merge`."""

    async def body(rig: Rig) -> None:
        gone, closed, attempt, held = uuid7(), uuid7(), uuid7(), uuid7()
        for ident, owner in ((attempt, gone), (held, closed)):
            await rig.execute(automerge.UNBEGUN, ident, owner, uuid7(), 1, "t" * 43)
        await wiper(rig).note([gone], [], learned="gone")
        await wiper(rig).note([closed], [])
        assert await wiper(rig).attempt(await rig.row(closed), frozenset()) == "waiting"
        assert (await rig.row(closed)).reason == "auto_merge"
        assert await wiper(rig).attempt(await rig.row(gone), frozenset()) == "done"
        assert await rig.rows("SELECT id::text, reported_at FROM runner.auto_merge_attempt") == [(held, None)]
        [audit] = await rig.audits()
        assert (audit["result"], audit["target_id"], "task_id" in audit) == ("ok", gone, False)

    run(store_dsn, tmp_path / "home", body)


def test_a_checkpoint_that_holds_the_blob_store_holds_the_wipe(store_dsn: str, tmp_path: Path) -> None:
    """A checkpoint or restore holds the blob store's shared lock: the wipe removes no blob under it and waits."""
    home = tmp_path / "home"
    ids = TaskIds()

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        await wiper(rig).note([ids.task], [])
        with (home / "contexts" / "blobs" / ".lock").open("a+b") as held:
            fcntl.flock(held, fcntl.LOCK_SH)
            assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "waiting"
        assert (await rig.row(ids.task)).reason == wipe.BLOB_GATE
        assert blob_path(home, own_blob(ids)).is_file()
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "done"
        assert not blob_path(home, own_blob(ids)).exists()

    run(store_dsn, home, body)


def test_without_a_blob_store_no_blob_is_removed(store_dsn: str, tmp_path: Path) -> None:
    """No blob store when the wipe looks: a blob a checkpoint stores meanwhile is never removed."""
    home = tmp_path / "home"
    ids = TaskIds()

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        shutil.rmtree(home / "contexts" / "blobs")
        await wiper(rig).note([ids.task], [])
        assert await wiper(rig).attempt(await rig.row(ids.task), frozenset()) == "done"
        assert await rig.rows("SELECT count(*) FROM runner.context_blob_use") == [(0,)]

    run(store_dsn, home, body)


def test_the_wipe_waits_for_an_inbox_that_keeps_an_event_of_the_task(store_dsn: str, tmp_path: Path) -> None:
    """The inbox keeps a task's event under the task's lock (`taskseal.lock`); the wipe marks, deletes and destroys the
    key under it, so no event is sealed with the destroyed key and left above the mark."""
    home = tmp_path / "home"
    ids = TaskIds()

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        key = taskkeys.current().path(ids.task)
        assert taskkeys.current().key(ids.task, create=True) is not None
        await wiper(rig).note([ids.task], [])
        row = await rig.row(ids.task)
        async with rig.pool.connection() as conn, conn.transaction():
            await taskseal.lock(conn, ids.task)  # an inbox transaction keeps an event of the task
            attempt = asyncio.ensure_future(wiper(rig).attempt(row, frozenset()))
            await asyncio.sleep(1)
            assert not attempt.done()
            assert key.is_file()  # the wipe waits before its mark; the key is still there
        assert await attempt == "done"
        assert not key.exists()

    run(store_dsn, home, body)


def test_an_event_committed_between_the_mark_and_the_delete_stays(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read or profile event of the task committed after the mark read its scope's cursor but before the deletion
    lies beyond the mark's `upto_seq`: a later read would not ask the hub for it, so it stays for a later round; the
    events up to the mark and a title without a position go."""

    async def body(rig: Rig) -> None:
        task = await read_only_task(rig)
        [(wg, org)] = await rig.rows(
            "SELECT scope_id::text, org_id::text FROM runner.read_event WHERE task_id = %s", task
        )
        late = uuid7()
        mark = refetch.mark

        async def marked_then_late(conn: Any, task_id: str) -> int:
            found = await mark(conn, task_id)
            await rig.execute(
                "INSERT INTO runner.read_event (event_id, kind, org_id, scope, scope_id, scope_seq, task_id, author_id,"
                " ts, received_at, author_sig, sealed) VALUES (%s, 'prompt', %s, 'wg', %s, 5, %s, %s, 't', 't', 'sig',"
                " '{}')",
                late,
                org,
                wg,
                task,
                uuid7(),
            )
            await rig.execute(
                "UPDATE runner.profile_event SET scope_seq = 6 WHERE object_id = %s AND kind = 'task.agent_name'", task
            )
            return found

        monkeypatch.setattr(refetch, "mark", marked_then_late)
        await wiper(rig).note([task], [])
        assert await wiper(rig).attempt(await rig.row(task), frozenset()) == "done"
        assert await rig.rows("SELECT upto_seq FROM runner.read_refetch WHERE task_tag = %s", refetch.tag(task)) == [
            (2,)
        ]
        assert await rig.rows("SELECT event_id::text FROM runner.read_event WHERE task_id = %s", task) == [(late,)]
        assert await rig.rows("SELECT kind, scope_seq FROM runner.profile_event WHERE object_id = %s", task) == [
            ("task.agent_name", 6)
        ]

    run(store_dsn, tmp_path / "home", body)


def test_the_audit_of_a_gone_task_names_it_only_as_its_target(store_dsn: str, tmp_path: Path) -> None:
    """The hub refuses an audit item whose `task_id` the device may not read (`handlers_audit._scope`): the audits of a
    task learned `gone` - its wipe and a failed attempt - carry no `task_id`, so the hub keeps them as rows of the
    device with the target `task:<id>`; those of a closed task name it as their task."""
    home = tmp_path / "home"
    ids = TaskIds()
    detail = {"rows": 0, "entries": 0, "bytes": 0, "guest": 0, "guest_left": 0, "attempts": 1, "reason": None}
    assert wipe.audit_body(ids.task, "ok", detail, learned="closed") == {
        "action": wipe.ACTION,
        "result": "ok",
        "task_id": ids.task,
        "target_kind": "task",
        "target_id": ids.task,
        "detail": detail,
    }
    assert wipe.audit_body(ids.task, "ok", detail, learned="gone") == {
        "action": wipe.ACTION,
        "result": "ok",
        "target_kind": "task",
        "target_id": ids.task,
        "detail": detail,
    }
    answers: list[BaseException | None] = [GuestRefused("control", 409, "state_conflict"), None]

    async def purge(vms: Sequence[tuple[str, str]]) -> tuple[int, int]:
        failure = answers.pop(0)
        if failure is not None:
            raise failure
        return len(vms), 0

    async def gone(task_id: str) -> str | None:
        return "gone"

    async def body(rig: Rig) -> None:
        rig.purge_answer = purge
        await store_task(rig, ids, home)
        assert await wiper(rig).sweep(frozenset(), gone) == [ids.task]
        [row] = await wiper(rig).due(4)
        assert row.learned == "gone"
        assert await wiper(rig).attempt(row, frozenset()) == "failed"
        rig.advance(wipe.RETRY_S)
        [again] = await wiper(rig).due(4)
        assert await wiper(rig).attempt(again, frozenset()) == "done"
        audits = await rig.audits()
        assert [(item["result"], "task_id" in item, item["target_id"]) for item in audits] == [
            ("failed", False, ids.task),
            ("ok", False, ids.task),
        ]
        assert await rig.rows("SELECT count(*) FROM runner.session WHERE task_id = %s", ids.task) == [(0,)]

    run(store_dsn, home, body)


def test_what_the_merge_gate_reads_of_a_wiped_task_stays_as_references(store_dsn: str, tmp_path: Path) -> None:
    """ADR-776 section 4, ADR-094 section 5: the wipe of a closed reviewing task keeps what the workgroup's merge gate
    compares - a verdict's repository, number, head, outcome and profile, a commit's SHA, the session as a tag - so its
    rejection still blocks the head and its committers are still kept apart; no ID of the task stays."""
    home = tmp_path / "home"
    ids = TaskIds()
    verdict, commit = uuid7(), uuid7()

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        await rig.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, result)"
            " VALUES (%s, %s, %s, %s, 'review.verdict', 'succeeded', %s, %s),"
            " (%s, %s, %s, %s, 'github.commit', 'succeeded', '{}', %s)",
            verdict,
            ids.main,
            ids.task,
            ids.wg,
            json.dumps({"repo": "Org/Repo", "number": 7, "head_sha": "ABC1", "outcome": "rejected"}),
            json.dumps({"profile": "review"}),
            commit,
            ids.child,
            ids.task,
            ids.wg,
            json.dumps({"commit_sha": "DEF2"}),
        )
        await wiper(rig).note([ids.task], [])
        [row] = await wiper(rig).due(4)
        assert await wiper(rig).attempt(row, frozenset()) == "done"
        assert await rig.rows("SELECT count(*) FROM runner.operation WHERE task_id = %s", ids.task) == [(0,)]
        main_tag, child_tag = gate_facts.session_tag(ids.main), gate_facts.session_tag(ids.child)
        async with rig.pool.connection() as conn:
            [kept] = await review_store.verdicts(conn, ids.wg, "org/repo", 7, kept=True)
            committers = await review_store.committers(conn, ids.wg, {"def2", "other"})
            assert await review_store.verdicts(conn, ids.wg, "org/repo", 7, task_id=ids.task, kept=True) == []
            # `github.list_reviews` names operations: a kept verdict, which has none, is not among them
            assert await review_store.verdicts(conn, ids.wg, "org/repo", 7) == []
        assert (kept.session_id, kept.head_sha, kept.outcome, kept.profile) == (main_tag, "abc1", "rejected", "review")
        assert committers == {child_tag}
        facts = criteria.Facts(head_sha="abc1", session_id=uuid7(), verdicts=(kept,), committers=frozenset(committers))
        refused = criteria.refusal(MergeCriteria(passed_verdicts=1), True, facts)
        assert refused is not None
        assert "rejected this head" in refused  # the closed task's rejection still blocks the head
        stored = json.dumps(await rig.rows("SELECT * FROM runner.merge_gate_fact"), default=str)
        for named in (ids.task, ids.main, ids.child, verdict, commit):
            assert named not in stored  # references and tags only

    run(store_dsn, home, body)


def test_a_closed_task_the_desired_state_no_longer_names_is_asked_about_before_its_audit(
    store_dsn: str, tmp_path: Path
) -> None:
    """The device may leave a closed task's workgroup before the wipe ends: a task the desired state no longer names is
    asked about again, and when the hub answers `gone` its audit names it only as the target (the hub would refuse
    `task_id`); a task still named is not asked."""
    home = tmp_path / "home"
    ids = TaskIds()
    asked: list[str] = []

    async def gone(task_id: str) -> str | None:
        asked.append(task_id)
        return "gone"

    async def unknown(task_id: str) -> str | None:
        return None

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        await wiper(rig).note([ids.task], [])
        [row] = await wiper(rig).due(4)
        assert row.learned == "closed"
        assert await wiper(rig).naming(row, frozenset({ids.task}), gone) == row  # still named: not asked
        assert await wiper(rig).naming(row, frozenset(), None) == row  # nobody to ask
        assert asked == []
        assert await wiper(rig).naming(row, frozenset(), unknown) == row  # no answer: named as before
        assert await wiper(rig).attempt(row, frozenset(), named=frozenset(), ask=gone) == "done"
        assert asked == [ids.task]
        [audit] = await rig.audits()
        assert ("task_id" in audit, audit["target_id"]) == (False, ids.task)

    run(store_dsn, home, body)


def test_the_hub_is_asked_about_a_task_only_where_its_wipe_writes_an_audit(store_dsn: str, tmp_path: Path) -> None:
    """05-runner.md section 6.8: an attempt that waits (a listed session, a guest that still holds one) asks the hub
    nothing; a failure asks only when its reason is new (only then is it audited) or it is `held_auto_merge` (below,
    `test_every_held_auto_merge_failure_asks_the_hub_again`), and an attempt that wipes asks once
    before its deleting transaction - so the questions follow the retry back-off, never `WAIT_S`. A failure audits the
    task as recorded, also when this attempt's question learned it `gone`."""
    home = tmp_path / "home"
    ids = TaskIds()
    purges: list[BaseException | tuple[int, int]] = [
        (0, 1),  # the guest still holds a session: waiting
        GuestRefused("control", 409, "state_conflict"),
        GuestRefused("control", 409, "state_conflict"),
        RuntimeError("another reason"),  # `error`, not `guest_refused`
        (1, 0),
    ]
    answers: list[str | None] = [None, "gone"]
    asked: list[str] = []

    async def purge(vms: Sequence[tuple[str, str]]) -> tuple[int, int]:
        answer = purges.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    async def ask(task_id: str) -> str | None:
        asked.append(task_id)
        return answers.pop(0)

    async def body(rig: Rig) -> None:
        rig.purge_answer = purge
        await store_task(rig, ids, home)
        await wiper(rig).note([ids.task], [])

        async def attempt(listed: frozenset[str] = frozenset()) -> str:
            [row] = await wiper(rig).due(4)
            result = await wiper(rig).attempt(row, listed, named=frozenset(), ask=ask)
            rig.advance(wipe.RETRY_MAX_S)
            return result

        assert await attempt(frozenset({ids.task})) == "waiting"  # listed
        assert await attempt() == "waiting"  # held by the guest
        assert asked == []
        assert await attempt() == "failed"  # a new reason: asked (no answer), audited as before
        assert len(asked) == 1
        assert await attempt() == "failed"  # the same reason: no audit, no question
        assert len(asked) == 1
        assert await attempt() == "failed"  # a new reason again: asked, the hub answers `gone`
        assert len(asked) == 2
        assert await attempt() == "done"  # recorded `gone`: no question, audited as `gone`
        assert len(asked) == 2
        audits = await rig.audits()
        assert [(item["result"], "task_id" in item) for item in audits] == [
            ("failed", True),
            ("failed", False),
            ("ok", False),
        ]

    run(store_dsn, home, body)


def test_every_held_auto_merge_failure_asks_the_hub_again(store_dsn: str, tmp_path: Path) -> None:
    """Defect 1 of Review 2 on fa435ce: the device may leave a closed task's workgroup after the first failure
    `held_auto_merge`, and the hub then never ends the attempt. So every failure `held_auto_merge` of a task learned
    `closed` asks the hub again, also with the same reason (no new audit): the first finds no answer, the second learns
    `gone`, and the next attempt wipes the task with its unreported row. Another task's row stays."""
    asked: list[str] = []
    answers: list[str | None] = [None, "gone"]

    async def ask(task_id: str) -> str | None:
        asked.append(task_id)
        return answers.pop(0)

    async def body(rig: Rig) -> None:
        task, other = uuid7(), uuid7()
        for owner in (task, other):
            await rig.execute(automerge.UNBEGUN, uuid7(), owner, uuid7(), 1, "t" * 43)
        await wiper(rig).note([task], [])
        rig.advance(wipe.HOLD_MAX_S)

        async def attempt() -> str:
            result = await wiper(rig).attempt(await rig.row(task), frozenset(), named=frozenset(), ask=ask)
            rig.advance(wipe.RETRY_MAX_S)
            return result

        assert await attempt() == "failed"  # a new reason: asked, no answer
        assert (asked, (await rig.row(task)).learned) == ([task], "closed")
        assert await attempt() == "failed"  # the same reason, asked again: the hub answers `gone`
        row = await rig.row(task)
        assert (asked, row.learned, row.reason, row.attempts) == ([task, task], "gone", "held_auto_merge", 2)
        assert await attempt() == "done"  # recorded `gone`: the gate lets it through, no question
        assert len(asked) == 2
        assert await rig.rows("SELECT task_id::text FROM runner.auto_merge_attempt") == [(other,)]
        audits = await rig.audits()
        assert [(item["result"], "task_id" in item) for item in audits] == [("failed", True), ("ok", False)]

    run(store_dsn, tmp_path / "home", body)


@pytest.mark.parametrize("gate", ["listed", wipe.GUEST_GATE, *(name for name in LIVE if name != "auto_merge")])
def test_a_repeated_failure_of_another_gate_asks_the_hub_nothing(store_dsn: str, tmp_path: Path, gate: str) -> None:
    """Only `held_auto_merge` asks the hub on every failure: a repeated failure of any other gate (same reason, no new
    audit) of a task learned `closed` asks nothing and writes no audit."""
    home = tmp_path / "home"
    ids = TaskIds()
    asked: list[str] = []

    async def ask(task_id: str) -> str | None:
        asked.append(task_id)
        return None

    async def held_by_guest(vms: Sequence[tuple[str, str]]) -> tuple[int, int]:
        return 0, 1

    async def body(rig: Rig) -> None:
        await store_task(rig, ids, home)
        if gate == wipe.GUEST_GATE:
            rig.purge_answer = held_by_guest
        elif gate in LIVE:
            async with rig.pool.connection() as conn, conn.transaction():
                await conn.execute(LIVE[gate], vars(ids))
        listed = frozenset({ids.task}) if gate == "listed" else frozenset()
        await wiper(rig).note([ids.task], [])
        rig.advance(wipe.HOLD_MAX_S)

        async def attempt() -> str:
            result = await wiper(rig).attempt(await rig.row(ids.task), listed, named=frozenset(), ask=ask)
            rig.advance(wipe.RETRY_MAX_S)
            return result

        assert await attempt() == "failed"  # a new reason: asked (no answer), audited
        assert asked == [ids.task]
        assert await attempt() == "failed"  # the same reason: no question, no audit
        assert asked == [ids.task]
        row = await rig.row(ids.task)
        assert (row.learned, row.reason, row.attempts) == ("closed", f"held_{gate}", 2)
        assert [item["detail"]["reason"] for item in await rig.audits()] == [f"held_{gate}"]

    run(store_dsn, home, body)


def test_an_attempt_asks_the_hub_at_most_once(store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An attempt that asked before its deleting transaction and is then held there by the gate `auto_merge` (an
    attempt recorded meanwhile) fails `held_auto_merge` on the answer it already has: at most one question per
    attempt."""
    asked: list[str] = []

    async def ask(task_id: str) -> str | None:
        asked.append(task_id)
        return None

    async def body(rig: Rig) -> None:
        task = uuid7()
        await wiper(rig).note([task], [])
        rig.advance(wipe.HOLD_MAX_S)
        gates = ["first", "in the transaction"]
        gate = Wiper.gate

        async def late(self: Wiper, conn: Any, task_id: str) -> str | None:
            found = await gate(self, conn, task_id)
            return "auto_merge" if gates.pop(0) == "in the transaction" else found

        monkeypatch.setattr(Wiper, "gate", late)
        assert await wiper(rig).attempt(await rig.row(task), frozenset(), named=frozenset(), ask=ask) == "failed"
        assert asked == [task]
        assert (await rig.row(task)).reason == "held_auto_merge"

    run(store_dsn, tmp_path / "home", body)
