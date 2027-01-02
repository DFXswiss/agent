"""What of a task works, what waits and what the hub cannot know (ADR-4759, KONZEPT E-106).

Every state of a session (`SESSIONS`) and of an operation (`OPERATIONS`) has exactly one meaning: `WORK`, `WAIT` (with
a cause and a beginning), `REST` after an ended turn, `END` or `UNKNOWN`. An `executing` operation is judged by its
type (`EXECUTING`), because the runner reports that state before it calls the executor: it is no proof that a machine
is busy. A test fails when a state or an operation type has no entry here.

`parts_sql` is the one read of a task's parts, four JSON columns in the statement of the caller; `parts` makes of them
what works (`Parts.works`) and what does not (`Parts.waits`, oldest first). `agent_hub.sessions.derive.task_state`
turns that into the state of the task. Nothing else in the hub and no client decides again whether something works.
The meaning of each live session is stored with it (`hub.session.meaning`, `changed_meanings`, written by
`agent_hub.sessions.taskstate.refresh_task`) and served with every row of a session (`served`).

- A session on a retired device and an operation of an ended or interrupted session count as nothing. While the main
  session is interrupted no operation of the task counts: the task shows the failure of the device.
- A session or an operation on a device that is offline is unknown since the device went away (`DEVICE_SILENT`). A test
  runs on the device of its attempt (`hub.run_placement`), so that device decides for it.
- `subagent.request` is no part of its own: the session it made says whether the subagent waits or works.
- An operation the runner carries out itself (`MACHINE`) is part of the turn while its session is in one, and is not
  listed beside it: a turn with many short operations writes the task no more often for them.
- A send the hub holds until a person confirms it (`HELD_SENDS`, an open row of `hub.vault_send`) waits for that person
  (`CONFIRMATION`) from the beginning of the hold to the decision or the end of the hold. It is listed beside a working
  turn too: it is no step of the agent, and only that person can end it early.
- An attempt the hub placed that has not started yet waits for its VM, whatever the runner says or does not say.
- A test without an attempt the hub placed runs on the device of its session, or joined the run of another operation;
  the runner names in `operation.test_vm` whether that run waits for its VM or its command runs there. A runner that
  names neither leaves the test unknown (`TEST_UNREPORTED`), never waiting and never working.
- An instruction that waits behind a subagent that stands still (`agent_hub.sessions.derive.instruction_waits_sql`) and
  a session whose access order names no access because none exists are no part (ADR-4686): neither goes on by itself,
  so the attention record of the resting task names what holds them, never a wait that ends by itself.
- A wait time that has passed counts as no wait for GitHub, and for a continued turn once `RETRY_STARTS` passed after it
  (`github_wait_until`, `retry_wait_until`): a runner restarted during such a wait never reports its end. The hold of
  a session's model
  requests (`wait_until`) goes on past its time: that is when the hub or the runner looks again, and only a report or
  the hub's order ends the hold.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Any
from uuid import UUID

from agent_hub.crypto.encoding import format_time

WORK, WAIT, REST, END, UNKNOWN = "work", "wait", "rest", "end", "unknown"
MEANINGS = (WORK, WAIT, REST, END, UNKNOWN)
STARTUP = ("requested", "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering")
RESUMING = "resuming"
SESSIONS: Mapping[str, str] = MappingProxyType(
    {
        **dict.fromkeys(STARTUP, WAIT),
        RESUMING: WAIT,
        "working": WORK,
        "idle": REST,
        "suspended": REST,
        "stopping": END,
        "stopped": END,
        "failed": END,
    }
)
"""The meaning of each session state by itself; a silent device, a failed one and a reported wait change it (`_session`,
module docstring)."""
OPERATIONS: Mapping[str, str] = MappingProxyType(
    {
        "received": WAIT,
        "accepted": WAIT,
        "executing": WORK,
        **dict.fromkeys(("succeeded", "failed", "rejected", "denied", "expired", "duplicate"), END),
    }
)
"""The meaning of each operation state; `executing` is work only where `EXECUTING` says so for its type."""

QUEUED, STARTING, OPERATION, TEST_VM, WORK_VM = "queued", "starting", "operation", "test_vm", "work_vm"
GITHUB_WAIT, CHECKS, MAIL, HOST, SUBAGENT = "github_wait", "checks", "mail", "host", "subagent"
MODEL_RETRY, QUOTA_WAIT, URGENCY_HOLD, DEVICE = "model_retry", "quota_wait", "urgency_hold", "device"
CONFIRMATION = "confirmation"
DEVICE_SILENT, TEST_UNREPORTED = "device_silent", "test_unreported"
UNKNOWNS = (DEVICE_SILENT, TEST_UNREPORTED)
"""Why the hub cannot know about a part: its device does not answer, or its runner is of a version that does not report
whether a test runs."""
VM_WAITING, VM_RUNNING = "waiting", "running"
TEST_VMS = (VM_WAITING, VM_RUNNING)
"""`hub.operation.test_vm`: what the runner says of the VM of a `test.run` it carries out itself."""
CAUSES = (
    QUEUED,
    STARTING,
    OPERATION,
    TEST_VM,
    WORK_VM,
    GITHUB_WAIT,
    CHECKS,
    MAIL,
    HOST,
    SUBAGENT,
    MODEL_RETRY,
    QUOTA_WAIT,
    URGENCY_HOLD,
    DEVICE,
    CONFIRMATION,
)
"""The causes of a wait: a place, a start, an operation to be carried out or its result, the VM of a test, a work VM (or
browser VM or Mac), the GitHub quota, checks, a mail, the laptop of a person, a subagent, the model provider (a refused
turn, the quota, the hold by urgency), the return of a failed device and a person's confirmation of a send. The record
of a resting task whose prompt no turn took yet names `device` too, without a wait here
(`agent_hub.attention.derive.PROMPT_WAITS`)."""
HELD_SENDS = ("mail.send", "telegram.send")
"""The operation types the hub may hold until a person confirms them (`agent_hub.vault.hold`): the only ones that stay
`executing` while a person decides and that the runner carries out itself otherwise."""

MACHINE, PLACED, CHILD = "machine", "placed", "child"
"""`EXECUTING`: the runner carries the operation out itself; the attempt of the test decides, or without one what the
runner says of its VM (`TEST_VMS`); the subagent's session decides."""
EXECUTING: Mapping[str, str] = MappingProxyType(
    {
        **dict.fromkeys(
            (
                "github.list_repositories",
                "github.checkout",
                "github.get_pull_request",
                "github.create_branch",
                "github.commit",
                "github.push",
                "github.create_pull_request",
                "github.comment",
                "github.list_issues",
                "github.get_issue",
                "github.create_issue",
                "github.update_issue",
                "github.update_pull_request",
                "github.list_pull_requests",
                "github.request_connection",
                "github.list_identities",
                "github.merge_base",
                "github.release_rules",
                "github.list_reviews",
                "github.merge",
                "github.rebase",
                "github.bundle",
                "github.list_commits",
                "github.get_job_logs",
                "github.rerun",
                "github.workflow_dispatch",
                "ci.rerun",
                "cloudflare.pages_deploy",
                "cloudflare.pages_rollback",
                "dfx.debug",
                "loki.query",
                "web.request",
                "mail.draft",
                "mail.label",
                "mail.send",
                "telegram.find",
                "telegram.send",
                "milestone.list",
                "milestone.show",
                "milestone.link_pr",
                "milestone.link_task",
                "monitor.set_check",
                "monitor.result",
                "monitor.mute",
                "monitor.configure",
                "pull.note",
                "pull.note_list",
                "review.verdict",
                "security.report",
                "task.set_title",
                "task.complete",
                "task.mode",
                "task.capture",
                "task.todo_list",
                "task.todo_add",
                "task.todo_done",
                "task.todo_drop",
                "human.question",
                "human.approval",
                "person.request",
                "subagent.stop",
                "browser.close",
                "mac.release",
                "workvm.release",
            ),
            MACHINE,
        ),
        "test.run": PLACED,
        "subagent.request": CHILD,
        "subagent.instruct": SUBAGENT,
        "workvm.request": WORK_VM,
        "browser.open": WORK_VM,
        "mac.request": WORK_VM,
        "github.get_checks": CHECKS,
        "mail.find": MAIL,
        **dict.fromkeys(
            (
                "host.exec",
                "host.file",
                "host.applescript",
                "host.browser.navigate",
                "host.browser.snapshot",
                "host.browser.click",
                "host.browser.type",
                "host.browser.evaluate",
                "host.browser.screenshot",
            ),
            HOST,
        ),
    }
)
"""What an `executing` operation of each type is: `MACHINE`, `PLACED`, `CHILD`, or the cause of the wait it stands for.
A type that is not named here is a wait (`OPERATION`), never work."""
RUNNING_OPERATIONS = ("accepted", "executing")
"""The states of an operation that has not ended."""
WAITS_MAX = 20
"""The waits a task names at most (`stored`), the oldest first. It bounds what is shown, never what is decided."""

