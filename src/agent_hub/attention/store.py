"""Storing the attention record of a task (ADR-076 sections 1 and 4; 02-data-model.md section 2.4 `task_attention`).

`refresh(connection, task_id, now, effects)` is the writer of the record in `hub.task_attention`; the only other writer
is `announce`, which raises only `updated_at` and sends the record again after a change of the task's chosen device
(`PUT /v1/tasks/{task}/placement`), so a client that shows the task beside its record refreshes both; since rule E-78
nothing of the served record depends on the chosen device. Every writer that changes an input of the
derivation calls `refresh` at the end of its transaction (`agent_hub.sessions.taskstate.refresh_task` and
`close_task`, the writers of operation states). It

1. takes the global audit lock (`agent_hub.audit.chain.AUDIT_LOCK`, re-entrant: nearly every writer holds it already
   because `append_events` and `append_audit` take it), then locks the task's attention row (`FOR UPDATE`, inserting
   it from the task row when missing) - so two refreshes of one task serialize on the row and the later one derives
   from the earlier one's committed state (READ COMMITTED). The audit lock is taken before the attention row and held
   to the commit, so a transaction never waits for the audit lock while it holds an attention row: the attention row
   adds no cycle to the existing lock order (the order of the task, session and audit locks among the other writers is
   unchanged by this area);
2. reads the inputs (`read_inputs`; the open hold of the urgency rule, `agent_hub.urgency.store.open_hold`, only while
   the switch `urgency_quota_pause` is on, ADR-1148) and derives the record (`agent_hub.attention.derive`);
3. writes only on a change; `updated_at` grows strictly per row (at least 1 µs past the stored value), so a client
   that keeps the newest record by `updated_at` never drops a later write as stale. `seq` counts the occasions: +1
   when the category changes, or the reason or ref inside `needs_decision` / `blocked`; `since` is the time the task
   entered its category (a phase change inside `working` changes neither) - inside `done` the time it entered its
   reason, so a task closed after it lay idle counts as finished when it was closed, by a person, the system or its
   agent (HOT-53, "Finished today"). A new row starts with `seq` 1 and `since` = the task's last state change;
4. records, for a change, the stream frame `attention` (the `attention_row`, for the readers of the task's workgroup)
   and, when an occasion of `needs_decision` / `blocked` starts, the signal `task.attention` (`task_id`, `org_id`,
   `wg_id`, `owner_id`, `category`, `reason`, `seq`, `task_state`; sent after the commit, the notifications area
   subscribes) - not for a row created late for an older task (`since` before `now`), which describes a known state.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.derive import (
    BLOCKING_CODES,
    DONE,
    GITHUB_WAIT,
    MODEL_RETRY,
    OCCASIONS,
    QUESTION_TYPES,
    QUOTA_CHOICE,
    QUOTA_WAIT,
    REFUSED_STATES,
    RUNNING_OPERATION_STATES,
    SUCCEEDED,
    WORKING,
    Attention,
    Inputs,
    Operation,
    derive,
    served,
    waits,
)
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.billing import credit
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.rows import as_json

Connection = psycopg.Connection[Any]
FRAME = "attention"
SIGNAL = "task.attention"
ROW_FIELDS = (
    "task_id",
    "category",
    "reason",
    "ref_kind",
    "ref_id",
    "since",
    "seq",
    "subagents_total",
    "subagents_active",
    "updated_at",
    "wait_until",
)
QUOTA_REASONS = frozenset({QUOTA_CHOICE[1], QUOTA_WAIT[1], GITHUB_WAIT[1], MODEL_RETRY[1]})
"""The reasons whose rows carry `wait_until` (ADR-081 section 5; `github_wait`, HOT-52; `model_retry`, FIX-02
amendment 2026-12-11); every other row leaves the field out."""
ROW_COLUMNS = ", ".join(f"a.{name}" for name in ROW_FIELDS) + ", a.owner_id"
"""The stored fields of the row (`ROW_FIELDS`), then what `attention_json` derives the rest from: the task's owner."""
ROW_WIDTH = len(ROW_FIELDS) + 1
"""The number of `ROW_COLUMNS`."""
_STORED = (
    "org_id, wg_id, owner_id, category, reason, ref_kind, ref_id, since, seq, subagents_total, subagents_active,"
    " wait_until"
)


