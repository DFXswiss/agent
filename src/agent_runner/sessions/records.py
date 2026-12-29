"""Local session rows and their transitions (02-data-model.md sections 2.4.1 and 4 `session`, 03-api.md section 6.1
`session_transition`, 05-runner.md section 6).

`runner.session` holds one row per session this device was asked to run (`credential_owner` = the task owner).
Every state change goes through `advance(conn, outbox, session_id, state, ...)`, inside the caller's transaction: the
row is locked (`FOR UPDATE`), the change is checked against `allowed`, the row is updated and one outbox item
`session_transition` is written in the same transaction (05 section 2.3: local storage before the network). The
session start (step results) and the journal loop (guest `session.state` records) both use it, so a state reported
twice (for example `sandbox_ready` by the start and by the guest journal) becomes one transition, and a late report
never moves a session backwards.

Transition rules (`allowed(current, new)`; the same table as the hub's `agent_hub.sessions.derive.TRANSITIONS` and
`contracts/enums/session-states.json`, HOT-44 - `tests/platform/contracts/test_session_transitions.py` compares them
for every pair, since a transition the hub refuses leaves it with a wrong state):
- nothing leaves `stopped` or `failed`; a repeated state is no transition;
- the start states `requested` -> `vm_assigning` -> `vm_ready` -> `sandbox_ready` -> `agent_starting` ->
  `prompt_delivering` only move forward, and only while the session is still in that chain (a resumed session's
  guest reports `sandbox_ready`/`agent_starting` again; RUN-05 owns resumption);
- from `stopping` only `stopped` and `failed`;
- every other state (`working`, `idle`, `suspended`, `resuming`, `stopping`, `stopped`, `failed`) is accepted.

Lock order: in a transaction that writes its outbox items at once, `advance` takes the outbox's transaction advisory
lock (`sync.outbox.LOCK_ID`, which every outbox writer holds until its commit) **before** the row lock, so it never
waits for the lock while holding a row another writer needs. A transaction of the session area writes its items at
its end (`sync.outbox.deferred`, HOT-40) and takes the lock last, after all its row locks (`sync.outbox.order_lock`).

The transition carries the device time (`at`), the reason, and - once known - `model_access`, `model_id`, the agent
version (`program_version`: of the agent program the session runs, from the VM's golden image, ADR-021, once that
program is recorded; the transition names no `agent_kind`, so the hub
keeps its default `claude-code` - the program a session runs is the one its task is pinned to, `Desired.agent_program`,
ADR-1027, also the second or the third), `claude_session_id_present` and `vm_id` (ADR-075: the VM the session runs
on, from `vm_ready` on - the VM manager names it on the row when it chose the VM, so `vm_assigning` never carries one).
A model or version the session no longer has is reported as null to a hub that takes it (`transition_body`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from agent_runner.sync.outbox import order_lock

START_CHAIN = ("requested", "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering")
FINAL = frozenset({"stopped", "failed"})
STATES = frozenset({*START_CHAIN, "working", "idle", "suspended", "resuming", "stopping", "stopped", "failed"})
FAILURE_REASONS = frozenset(
    {
        "model_access_unavailable",
        "vm_start_failed",
        "vm_set_aside",
        "local_unreachable",
        "local_session_removed",
        "guest_unreachable",
        "sandbox_failed",
        "agent_start_failed",
        "agent_exited",
        "prompt_refused",
        "delivery_failed",
        "device_offline",
        "device_shutdown",
        "capacity_exhausted",
        "runtime_exceeded",
        "budget_exceeded",
        "credit_exhausted",
        "model_quota_exhausted",
        "oom",
        "unassigned",
        "hook_unavailable",
        "device_failed",
        "stalled",
        "device_short",
        "skills_unavailable",
        "model_not_allowed",
        "access_order_missing",
        "context_overflow",
        "model_outdated",
        "combination_unavailable",
        "runner_not_updated",
    }
)
"""Exactly `contracts/enums/session-failure-reasons.json` (`tests/platform/runner/sessions/test_journal.py`):
a reason missing here made `advance` refuse a guest's `failed` report, and the session stayed `working` (HOT-51,
incident of 2026-12-01: `hook_unavailable`)."""
_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}$")
COLUMNS = (
    "id::text AS id, task_id::text AS task_id, org_id::text AS org_id, wg_id::text AS wg_id, vm_id,"
    " parent_id::text AS parent_id, depth, state, claude_session_id, model_access, model_id,"
    " credential_owner::text AS owner_id, created_at, ready_at, ended_at, resume_reason, prompt_turn, boot_key,"
    " failure_reason, failure_detail, retry_decided"
)
TERMINAL_WAKE = "terminal_wake"
"""`resume_reason` (and the reason of the `resuming` transition) of a session woken for a person's terminal without a
prompt (KONZEPT E-56; `prompts.deliver.Deliverer.wake_session`, `subagents.turns.Turns.wake_child`): once its resumed
agent is ready it is `idle` (`sessions.journal`)."""
TELEGRAM_WAKE = "telegram_wake"
"""`resume_reason` (and the reason of the `resuming` transition) of a hosted orchestrator's main session resumed by the
Telegram bridge for a text of a linked account (ADR-706, `telegram.inbound._resume`): the text is not a prompt of the
runner's queue, so nothing sends it to the resumed agent; once that agent is ready the session is `idle`
(`sessions.journal`) and the bridge hands the text over as for any running session."""
PLATFORM_WAKE = "platform_wake"
"""`resume_reason` (and the reason of the `resuming` transition) of a session resumed by `prompts.wake.wake_vm`: for a
monitor run (`monitor.runs`, no prompt at all), a wake of a working mode (`modes.drivers`) or a wake for a subagent or
an operation it waits for (`pings.wake`) - a prompt of the platform, never one of the runner's queue. The conflict
watch, the instruction of a merge obligation (both `prompts.wake.wake_aside`), a fix order (`github.autofix`) and the
continuation after a model error (`model.retry`) resume with it as well (2026-12-26). Before it carried
no reason, so the resumed agent's ready report was no transition and the session stayed `resuming` until the hub's
watchdog failed it `stalled` 20 minutes later, although its VM ran (monitor task #1635, 2026-12-17; ADR-1495
section 7)."""
WAKE_REASONS = frozenset({TERMINAL_WAKE, TELEGRAM_WAKE, PLATFORM_WAKE})
"""The `resume_reason`s of a resume without a prompt of the runner's queue: such a session is `idle` once its resumed
agent is ready (`sessions.journal`); a platform prompt handed meanwhile then begins its turn (`idle` -> `working`)."""
AGENT_READY = "agent_ready"
"""`resume_reason` the journal notes (never the reason of a transition) when the agent of a session resumed for a prompt
is ready and that prompt is not accepted yet: the session stays `resuming` for the acceptance, and when the prompt falls
away - refused, withdrawn, routed elsewhere - `prompts.resume.Resumer.rest` makes the session `idle`."""


class Outbox(Protocol):
    async def enqueue(self, conn: AsyncConnection[Any], item_kind: str, body: Mapping[str, object]) -> int: ...


@dataclass(frozen=True)
class LocalSession:
    id: str
    task_id: str
    org_id: str
    wg_id: str
    vm_id: str | None
    parent_id: str | None
    depth: int
    state: str
    claude_session_id: str | None
    model_access: str | None
    model_id: str | None
    owner_id: str | None
    created_at: datetime
    ready_at: datetime | None
    ended_at: datetime | None
    resume_reason: str | None = None
    """Why the last resume began (migration `0075_subagent_result_message`): one of `WAKE_REASONS` or None;
    `AGENT_READY` once the agent of a resume without a reason is ready."""
    prompt_turn: int | None = None
    """A subagent's transcript turn of its last accepted prompt (`subagents.session_state`), None before."""
    boot_key: str | None = None
    """The public boot key the guest reported at the session's newest start or resume (`sessions.bootkey`, ADR-538
    section 3); None for a guest without one, whose session keeps the former path."""
    failure_reason: str | None = None
    """The failure reason of a session that ended `failed` (migration `20261215151501_subagent_retry`,
    `events.fail`), None otherwise."""
    failure_detail: str | None = None
    """For a start refused for capacity the refused resource (`details.capacity` of the failure, e.g. `disk`), None
    otherwise."""
    retry_decided: str | None = None
    """The hub's decision about a child refused for capacity, kept once first seen (`subagents.retries.keep`):
    `attempt` or `none`; None: never decided."""