MODEL_STOPS = {
    "rate_limit": "model_rate_limit",
    "overloaded": "model_overloaded",
    "server_error": "model_server_error",
    "authentication_failed": "model_authentication_failed",
    "billing_error": "model_billing_error",
}
"""The error class of a turn the model provider refused (the guest's `stop_error`) → the reason of the session's
`idle` transition and of its task while it is `idle` (a copy of `contracts/common.json` `model_stop_reason`; the
runner's `agent_runner.sessions.journal.MODEL_STOPS` holds the same pairs)."""
CONTINUED_STOPS = frozenset({"model_rate_limit", "model_overloaded", "model_server_error"})
"""The stops by the model provider the runner continues by itself in every session (`agent_runner.model.retry`); it
never continues a billing refusal."""
LOGIN_STOP = MODEL_STOPS["authentication_failed"]
"""The refused login, which the runner continues in a subagent only: never in a main session."""
STOP_REPORT_WAIT = timedelta(seconds=60)
"""How long after such a stop the hub expects the runner's report of its continuation (ADR-4581): the runner reports
the `idle` transition first and the wait of the continuation in a later item, maybe of a later push, and its first
continuation follows 10 seconds after the stop. Until then the task waits for the model provider with this time as its
end, never for a person."""
RETRY_STARTS = timedelta(seconds=60)
"""How long after its named time a continuation still counts as due (ADR-4686): the device hands it over, and the turn
is reported, within this time, so the wait does not turn into a wait for a person between the named time and the turn.
After it the device was silent past its bound, and nothing says any more that the turn goes on."""
ACCESS_UNAVAILABLE = "model_access_unavailable"
"""The reason of an access order that names no access because none exists (`agent_hub.models.access.UNAVAILABLE`)."""