@dataclass(frozen=True)
class Stored:
    """The stored record of a task (the columns `refresh` compares)."""

    org_id: UUID
    wg_id: UUID
    owner_id: UUID
    category: str
    reason: str
    ref_kind: str | None
    ref_id: UUID | None
    since: datetime
    seq: int
    subagents_total: int
    subagents_active: int
    wait_until: datetime | None = None


@dataclass(frozen=True)
class Read:
    """What `read_inputs` found: the derivation inputs, the counters and the task's last state change."""

    inputs: Inputs
    subagents_total: int
    subagents_active: int
    state_at: datetime


_INPUTS = (
    "SELECT t.state, t.state_reason, t.state_at, m.id, m.state, m.state_reason, m.wait_until, m.dfx_choice,"
    " t.model_consent, t.org_id,"
    # the end of the main session's previous turn: its newest `idle` before its newest `working` (the start of the
    # first turn when there is none); NULL while it never worked
    " CASE WHEN EXISTS (SELECT 1 FROM hub.session_transition w WHERE w.session_id = m.id AND w.state = 'working')"
    " THEN COALESCE((SELECT max(i.at) FROM hub.session_transition i WHERE i.session_id = m.id AND i.state = 'idle'"
    " AND i.seq < (SELECT max(w.seq) FROM hub.session_transition w WHERE w.session_id = m.id AND w.state = 'working')),"
    " TIMESTAMPTZ '0001-01-01 00:00:00+00') END,"
    " (SELECT max(e.received_at) FROM hub.event e WHERE e.task_id = t.id AND e.scope_id = t.wg_id"
    " AND e.kind = 'prompt'),"
    " s.main_working, s.subagent_working, s.subagents_total, s.subagents_active,"
    " EXISTS (SELECT 1 FROM hub.operation o WHERE o.task_id = t.id AND o.state = ANY(%(running)s)),"
    # an active device of the workgroup, or one given to the whole organization (KOR-41, `org_device`)
    " (EXISTS (SELECT 1 FROM hub.wg_device d JOIN hub.wg w ON w.id = d.wg_id"
    " JOIN hub.org_member p ON p.org_id = w.org_id AND p.principal_id = d.device_id AND p.removed_seq IS NULL"
    " JOIN hub.device v ON v.id = d.device_id AND v.state = 'active'"
    " WHERE d.wg_id = t.wg_id AND d.unassigned_seq IS NULL)"
    " OR EXISTS (SELECT 1 FROM hub.org_device o"
    " JOIN hub.org_member p ON p.org_id = o.org_id AND p.principal_id = o.device_id AND p.removed_seq IS NULL"
    " JOIN hub.device v ON v.id = o.device_id AND v.state = 'active'"
    " WHERE o.org_id = t.org_id AND o.unassigned_seq IS NULL)),"
    # the person a `todo` task waits for when it is not its owner (ADR-351)
    " CASE WHEN t.status = 'todo' AND t.assignee_id <> t.owner_id THEN t.assignee_id END,"
    # a pull request the task opened (a link of a session) that is neither merged nor closed (HOT-53, rule 6)
    " EXISTS (SELECT 1 FROM hub.pr_link l WHERE l.task_id = t.id AND l.session_id IS NOT NULL AND l.outcome IS NULL),"
    " s.github_wait_until, s.retry_until,"
    # rule 3a: the newest input of a person (`person_input`), the record's cut-off and the question it shows now
    " {person}, a.asked_since, a.ref_id"
    " FROM hub.task t LEFT JOIN hub.task_attention a ON a.task_id = t.id"
    " LEFT JOIN LATERAL (SELECT id, state, state_reason, wait_until, dfx_choice FROM hub.session"
    " WHERE task_id = t.id AND depth = 0"
    " ORDER BY created_at DESC, id DESC LIMIT 1) m ON TRUE"
    " CROSS JOIN LATERAL (SELECT COALESCE(bool_or(depth = 0 AND state = 'working'), false) AS main_working,"
    " COALESCE(bool_or(depth > 0 AND state = 'working'), false) AS subagent_working,"
    " count(*) FILTER (WHERE depth > 0) AS subagents_total,"
    " count(*) FILTER (WHERE depth > 0 AND state NOT IN ('stopped', 'failed')) AS subagents_active,"
    # the earliest GitHub quota wait of a live session that has not passed (HOT-52; a runner restarted during a wait
    # never reports its end, and such a passed time must not hide a later wait of another session)
    " min(github_wait_until) FILTER (WHERE state NOT IN ('stopped', 'failed') AND github_wait_until > %(now)s)"
    " AS github_wait_until,"
    # the earliest continuation of a turn a model error ended that has not passed (FIX-02 amendment 2026-12-11)
    " min(retry_wait_until) FILTER (WHERE state NOT IN ('stopped', 'failed') AND retry_wait_until > %(now)s)"
    " AS retry_until"
    " FROM hub.session WHERE task_id = t.id) s"
    " WHERE t.id = %(task)s"
)
# Rule 3a: the task's open question - the newest question or approval of any of its main sessions (an earlier one too:
# the continuation after a failure) decided by the hub after the last input of a person (`person_input`, hub clock),
# except one the main session asked in the turn it works in now (created after the end of its previous turn, device
# clock, as `_LAST_TURN` reads a turn): that turn shows `working` until it ends. Turns the platform starts itself end no
# question (ADR-076 addendum 2026-12-14). A question asked before the record's cut-off (`asked_since`, migration
# 20261214195512_open_questions) counts only while the record shows it. State and types are literals, so the planner
# reads the partial index `operation_task_asked` (only the task's succeeded questions) instead of every operation.
_QUESTION_LIST = ", ".join(f"'{name}'" for name in sorted(QUESTION_TYPES))
_ASKED = (
    "SELECT o.id, o.type, o.state, o.error_code FROM hub.operation o"
    " JOIN hub.session s ON s.id = o.session_id AND s.depth = 0"
    f" WHERE o.task_id = %(task)s AND o.state = '{SUCCEEDED}' AND o.type IN ({_QUESTION_LIST})"
    " AND COALESCE(o.decided_at, o.created_at) > %(person)s"
    " AND (o.created_at > %(since)s OR o.id = %(shown)s)"
    " AND NOT COALESCE(o.session_id = %(working)s AND o.created_at > %(turn)s, false)"
    " ORDER BY o.created_at DESC, o.id DESC LIMIT 1"
)
# Rule 3b: the newest refused operation of the main session's last turn (created by the device after the end of its
# previous turn - its last `idle` before its newest `working`, device clock; an operation may be requested a moment
# before the guest reports `working` - and decided by the hub after the last prompt, hub clock) that matters.
_LAST_TURN = (
    "SELECT o.id, o.type, o.state, o.error_code FROM hub.operation o"
    " WHERE o.session_id = %(session)s AND o.created_at > %(turn)s"
    " AND COALESCE(o.decided_at, o.created_at) > %(prompt)s"
    " AND o.state = ANY(%(refused)s) AND o.error_code = ANY(%(codes)s)"
    " AND NOT EXISTS (SELECT 1 FROM hub.operation l WHERE l.task_id = o.task_id AND l.type = o.type"
    " AND l.state = %(succeeded)s AND (l.created_at, l.id) > (o.created_at, o.id))"
    " ORDER BY o.created_at DESC, o.id DESC LIMIT 1"
)
_NO_PROMPT = datetime.fromisoformat("0001-01-01T00:00:00+00:00")