def time_text(seconds: float) -> str:
    """`2026-11-21T12:00:00.000Z` (contracts `time`) of a Unix time."""
    value = datetime.fromtimestamp(seconds, UTC)
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def allowed(current: str, new: str) -> bool:
    """Whether `current` -> `new` is a transition (see the module docstring)."""
    if new not in STATES or current in FINAL or new == current:
        return False
    if new in START_CHAIN:
        return current in START_CHAIN and START_CHAIN.index(new) > START_CHAIN.index(current)
    if current == "stopping":
        return new in FINAL
    return True


async def insert(
    conn: AsyncConnection[Any],
    *,
    session_id: str,
    task_id: str,
    org_id: str,
    wg_id: str,
    parent_id: str | None,
    depth: int,
    owner_id: str,
    created_at: datetime,
) -> bool:
    """Record a session in state `requested`; False when it is already known (never replaced)."""
    cur = await conn.execute(
        "INSERT INTO runner.session (id, task_id, org_id, wg_id, parent_id, depth, state, credential_owner,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, 'requested', %s, %s) ON CONFLICT (id) DO NOTHING",
        (session_id, task_id, org_id, wg_id, parent_id, depth, owner_id, created_at),
    )
    return cur.rowcount == 1


async def get(conn: AsyncConnection[Any], session_id: str, *, lock: bool = False) -> LocalSession | None:
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(
        f"SELECT {COLUMNS} FROM runner.session WHERE id = %s" + (" FOR UPDATE" if lock else ""), (session_id,)
    )
    row = await cursor.fetchone()
    return None if row is None else LocalSession(**row)