def continuation_expected(
    reason: str | None, stopped_at: datetime | None, now: datetime, *, subagent_login: bool = False
) -> datetime | None:
    """Until when the report of a continuation is expected after the stop `reason` at `stopped_at`
    (`STOP_REPORT_WAIT`), None for a stop the runner does not continue and once that time has passed. `subagent_login`:
    a subagent of the task rests with a refused login (`LOGIN_STOP`)."""
    continued = reason in CONTINUED_STOPS or (reason == LOGIN_STOP and subagent_login)
    if stopped_at is None or not continued:
        return None
    until = stopped_at + STOP_REPORT_WAIT
    return until if until > now else None


@dataclass(frozen=True)
class Wait:
    """A part of a task that does not work: the cause, the beginning, the known end, and the session and the operation
    it belongs to."""

    cause: str
    since: datetime
    until: datetime | None = None
    session_id: UUID | None = None
    operation_id: UUID | None = None

    def as_json(self) -> dict[str, Any]:
        """The form of `hub.task.waits` and of the task object."""
        return {
            "cause": self.cause,
            "since": format_time(self.since),
            "until": None if self.until is None else format_time(self.until),
            "session_id": None if self.session_id is None else str(self.session_id),
            "operation_id": None if self.operation_id is None else str(self.operation_id),
        }