def _credit_exhausted(connection: Connection, inputs: tuple[Any, ...], now: datetime, *, held: bool) -> bool:
    """Whether the org's credit is exhausted - read only for a main session that waits for model quota or is held by
    the urgency rule (`held`, rule 2a)."""
    main_state, main_reason, wait_until, org_id = inputs
    if not held and not waits(main_state, main_reason, wait_until):
        return False
    return credit.exhausted(connection, org_id, now)


def _held(connection: Connection, main_id: UUID | None) -> bool:
    """Whether the main session has an open hold of the urgency rule (rule 2a a, which counts it only for a live main
    session; ADR-1148 section 7) - read only while the switch `urgency_quota_pause` is on: switched off the rule is not
    asked at all."""
    from agent_hub.urgency import rule  # noqa: PLC0415 - the urgency area derives tasks through this module
    from agent_hub.urgency import store as urgency  # noqa: PLC0415 - as above

    if main_id is None or not rule.enabled():
        return False
    return urgency.open_hold(connection, main_id) is not None


def person_input(task: str) -> str:
    """The SQL of the hub's time of a task's newest input of a person, NULL without one (ADR-076 addendum 2026-12-14):
    the newer of its newest prompt event and the newest turn a person typed into the pane of one of its main sessions
    (`typed_prompt`, KONZEPT E-52); a turn the platform starts itself is none. `task` is the SQL of the task's ID. The
    one definition that the record (rule 3a) and the booking of a report (`agent_hub.tasks.completion`) read; each part
    reads a partial index (the prompts of `event`, `session_transition_typed`)."""
    from agent_hub.sessions.prompts import TYPED_TURN  # noqa: PLC0415 - the sessions area refreshes this record

    return (
        "GREATEST((SELECT max(e.received_at) FROM hub.event e JOIN hub.task p ON p.id = e.task_id"
        f" AND p.wg_id = e.scope_id WHERE e.task_id = {task} AND e.kind = 'prompt'),"
        " (SELECT max(x.received_at) FROM hub.session y JOIN hub.session_transition x ON x.session_id = y.id"
        f" AND x.state = 'working' AND x.reason = '{TYPED_TURN}' WHERE y.task_id = {task} AND y.depth = 0))"
    )