async def listed(
    conn: AsyncConnection[Any], *, vm_id: str | None = None, task_id: str | None = None
) -> list[LocalSession]:
    """Sessions that have not ended (only those of `vm_id` or `task_id` when given), oldest first."""
    query = f"SELECT {COLUMNS} FROM runner.session WHERE state <> ALL(%s)"
    params: list[object] = [sorted(FINAL)]
    if vm_id is not None:
        query += " AND vm_id = %s"
        params.append(vm_id)
    if task_id is not None:
        query += " AND task_id = %s"
        params.append(task_id)
    cursor = conn.cursor(row_factory=dict_row)
    await cursor.execute(query + " ORDER BY created_at, id", params)
    return [LocalSession(**row) for row in await cursor.fetchall()]


async def update(conn: AsyncConnection[Any], session_id: str, **fields: object) -> None:
    """Set columns (names are keyword names chosen by the code, never input)."""
    names = sorted(fields)
    assignments = ", ".join(f"{name} = %s" for name in names)
    await conn.execute(
        f"UPDATE runner.session SET {assignments} WHERE id = %s", [*(fields[name] for name in names), session_id]
    )


async def agent_version(conn: AsyncConnection[Any], vm_id: str | None) -> str | None:
    """The Claude Code version of the golden image the session's VM was cloned from: what a checkpoint of that program
    is compared with (`contexts.restore.compatible`), never the version a session reports (`program_version`)."""
    if vm_id is None:
        return None
    cur = await conn.execute(
        "SELECT g.claude_version FROM runner.vm v JOIN runner.golden g ON g.version = v.golden_version WHERE v.id = %s",
        (vm_id,),
    )
    row = await cur.fetchone()
    version = None if row is None else str(row[0])
    return version if version is not None and _VERSION_RE.fullmatch(version) else None