Meaning = dict[str, str | None]
"""What a session does, as `hub.session.meaning` holds it and the rows of a session name it: `kind` (`MEANINGS`), and
for a wait and an unknown its `cause` and its beginning `since`, else null."""


def meaning(kind: str, wait: Wait | None = None) -> Meaning:
    """The stored form of what a session does."""
    return {
        "kind": kind,
        "cause": None if wait is None else wait.cause,
        "since": None if wait is None else format_time(wait.since),
    }


def served(state: str, kept: Meaning | None) -> Meaning:
    """What a row of a session names as its meaning, from its state and `hub.session.meaning`. An end is said by the
    state itself, so a session of a closed task needs no write. A row without a stored meaning (a hub of the version
    before wrote it, or its task was not derived yet) rests in a state of rest and is unknown in every other one, never
    working."""
    kind = SESSIONS.get(state)
    if kind == END:
        return meaning(END)
    if kept is not None:
        return kept
    return meaning(REST if kind == REST else UNKNOWN)


def _meaning(works: bool, found: Sequence[Wait]) -> Meaning:
    """The meaning of a session from the answer of `_session`: a turn that runs is work also while calls to GitHub wait;
    else the last thing found is its own (`_session` names a wait for GitHub first)."""
    if works:
        return meaning(WORK)
    if not found:
        return meaning(REST)
    own = found[-1]
    return meaning(UNKNOWN if own.cause in UNKNOWNS else WAIT, own)


@dataclass(frozen=True)
class Parts:
    """What `parts` found: whether a part works, and the parts that do not, the oldest first."""

    works: bool = False
    waits: tuple[Wait, ...] = ()
    sessions: Mapping[str, Meaning] = field(default_factory=dict, compare=False)
    """The meaning of each session of the first column of `parts_sql`, by its ID; a live session that is not here
    rests."""

    @property
    def silent(self) -> Wait | None:
        """The oldest part the hub cannot know about."""
        return next((wait for wait in self.waits if wait.cause in UNKNOWNS), None)

    @property
    def goes_on(self) -> Wait | None:
        """The wait that makes the task `pending` and that its reason names: the oldest one. The continuation of a
        refused turn (`MODEL_RETRY`) is named only when nothing else waits: a task that waits for nothing else is the
        one the hub continues itself (`agent_hub.sessions.derive.stands_still`)."""
        waits = [wait for wait in self.waits if wait.cause not in UNKNOWNS]
        return next((wait for wait in waits if wait.cause != MODEL_RETRY), waits[0] if waits else None)


def _interrupted(alias: str) -> str:
    return (
        f"({alias}.interrupted_at IS NOT NULL AND ({alias}.interruption_ended_at IS NULL"
        f" OR {alias}.interruption_ended_at < {alias}.interrupted_at))"
    )


def _no_access(alias: str) -> str:
    """SQL over a `hub.session` row `alias`: its access order names no access because none exists (ADR-4686), read by
    `session_access_unserved`."""
    return (
        f"EXISTS (SELECT 1 FROM hub.session_access q WHERE q.session_id = {alias}.id AND q.kind IS NULL"
        f" AND q.wait IS NOT NULL AND q.cause ->> 'reason' = '{ACCESS_UNAVAILABLE}')"
    )


def turn_held_sql(alias: str) -> str:
    """SQL over a `hub.session` row `alias` in the state `working`: its own columns say that its turn does not run, as
    `_session` decides before it looks at the state - its device failed, its model requests are held (the quota, the
    hold by urgency) or no access exists for it. A reader of the stored meaning asks this beside it
    (`agent_hub.attention.store`): the write of a meaning is skipped while another transaction holds the session
    (`agent_hub.sessions.taskstate`), and the outdated `work` must never count as work until it is written."""
    return f"({_interrupted(alias)} OR {alias}.wait_until IS NOT NULL OR {_no_access(alias)})"