def read_inputs(connection: Connection, task_id: UUID | str, now: datetime) -> Read:
    """The inputs of the derivation of a known task."""
    row = cast(
        tuple[Any, ...],
        connection.execute(
            _INPUTS.format(person=person_input("t.id")),
            {"task": task_id, "running": list(RUNNING_OPERATION_STATES), "now": now},
        ).fetchone(),
    )
    state, reason, state_at, main_id, main_state, main_reason, wait_until, dfx_choice, consent, org_id = row[:10]
    turn, prompt, main_working, subagent_working, total, active, running, device, assigned_to, pulls_open = row[10:20]
    github_wait, retry_until, person, asked_since, shown = row[20:25]
    last_turn: tuple[Operation, ...] = ()
    if turn is not None:
        found = connection.execute(
            _LAST_TURN,
            {
                "session": main_id,
                "turn": turn,
                "prompt": prompt or _NO_PROMPT,
                "succeeded": SUCCEEDED,
                "refused": sorted(REFUSED_STATES),
                "codes": list(BLOCKING_CODES),
            },
        ).fetchall()
        last_turn = tuple(Operation(*operation) for operation in found)
    held = _held(connection, main_id)
    asked = connection.execute(
        _ASKED,
        {
            "task": task_id,
            "person": person or _NO_PROMPT,
            "since": asked_since or _NO_PROMPT,
            "shown": shown,
            "working": main_id if main_state == WORKING else None,
            "turn": turn,
        },
    ).fetchone()
    inputs = Inputs(
        task_state=state,
        task_reason=reason,
        main_id=main_id,
        main_state=main_state,
        main_reason=main_reason,
        last_turn=last_turn,
        asked=None if asked is None else Operation(*asked),
        device_assigned=bool(device),
        operation_running=bool(running),
        main_working=bool(main_working),
        subagent_working=bool(subagent_working),
        main_wait_until=wait_until,
        main_dfx_choice=bool(dfx_choice),
        model_consent=bool(consent),
        credit_exhausted=_credit_exhausted(connection, (main_state, main_reason, wait_until, org_id), now, held=held),
        main_held=held,
        assigned_to=assigned_to,
        # a time that passed is no wait: a runner restarted during a reported wait never sends its end (review of
        # HOT-52 stage 3b), and the operation goes on by itself at that time anyway
        github_wait_until=github_wait if github_wait is not None and github_wait > now else None,
        retry_until=retry_until,  # the query keeps only a time that has not passed
        pulls_open=bool(pulls_open),
        conflict_untold=state == "idle" and _conflict_untold(connection, task_id, now),
    )
    return Read(inputs, int(total), int(active), state_at)