async def program_version(conn: AsyncConnection[Any], session_id: str) -> tuple[bool, str | None]:
    """`(known, version)`: the version of the agent program the session runs (`runner.session.agent_program`), as the
    golden image of its VM has it. Not known while the program is not recorded yet (the model step records it) or the
    VM's golden is not there; known and None for a program whose golden names no version of it (built before its
    versions were kept, `runner.golden.program_versions`): no other program's version stands for it."""
    cur = await conn.execute(
        "SELECT CASE WHEN s.agent_program = 'claude-code' THEN g.claude_version"
        " ELSE g.program_versions ->> s.agent_program END FROM runner.session s JOIN runner.vm v ON v.id = s.vm_id"
        " JOIN runner.golden g ON g.version = v.golden_version WHERE s.id = %s AND s.agent_program IS NOT NULL",
        (session_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return False, None
    version = row[0]
    return True, version if isinstance(version, str) and _VERSION_RE.fullmatch(version) else None


async def transition_body(
    conn: AsyncConnection[Any], outbox: Outbox, session: LocalSession, state: str, reason: str | None, *, at: str
) -> dict[str, object]:
    """The `session_transition` of `session` to `state`. `agent_version` and `model_id` are left out while the runner
    does not know them (the hub keeps what it has) and null once it knows that there is none: the image names no
    version of the program, or the session runs its program's default model. Null goes only to a hub that takes it
    (`sync.runtime.SyncRuntime.transition_resets`); an older one refuses the whole transition."""
    resets = bool(getattr(outbox, "transition_resets", False))
    return await state_body(conn, session, state, reason, at=at, resets=resets)


async def state_body(
    conn: AsyncConnection[Any], session: LocalSession, state: str, reason: str | None, *, at: str, resets: bool
) -> dict[str, object]:
    """`transition_body` with `resets`: whether null is named (also `sync.resync`, which knows more of the hub)."""
    known, version = await program_version(conn, session.id)
    body: dict[str, object] = {"session_id": session.id, "state": state, "reason": reason, "at": at}
    if version is not None or (known and resets):
        body["agent_version"] = version
    if session.model_access is not None:
        body["model_access"] = session.model_access
    if session.model_id is not None or (session.model_access is not None and resets):
        body["model_id"] = session.model_id
    if session.claude_session_id is not None:
        body["claude_session_id_present"] = True
    if session.vm_id is not None:
        body["vm_id"] = session.vm_id
    return body


def check_reason(state: str, reason: str | None) -> str | None:
    """A failed session needs a reason of the closed list; other reasons are lower-case codes or None."""
    if state == "failed":
        if reason not in FAILURE_REASONS:
            raise ValueError("a failed session needs a session failure reason")
        return reason
    if reason is not None and not _REASON_RE.fullmatch(reason):
        raise ValueError("reason must be an error code")
    return reason


async def advance(
    conn: AsyncConnection[Any],
    outbox: Outbox,
    session_id: str,
    state: str,
    *,
    at: str,
    reason: str | None = None,
    now: datetime | None = None,
    fields: Mapping[str, object] | None = None,
    extra: Mapping[str, object] | None = None,
) -> LocalSession | None:
    """Move the session to `state` and write its `session_transition`; None when that is no transition.

    `fields` are further columns set together with the state (`vm_id`, `model_access`, ...); they are written even
    when the state does not change. `now` stamps `ready_at` (first `prompt_delivering`) and `ended_at`. `extra` are
    further fields of the transition body (`restored_object` of a failed start, `sessions.events.fail`).
    """
    reason = check_reason(state, reason)
    await order_lock(conn)
    session = await get(conn, session_id, lock=True)
    if session is None:
        return None
    changes: dict[str, object] = dict(fields or {})
    move = allowed(session.state, state)
    if move:
        changes["state"] = state
        stamp = now or datetime.now(UTC)
        if state == "prompt_delivering" and session.ready_at is None:
            changes["ready_at"] = stamp
        if state in FINAL:
            changes["ended_at"] = stamp
    if changes:
        await update(conn, session_id, **changes)
    if not move:
        return None
    updated = await get(conn, session_id)
    assert updated is not None
    body = await transition_body(conn, outbox, updated, state, reason, at=at)
    body.update(extra or {})
    await outbox.enqueue(conn, "session_transition", body)
    return updated


_TURN_BEGAN = (
    "INSERT INTO runner.session_turn (session_id, turn, updated_at) VALUES (%s, 1, now())"
    " ON CONFLICT (session_id) DO UPDATE SET turn = runner.session_turn.turn + 1, updated_at = now()"
)
_TURN = "SELECT turn FROM runner.session_turn WHERE session_id = %s"


async def turn_began(conn: AsyncConnection[Any], session_id: str) -> int:
    """Count one more turn the session's guest began (`runner.session_turn`, migration `20261223165530_session_turn`),
    in the caller's transaction: the journal calls it with every `prompt_accepted` it applies, whatever started the
    turn. The number of the turn that began."""
    await conn.execute(_TURN_BEGAN, (session_id,))
    return await turn_of(conn, session_id)


async def turn_of(conn: AsyncConnection[Any], session_id: str) -> int:
    """How many turns the session's guest began (`turn_began`); 0 before the first one. The number of the newest turn:
    the identity of a turn end the hub's continuation of an early stop answers (`notices.delivery`, #2310)."""
    cur = await conn.execute(_TURN, (session_id,))
    row = await cur.fetchone()
    return 0 if row is None else int(row[0])


async def known_ids(conn: AsyncConnection[Any], ids: Sequence[str]) -> set[str]:
    cur = await conn.execute("SELECT id::text FROM runner.session WHERE id = ANY(%s::uuid[])", (list(ids),))
    return {str(row[0]) for row in await cur.fetchall()}