_HELD_LIST = ", ".join(f"'{name}'" for name in HELD_SENDS)
_OPEN_HOLD = "h.operation_id = o.id AND h.confirm_by IS NOT NULL AND h.decided_at IS NULL"
"""A hold of the operation `o` nobody decided yet (by the primary key of `hub.vault_send`)."""
LIVE_SQL = "state NOT IN ('stopped', 'failed') AND state <> 'stopping'"
"""SQL over a `hub.session` row: it has not begun to end, in the literals of the partial indexes."""
MORE_THAN_RESTS_SQL = (
    "(state NOT IN ('idle', 'suspended') OR wait_until IS NOT NULL OR github_wait_until IS NOT NULL"
    " OR retry_wait_until IS NOT NULL OR state_reason = 'model_quota_exhausted'"
    " OR (interrupted_at IS NOT NULL AND (interruption_ended_at IS NULL OR interruption_ended_at < interrupted_at)))"
)
"""SQL over a live `hub.session` row: it may be more than at rest, so `parts_sql` reads it."""
_COLUMN = re.compile(r"\b(state_reason|state|[a-z_]+_(?:until|at))\b")
"""The columns `MORE_THAN_RESTS_SQL` names."""
UNSETTLED_SQL = (
    f"{LIVE_SQL} AND ({MORE_THAN_RESTS_SQL} OR meaning ->> 'kind' = 'work' OR meaning ->> 'kind' = 'wait'"
    " OR meaning ->> 'kind' = 'unknown')"
)
"""SQL over a `hub.session` row: it is live and may be more than at rest, or its stored meaning says so - the predicate
of the partial index `session_unsettled`, by which the comparison of the operations' job finds the task of a wait no
writer derived yet, and of a meaning that could not be written while another transaction held the session
(`agent_hub.sessions.taskstate`, `_KEEP_ALL`): the outdated meaning itself keeps the task found until it is written."""


RESTING_UNENDED_SQL = "state IN ('idle', 'suspended') AND meaning ->> 'kind' IS DISTINCT FROM 'end'"
"""SQL over a `hub.session` row: it rests and its stored meaning does not say that it ended - the predicate of the
partial index `session_device_resting` (`device_id`, `task_id`). On a retired device such a session has ended for the
hub (`changed_meanings`), and neither its own columns nor its meaning put it into `session_unsettled`: the retirement
is written to the row of the device alone. By this index the subscriber of the retirement and the comparison of the
operations' job find its task until the meaning `end` is written (`retired_resting_sql`)."""


def retired_resting_sql(device: str | None = None) -> str:
    """SQL, the tasks with a resting session whose meaning `end` is due because its device was retired
    (`RESTING_UNENDED_SQL`): of the device whose ID is the SQL expression `device`, else of every retired device. A
    closed task is none of them, since nobody derives it. The rows of `hub.device` are few, and each retired device
    costs one probe of `session_device_resting`, which is empty for it once its sessions are settled."""
    resting = re.sub(r"\b(state|meaning)\b", r"s.\1", RESTING_UNENDED_SQL)
    of_device = "" if device is None else f" AND d.id = {device}"
    return (
        "SELECT s.task_id FROM hub.device d JOIN hub.session s ON s.device_id = d.id"
        f" AND {resting} JOIN hub.task t ON t.id = s.task_id AND t.state <> 'closed'"
        f" WHERE d.retired_at IS NOT NULL{of_device}"
    )