def _conflict_untold(connection: Connection, task_id: UUID | str, now: datetime) -> bool:
    """Whether a link the task watches is in a stored conflict that no session was told of past the bound (rule 6;
    ADR-608 amendment of 2026-12-12) - read only for an idle task, the only state rule 6 decides."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the contexts area refreshes this record

    return watch.task_untold(connection, task_id, now=now)


def _lock(connection: Connection, task_id: UUID | str, now: datetime) -> tuple[Stored, bool] | None:
    """The task's attention row held `FOR UPDATE` and whether this call inserted it; None for an unknown task. A
    captured task without a session gets its record too (`done/unstarted`: no agent works on it, ADR-107 section 6,
    HOT-53)."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    inserted = connection.execute(
        "INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq,"
        " subagents_total, subagents_active, updated_at)"
        " SELECT t.id, t.org_id, t.wg_id, t.owner_id, 'working', 'queued', t.state_at, 1, 0, 0, %s FROM hub.task t"
        " WHERE t.id = %s ON CONFLICT (task_id) DO NOTHING RETURNING task_id",
        (now, task_id),
    ).fetchone()
    row = connection.execute(
        f"SELECT {_STORED} FROM hub.task_attention WHERE task_id = %s FOR UPDATE", (task_id,)
    ).fetchone()
    return None if row is None else (Stored(*row), inserted is not None)


def _next(current: Stored, new: bool, derived: Attention, read: Read, now: datetime) -> Stored:
    """The record to store (module docstring, step 3)."""
    if new:
        seq, since = 1, read.state_at
    elif derived.category != current.category:
        seq, since = current.seq + 1, now
    elif derived.category == DONE and derived.reason != current.reason:
        # `done/idle` becomes `done/closed` (or back): "Finished today" counts the close, by whoever booked it (HOT-53)
        seq, since = current.seq, now
    elif derived.category in OCCASIONS and (derived.reason, derived.ref_kind, derived.ref_id) != (
        current.reason,
        current.ref_kind,
        current.ref_id,
    ):
        seq, since = current.seq + 1, current.since
    else:
        seq, since = current.seq, current.since
    return Stored(
        current.org_id,
        current.wg_id,
        current.owner_id,
        derived.category,
        derived.reason,
        derived.ref_kind,
        derived.ref_id,
        since,
        seq,
        read.subagents_total,
        read.subagents_active,
        derived.wait_until,
    )


def row_json(connection: Connection, task_id: UUID | str) -> dict[str, Any] | None:
    """The `attention_row` of a task (API form), None without a record."""
    row = connection.execute(
        f"SELECT {ROW_COLUMNS} FROM hub.task_attention a WHERE a.task_id = %s", (task_id,)
    ).fetchone()
    return None if row is None else attention_json(row)