def parts_sql(task: str) -> str:
    """SQL, two columns of JSON arrays (NULL for none) of the task whose ID is the SQL expression `task`: its live
    sessions that are more than at rest, and every operation of it that has not ended, however many wait beside it: one
    left out may be the test that runs or the send a person must confirm. A `subagent.request` is not read, since it
    is no part (`CHILD`). The lookups grow with the open operations of this one task alone. The literal states let the
    planner read the partial indexes `session_task_live` and `operation_task_running`; the attempt of a test that
    started is read by `run_placement_operation_started`, and one that still waits for its start by
    `run_placement_operation_live`. Both are unique per operation, so an operation stays one row."""
    from agent_hub.sessions.derive import instruction_waits_sql  # noqa: PLC0415 - that module reads this one

    more = _COLUMN.sub(r"s.\1", MORE_THAN_RESTS_SQL)
    return (
        "(SELECT jsonb_agg(jsonb_build_array(s.id, s.state, s.device_id IS NOT NULL, s.created_at,"
        f" CASE WHEN {_interrupted('s')} THEN s.interrupted_at END, d.offline_since,"
        # the hold by urgency writes its look-again time into the same column as the quota wait
        " s.wait_until IS NOT NULL OR (s.state = 'suspended' AND s.state_reason = 'model_quota_exhausted'"
        " AND EXISTS (SELECT 1 FROM hub.session_access q WHERE q.session_id = s.id AND q.wait IS NOT NULL)),"
        " s.wait_until, s.wait_at, s.wait_until IS NOT NULL AND EXISTS (SELECT 1 FROM hub.urgency_hold u"
        " WHERE u.session_id = s.id AND u.released_at IS NULL),"
        " s.github_wait_until, s.github_wait_at, s.retry_wait_until, s.retry_wait_at,"
        " (SELECT n.received_at FROM hub.session_transition n WHERE n.session_id = s.id ORDER BY n.seq DESC LIMIT 1),"
        # its access order names no access because none exists: it goes on only once a person provides one (ADR-4686)
        f" {_no_access('s')}))"
        " FROM hub.session s LEFT JOIN hub.device d ON d.id = s.device_id"
        f" WHERE s.task_id = {task} AND s.state NOT IN ('stopped', 'failed') AND s.state <> 'stopping'"
        f" AND d.retired_at IS NULL AND {more}),"
        " (SELECT jsonb_agg(jsonb_build_array(o.id, o.session_id, o.type, o.state, o.created_at, r.state,"
        " r.github_wait_until, d.offline_since, p.state, v.offline_since, o.test_vm, w.id IS NOT NULL,"
        # one operation has a hold per mailbox or item it asked for: the one that ends last
        f" CASE WHEN o.type IN ({_HELD_LIST}) THEN (SELECT jsonb_build_array(h.asked_at, h.until)"
        f" FROM hub.vault_send h WHERE {_OPEN_HOLD} ORDER BY h.until DESC LIMIT 1) END,"
        f" {instruction_waits_sql('o')}))"
        f" FROM (SELECT id, session_id, type, state, created_at, test_vm FROM hub.operation WHERE task_id = {task}"
        " AND state IN ('accepted', 'executing') AND type <> 'subagent.request' OFFSET 0) o"
        " JOIN hub.session r ON r.id = o.session_id LEFT JOIN hub.device d ON d.id = r.device_id"
        " LEFT JOIN hub.run_placement p ON p.operation_id = o.id AND p.started_at IS NOT NULL"
        " LEFT JOIN hub.device v ON v.id = p.target"
        " LEFT JOIN hub.run_placement w ON w.operation_id = o.id AND w.state IN ('placed','accepted','running')"
        " AND w.started_at IS NULL"
        f" WHERE r.state NOT IN ('stopped', 'failed') AND NOT {_interrupted('r')} AND d.retired_at IS NULL)"
    )


def _at(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


def _session(  # noqa: PLR0911 - one answer per row of the table of ADR-4759 section 2
    row: Sequence[Any], now: datetime
) -> tuple[bool, list[Wait]]:
    """Whether the session of a row of `parts_sql` works, and what of it waits or is unknown."""
    session = UUID(row[0])
    state, placed = row[1:3]
    created, interrupted, offline = _at(row[3]), _at(row[4]), _at(row[5])
    held, wait_until, wait_at, urgency = row[6], _at(row[7]), _at(row[8]), row[9]
    github_until, github_at, retry_until, retry_at, entered = (_at(value) for value in row[10:15])
    assert created is not None
    begun = entered or created
    if interrupted is not None:
        return False, [Wait(DEVICE, interrupted, None, session)]
    found = []
    if github_until is not None and github_until > now:
        found.append(Wait(GITHUB_WAIT, github_at or begun, github_until, session))
    if any(row[15:16]):
        return False, found  # no access exists for it: nothing of it goes on by itself, so it is no wait (ADR-4686)
    if held:
        cause = URGENCY_HOLD if urgency else QUOTA_WAIT
        return False, [*found, Wait(cause, wait_at or begun, wait_until, session)]
    meaning = SESSIONS.get(state)
    if meaning == WORK:
        if offline is not None:
            return False, [*found, Wait(DEVICE_SILENT, offline, None, session)]
        return True, found
    if meaning == WAIT:
        cause = QUEUED if state == STARTUP[0] and not placed else STARTING
        return False, [*found, Wait(cause, begun if state == RESUMING else created, None, session)]
    if retry_until is not None and retry_until + RETRY_STARTS > now:
        # the turn starts at its time: for `RETRY_STARTS` past it the wait names the end of that bound. It began with
        # the stop, also when the hub named a later time since (`agent_hub.sessions.model_wake`)
        until = retry_until if retry_until > now else retry_until + RETRY_STARTS
        found.append(Wait(MODEL_RETRY, min(retry_at or begun, begun), until, session))
    return False, found


def _operation(  # noqa: PLR0911 - one answer per row of the table of ADR-4759 section 3
    row: Sequence[Any], now: datetime
) -> tuple[bool, Wait | None]:
    """Whether the operation of a row of `parts_sql` works, and what it waits for or that it is unknown."""
    operation, session = UUID(row[0]), UUID(row[1])
    op_type, state, created, session_state = row[2], row[3], _at(row[4]), row[5]
    github_until, offline, attempt, target_offline = _at(row[6]), _at(row[7]), row[8], _at(row[9])
    assert created is not None
    kind = EXECUTING.get(op_type, OPERATION)
    if kind == CHILD:
        return False, None
    if kind == SUBAGENT and any(row[13:14]):
        return False, None  # it waits behind a subagent that stands still: what holds that one says why (ADR-4686)
    if attempt == "running":
        if target_offline is None:
            return True, None
        return False, Wait(DEVICE_SILENT, target_offline, None, session, operation)
    asked_at, held_until = (_at(value) for value in row[12] or (None, None))
    if offline is None and asked_at is not None and held_until is not None and held_until > now:
        return False, Wait(CONFIRMATION, asked_at, held_until, session, operation)
    if kind == MACHINE and session_state == "working":
        return False, None  # part of the turn, whose session is a part of its own
    if op_type.startswith("github.") and github_until is not None and github_until > now:
        return False, None  # the wait of its session names it
    if offline is not None:
        return False, Wait(DEVICE_SILENT, offline, None, session, operation)
    if kind == MACHINE:
        return (True, None) if state == "executing" else (False, Wait(OPERATION, created, None, session, operation))
    if kind == PLACED:
        if state == "executing" and row[10] == VM_RUNNING:
            return True, None  # also after an earlier attempt the hub placed: the runner takes the word back itself
        kind = _test(state, attempt, row[10], placed=row[11])
    return False, Wait(kind, created, None, session, operation)


def _test(state: str, attempt: str | None, said: str | None, *, placed: bool) -> str:
    """Why a test that does not work does not: an attempt that started and ended leaves the operation waiting for its
    result; one the hub `placed` and that did not start yet waits for its VM. Without either the runner says that the
    test waits for its VM, and what an older one does not say is unknown."""
    if attempt is not None:
        return OPERATION
    return TEST_VM if placed or state == "accepted" or said == VM_WAITING else TEST_UNREPORTED


def parts(
    sessions: Sequence[Sequence[Any]] | None,
    operations: Sequence[Sequence[Any]] | None,
    now: datetime,
    *,
    main_interrupted: bool = False,
    stop: tuple[str, datetime] | None = None,
    stopped: UUID | None = None,
    subagent_login: bool = False,
) -> Parts:
    """The parts of a task from the two columns of `parts_sql` (module docstring). `stop`: the newest stop by the model
    provider that holds a live session of the task, with its time: while the runner's report of the continuation is
    expected, and none is known yet, the task and that session, `stopped`, wait for the model provider since the
    stop. `subagent_login`: as `continuation_expected` takes it; `stopped` is then that subagent."""
    works, waits = False, []
    meanings: dict[str, Meaning] = {}
    for row in sessions or ():
        active, found = _session(row, now)
        meanings[row[0]] = _meaning(active, found)
        works = works or active
        waits.extend(found)
    for row in () if main_interrupted else operations or ():
        active, wait = _operation(row, now)
        works = works or active
        if wait is not None:
            waits.append(wait)
    if stop is not None and not any(wait.cause == MODEL_RETRY for wait in waits):
        until = continuation_expected(stop[0], stop[1], now, subagent_login=subagent_login)
        if until is not None:
            waits.append(Wait(MODEL_RETRY, stop[1], until, stopped))
            if stopped is not None and meanings.get(str(stopped), meaning(REST)) == meaning(REST):
                meanings[str(stopped)] = meaning(WAIT, waits[-1])
    waits.sort(key=lambda wait: (wait.since, wait.cause, str(wait.operation_id or wait.session_id)))
    return Parts(works, tuple(waits), meanings)


def live_sql(task: str) -> str:
    """SQL, one column with a JSON array (NULL for none) of the sessions of the task that have not begun to end:
    `[id, state, on a retired device, stored meaning]`, read by `session_task_live` like `parts_sql`."""
    return (
        "(SELECT jsonb_agg(jsonb_build_array(s.id, s.state, d.retired_at IS NOT NULL, s.meaning))"
        " FROM hub.session s LEFT JOIN hub.device d ON d.id = s.device_id"
        f" WHERE s.task_id = {task} AND s.state NOT IN ('stopped', 'failed') AND s.state <> 'stopping')"
    )


def changed_meanings(live: Sequence[Sequence[Any]] | None, found: Parts) -> dict[str, Meaning]:
    """The sessions of `live_sql` whose stored meaning is not the one of `found`, each with that one, by ID. A session
    on a retired device has ended for the hub. Nothing is written for a resting session without a stored meaning: it is
    served as resting (`served`)."""
    changed = {}
    for session, state, retired, kept in live or ():
        now = meaning(END) if retired else found.sessions.get(session, meaning(REST))
        if now != kept and not (kept is None and SESSIONS.get(state) == REST and now == meaning(REST)):
            changed[session] = now
    return changed


def stored(found: Parts) -> list[dict[str, Any]]:
    """`hub.task.waits` of these parts: the oldest of every cause, filled up with the oldest others to `WAITS_MAX`, in
    the order of their beginning. So the wait the task's state names, a part that is unknown and a send that waits for
    a person are always among them, however many older waits stand beside them."""
    oldest: dict[str, int] = {}
    for place, wait in enumerate(found.waits):
        oldest.setdefault(wait.cause, place)
    rest = (place for place in range(len(found.waits)) if place not in set(oldest.values()))
    kept = [*oldest.values(), *rest][:WAITS_MAX]
    return [found.waits[place].as_json() for place in sorted(kept)]


MACHINE_TYPES = tuple(sorted(name for name, kind in EXECUTING.items() if kind == MACHINE))
"""The operation types that work while they are `executing`."""


def machine_runs_sql(operation: str) -> str:
    """SQL, a boolean over a `hub.operation` row aliased `operation`: a machine is busy with it as far as its own rows
    say - the reason `operation` of a task that works, never the decision whether it works. A send a person has not
    decided on yet (`HELD_SENDS`) keeps no machine busy."""
    types = ", ".join(f"'{name}'" for name in MACHINE_TYPES)
    hold = _OPEN_HOLD.replace("o.id", f"{operation}.id")
    return (
        f"({operation}.state = 'executing' AND ({operation}.type IN ({types})"
        f" AND NOT ({operation}.type IN ({_HELD_LIST}) AND EXISTS (SELECT 1 FROM hub.vault_send h WHERE {hold}))"
        f" OR {operation}.test_vm = '{VM_RUNNING}') OR EXISTS (SELECT 1"
        f" FROM hub.run_placement p WHERE p.operation_id = {operation}.id AND p.state = 'running'))"
    )