def with_attention(connection: Connection, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Task rows (API form) each with its `attention` (the `attention_row`, null without a record) - one read for the
    page, so a list shows the hub's state of every row it lists."""
    ids = [task["task_id"] for task in tasks]
    found = connection.execute(
        f"SELECT {ROW_COLUMNS} FROM hub.task_attention a WHERE a.task_id = ANY(%s::uuid[])", (ids,)
    ).fetchall()
    records = {str(row[0]): attention_json(row) for row in found}
    return [{**task, "attention": records.get(task["task_id"])} for task in tasks]


def attention_json(row: tuple[Any, ...]) -> dict[str, Any]:
    """A raw row in the order of `ROW_COLUMNS` as the `attention_row` (`wait_until` only for a quota reason) with what
    the clients show of it, derived on every read (`agent_hub.attention.derive`): the state word and its "since" kind,
    the overview and the situation of an open task, the next step and the person the record waits for. Nothing of it
    is stored, so a record written by an older release reads with the same values."""
    (owner,) = row[len(ROW_FIELDS) :]
    found = {name: as_json(value) for name, value in zip(ROW_FIELDS, row[: len(ROW_FIELDS)], strict=True)}
    if found["reason"] not in QUOTA_REASONS:
        del found["wait_until"]
    return {
        **found,
        **served(found["category"], found["reason"], owner=owner, ref_id=found["ref_id"]),
    }


def announce(connection: Connection, task_id: UUID | str, now: datetime, effects: Effects) -> None:
    """Send the task's record again after a change of the task that `refresh` does not compare (its chosen device, which
    the served record no longer depends on, rule E-78): `updated_at` grows, so a client that keeps the newest record
    takes it with the task. The audit lock comes first, as in `refresh` (module docstring, step 1)."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    found = connection.execute(
        "UPDATE hub.task_attention SET updated_at = GREATEST(%s, updated_at + interval '1 microsecond')"
        " WHERE task_id = %s RETURNING org_id, wg_id",
        (now, task_id),
    ).fetchone()
    if found is not None:
        effects.org_frame(found[0], FRAME, row_json(connection, task_id) or {}, wg_id=found[1])


def refresh(connection: Connection, task_id: UUID | str, now: datetime, effects: Effects) -> bool:
    """Derive and store the record of a task in the caller's transaction (module docstring); whether it changed."""
    locked = _lock(connection, task_id, now)
    if locked is None:
        return False
    current, new = locked
    read = read_inputs(connection, task_id, now)  # known: the attention row was inserted from the task row
    stored = _next(current, new, derive(read.inputs), read, now)
    if stored == current and not new:
        return False
    connection.execute(
        "UPDATE hub.task_attention SET category = %s, reason = %s, ref_kind = %s, ref_id = %s, since = %s, seq = %s,"
        " subagents_total = %s, subagents_active = %s, wait_until = %s,"
        " updated_at = GREATEST(%s, updated_at + interval '1 microsecond') WHERE task_id = %s",
        (
            stored.category,
            stored.reason,
            stored.ref_kind,
            stored.ref_id,
            stored.since,
            stored.seq,
            stored.subagents_total,
            stored.subagents_active,
            stored.wait_until,
            now,
            task_id,
        ),
    )
    effects.org_frame(stored.org_id, FRAME, row_json(connection, task_id) or {}, wg_id=stored.wg_id)
    # A row created late for an older task (before the backfill reached it) describes a known state: no signal.
    fresh = not new or stored.since >= now
    if stored.category in OCCASIONS and fresh and (new or stored.seq != current.seq):
        effects.signal(
            SIGNAL,
            task_id=UUID(str(task_id)),
            org_id=stored.org_id,
            wg_id=stored.wg_id,
            owner_id=stored.owner_id,
            category=stored.category,
            reason=stored.reason,
            seq=stored.seq,
            task_state=read.inputs.task_state,
        )
    return True
