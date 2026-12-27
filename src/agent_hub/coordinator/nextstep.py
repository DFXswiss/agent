"""What happens next on an open pull request, who does it, since when and until when (ADR-3368): the field `work` of
each row of `GET /v1/orgs/{org}/pulls/open-all` (`agent_hub.pulls.every`).

The owner's rule is that an open pull request never rests: a step runs, a job is ordered, it waits for one named event
the hub watches, or its merge lies with the owner. This module only reads which of them holds. It decides nothing: the
state is the one `agent_hub.coordinator.store` keeps, every bound is a constant of `agent_hub.coordinator.machine`, and
work is tied to a pull request by the machine's own rule (`store.Touches`).

`derive` answers the first of these that holds (`KINDS`):

1. `running` or `waiting`: the hub merges it now, or has its merge in the queue;
2. `owner`: only the owner's merge is missing - the hub's decision for exactly this head and state says so (an author
   who is no admin, a rule of `mergepolicy.contract.BY_A_PERSON`), or a finished release pull request goes into `main`;
3. `running`: an operation (a test run first), a review, another subagent or the main session of the task works on it;
4. `ordered`: the hub ordered a job, and either the device has not confirmed it within `DELIVERY_BOUND` yet, or the
   session has not begun its turn within `DELIVERY_BOUND` after the delivery;
5. `waiting`: the machine waits for a named event (`_wait`);
6. `idle`: none of these holds, so nothing works on it. The step says what is missing. An order or a wait whose time ran
   out is `idle` as well, never shown as if it still held.

`hidden` stands for a pull request whose task lies in a workgroup the caller does not read.

`since` and `until` are null where the hub does not know them. `until` is the time by which the state must have ended;
of an `idle` one it is the latest time the machine itself acts again. `overdue` says that it passed. A step or reason
this module does not know is the step `unknown` with the machine's own word in `unknown`: `idle`, unless work runs.

The statements read the page's rows only (`read`), each by an index and each once for all of them: the driver state of a
task is unpacked once however many of its pull requests stand on the page."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.mergepolicy.contract import BY_A_PERSON
from agent_hub.supervision.rules import DELIVERY_BOUND

from . import machine, store

Connection = psycopg.Connection[Any]
Json = Mapping[str, Any]
RUNNING, ORDERED, WAITING, OWNER, IDLE, HIDDEN = "running", "ordered", "waiting", "owner", "idle", "hidden"
KINDS = (RUNNING, ORDERED, WAITING, OWNER, IDLE, HIDDEN)
SESSION, REVIEW, OPERATION, TEST_RUN = "session", "review", "operation", "test_run"
HUB, CHECKS, GITHUB, PERSON = "hub", "checks", "github", "owner"
ACTORS = (SESSION, REVIEW, OPERATION, TEST_RUN, HUB, CHECKS, GITHUB, PERSON)
"""Who has the step (`by.kind`); the first four are named with their ID, a review with the ID of its session."""
MERGE, MERGE_QUEUED, MERGE_BLOCKED, RELEASE_MERGE = "merge", "merge_queued", "merge_blocked", "release_merge"
WORK, NO_TASK, NOT_LED, NOT_SEEN, HEAD_UNREAD = "work", "no_task", "not_led", "not_seen", "head_unread"
UNKNOWN = "unknown"
OWN = (MERGE, MERGE_QUEUED, MERGE_BLOCKED, RELEASE_MERGE, WORK, NO_TASK, NOT_LED, NOT_SEEN, HEAD_UNREAD, UNKNOWN)
"""The steps the machine has no word for: the merge, the queue of the hub's merges, a merge the hub's decision refuses,
a release into another branch than `main` (an agent merges it); a session's work without a job; no open task, a task the
hub does not lead, a pull request the machine has not decided yet, and a head it has not decided yet."""
STEPS = (
    # the machine's jobs (`machine.KINDS`)
    "quick_checks",
    "review_1",
    "review_2",
    "fix_review",
    "fix_checks",
    "rerun",
    "conflict",
    "closing",
    "ask",
    "write_back",
    "hand_back",
    # its reasons of a wait (`machine.WAITS`)
    "checks_pending",
    "checks_held",
    "light_missing",
    "auto_fix",
    "conflict_list",
    "rerun_pending",
    "turn_open",
    "no_change_yet",
    "merge_unknown",
    "review_running",
    "quick_running",
    "work_running",
    "fix_running",
    "other_job",
    "person_asked",
    "person_wait",
    "ready_pending",
    "merge_pending",
    "change_unread",
    "carry_pending",
    "review2_unread",
    "silent",
    # the reader's reasons (`reads.READ_REASONS`)
    "read_throttled",
    "read_failed",
    "not_tied",
    "not_core",
    "not_read_yet",
    *OWN,
)
"""Every word of `step`, as the contract lists them. Written out on purpose: a word the machine gets later is `unknown`
here until it is added to this list, the contract and the client's texts, and never an answer outside the contract."""
MAIN = "main"

JOB_BOUNDS: Mapping[str, timedelta] = {
    machine.QUICK: machine.FIX_WAIT,
    machine.REVIEW_1: machine.REVIEW_WAIT,
    machine.REVIEW_2: machine.REVIEW_WAIT,
    machine.FIX_REVIEW: machine.CHECKS_WAIT,
    machine.FIX_CHECKS: machine.CHECKS_WAIT,
    machine.CONFLICT: machine.CHECKS_WAIT,
    machine.RERUN: machine.RERUN_WAIT,
    machine.ASK: machine.CHECKS_WAIT,
}
"""The longest wait of the machine for the result of a delivered job, from the start of the step (`machine._began`)."""
READING = frozenset({"not_read_yet", "read_failed", "read_throttled"})
"""The reader's reasons that end by its own next read; the others of `reads.READ_REASONS` last."""
RESTS = frozenset({machine.NO_CHANGE_YET, machine.PERSON_WAIT, machine.CHECKS_HELD, machine.TURN_OPEN, machine.SILENT})
"""The reasons nobody works behind: a draft without a change, a label that names a person, checks that turn green by
nothing, a turn that ended since the machine's last pass, and no reason at all."""
_JOB_REASONS = frozenset({None, *machine._BY_STEP.values(), machine.WORK_RUNNING}) - {
    machine.READY_PENDING,
    machine.RERUN_PENDING,
}
"""The reasons that only say that somebody works on the step's job: without that work the job rests."""


@dataclass(frozen=True)
class Live:
    """A running operation or session that works on the pull request."""

    by: str
    id: UUID
    since: datetime | None


@dataclass(frozen=True)
class Request:
    """The live merge request of the pull request."""

    running: bool
    since: datetime
    until: datetime | None


@dataclass(frozen=True)
class Session:
    """A session of the task that runs, or that a job or a pending operation names."""

    id: UUID
    main: bool
    state: str
    created_at: datetime
    reviews: bool
    moved: datetime | None = None
    began: datetime | None = None
    """When the hub received its newest `working` transition."""

    @property
    def runs(self) -> bool:
        return self.state not in store.QUIET


@dataclass(frozen=True)
class Pull:
    """What the hub keeps of one open pull request of the page."""

    head: str
    base: str = "develop"
    release: bool = False
    ready: bool = False
    """The list shows the state `ready`."""
    task: bool = True
    """An open task works on it."""
    leads: bool = True
    """The machine leads it for that task."""
    verdict: str | None = None
    """The hub's decision for exactly this head and state, None without one."""
    codes: frozenset[str] = frozenset()
    request: Request | None = None


def _at(value: object) -> datetime | None:
    """A time of the kept state, None for anything that is none."""
    try:
        found = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return found if found is not None and found.tzinfo is not None else None


def _after(at: datetime | None, bound: timedelta | None) -> datetime | None:
    return None if at is None or bound is None else at + bound


@dataclass(frozen=True)
class Next:
    """The answer (module docstring)."""

    kind: str
    step: str | None
    by: str | None = None
    id: UUID | None = None
    since: datetime | None = None
    until: datetime | None = None

    def json(self, now: datetime) -> dict[str, Any]:
        """The field `work` at the hub's time `now`: an order or a wait whose time ran out is `idle`."""
        overdue = self.until is not None and self.until < now
        rests = self.kind == IDLE or (overdue and self.kind in (ORDERED, WAITING))
        known = self.step is None or self.step in STEPS
        by = None if rests or self.by is None else self.by
        return {
            "kind": IDLE if rests else self.kind,
            "step": self.step if known else UNKNOWN,
            "unknown": None if known else str(self.step)[:64],
            "by": None if by is None else {"kind": by, "id": None if self.id is None else str(self.id)},
            "since": None if self.since is None else format_time(self.since),
            "until": None if self.until is None else format_time(self.until),
            "overdue": overdue,
        }


@dataclass(frozen=True)
class Kept:
    """The machine's kept state of the pull request, read without its strict form (`machine.State.of` refuses a word it
    does not know)."""

    value: Json

    @property
    def step(self) -> str:
        return str(self.value.get("step") or machine.START)

    @property
    def reason(self) -> str | None:
        found = self.value.get("wait_reason")
        return None if found is None else str(found)

    @property
    def order(self) -> Json | None:
        found = self.value.get("order")
        return found if isinstance(found, Mapping) else None

    @property
    def job(self) -> str | None:
        """The kind of the step's own job, None when the step has none (an older step's job may still be kept)."""
        order = self.order
        kind = None if order is None else str(order.get("kind"))
        return kind if kind is not None and machine.STEP_OF.get(kind, self.step) == self.step else None

    @property
    def since(self) -> datetime | None:
        return _at(self.value.get("since"))

    @property
    def delivered(self) -> datetime | None:
        return None if self.order is None else _at(self.order.get("delivered_at"))

    @property
    def began(self) -> datetime | None:
        """When the wait of the step began (`machine._began`)."""
        order = self.order
        own = order is not None and order.get("at") == self.value.get("since")
        return self.delivered if own else self.since


def _owners(pull: Pull) -> bool:
    """Only the owner's merge is missing (module docstring, 2)."""
    if pull.release:
        return pull.base == MAIN and (pull.ready or pull.verdict == "person")
    return pull.verdict == "person" or (bool(pull.codes) and pull.codes <= BY_A_PERSON)


def _working(live: Live, kept: Kept | None) -> Next:
    """Somebody works on it: the machine's step where the state is of this head, with the machine's bound of it."""
    if kept is None or kept.step in (machine.START, machine.CLOSED):
        return Next(RUNNING, WORK, live.by, live.id, live.since)
    if kept.job is not None:
        until = _after(kept.began, JOB_BOUNDS.get(kept.job)) if kept.delivered is not None else None
        return Next(RUNNING, kept.job, live.by, live.id, live.since, until)
    if kept.reason in (machine.REVIEW_RUNNING, machine.WORK_RUNNING):
        bound = machine.REVIEW_WAIT if kept.reason == machine.REVIEW_RUNNING else machine.FIX_WAIT
        return Next(RUNNING, kept.reason, live.by, live.id, live.since, _after(kept.since, bound))
    step = WORK if kept.step in machine.STEPS else kept.step
    return Next(RUNNING, step, live.by, live.id, live.since)


def _ordered(kept: Kept, session: Session | None, now: datetime) -> Next | None:
    """The job of the kept state while it is on its way (module docstring, 4); None without one, or once its session
    began its turn, ended or had `DELIVERY_BOUND` to begin it (`store._running`)."""
    order = kept.order
    if order is None:
        return None
    kind, at, delivered = str(order.get("kind")), _at(order.get("at")), kept.delivered
    if delivered is None:
        return Next(ORDERED, kind, HUB, None, at, _after(at, DELIVERY_BOUND))
    if session is None or session.state in ("stopped", "failed") or now - delivered >= DELIVERY_BOUND:
        return None
    if session.began is not None and session.began > delivered:
        return None
    return Next(ORDERED, kind, SESSION, session.id, at, delivered + DELIVERY_BOUND)


def _rerun(kept: Kept) -> Next:
    """The wait for a re-run: the hub's second start of a run its time limit ended, the hub's own re-run, whose newest
    claim the kept state does not name (no `until`), or the job `rerun`."""
    limited, own = _at(kept.value.get("limited_since")), _at(kept.value.get("rerun_since"))
    if limited is not None:
        return Next(WAITING, machine.RERUN_PENDING, HUB, None, limited, limited + machine.RERUN_WAIT)
    if own is not None:
        return Next(WAITING, machine.RERUN_PENDING, HUB, None, own)
    given = kept.delivered if kept.job == machine.RERUN else kept.began
    return Next(WAITING, machine.RERUN_PENDING, CHECKS, None, given, _after(given, machine.RERUN_WAIT))


def _wait(kept: Kept, pull: Pull, main: Session | None) -> Next:  # noqa: PLR0911 - one return per sort of reason
    """The wait the machine names for a head without an order on its way and without work (module docstring, 5, 6)."""
    reason, began = kept.reason, kept.began
    if kept.step == machine.ASKED:
        return Next(IDLE, machine.PERSON_ASKED, since=began, until=_after(began, machine.CHECKS_WAIT))
    if reason == machine.RERUN_PENDING:
        return _rerun(kept)
    if reason in (machine.OTHER_JOB, machine.TURN_OPEN) and main is not None and main.runs:
        return Next(WAITING, machine.OTHER_JOB, SESSION, main.id, kept.since)
    if reason in RESTS:
        since = _at(kept.value.get("silent_since")) if reason == machine.SILENT else kept.since
        held = reason == machine.CHECKS_HELD and kept.step == machine.CHECKS
        return Next(IDLE, reason, since=since, until=_after(began, machine.CHECKS_WAIT) if held else None)
    if reason in _JOB_REASONS:
        if kept.job is not None:
            return Next(IDLE, kept.job, since=began, until=_after(began, JOB_BOUNDS.get(kept.job)))
        return Next(IDLE, reason or (NOT_SEEN if kept.step in machine.STEPS else kept.step), since=kept.since)
    if reason == machine.MERGE_PENDING and pull.verdict == "blocked":
        return Next(IDLE, MERGE_BLOCKED, since=kept.since)
    waits: dict[str | None, tuple[str, datetime | None, timedelta | None]] = {
        machine.CHECKS_PENDING: (CHECKS, began, machine.CHECKS_WAIT),
        machine.LIGHT_MISSING: (HUB, began, machine.CHECKS_WAIT),
        machine.AUTO_FIX: (HUB, began, machine.AUTO_FIX_WAIT if kept.job is None else machine.FIX_WAIT),
        machine.CONFLICT_LIST: (HUB, began, machine.PREPARE_WAIT),
        machine.MERGE_UNKNOWN: (GITHUB, _at(kept.value.get("merge_since")), machine.MERGE_WAIT),
        machine.CHANGE_UNREAD: (HUB, kept.since, machine.CARRY_WAIT),
        machine.CARRY_PENDING: (HUB, kept.since, machine.CARRY_WAIT if kept.step == machine.OBSERVE else None),
        machine.REVIEW2_UNREAD: (HUB, kept.since, None),
        machine.READY_PENDING: (HUB, kept.since, None),
        machine.MERGE_PENDING: (HUB, kept.since, None),
        machine.OTHER_JOB: (HUB, kept.since, None),
        **dict.fromkeys(READING, (HUB, None, None)),
    }
    if reason not in waits:
        return Next(IDLE, reason, since=kept.since)  # a reason that lasts, or one this module does not know
    by, since, bound = waits[reason]
    return Next(WAITING, reason, by, None, since, _after(since, bound))


def _started(kept: Kept) -> Next:
    """The machine has no facts of the pull request (`machine.START`): the reader's reason."""
    reason = kept.value.get("start_reason")
    if reason in READING:
        return Next(WAITING, str(reason), HUB)
    return Next(IDLE, NOT_SEEN if reason is None else str(reason))


def derive(  # noqa: PLR0911 - one return per kind of state, in the order of the module docstring
    pull: Pull,
    state: Json | None,
    live: Live | None,
    now: datetime,
    *,
    given: Session | None = None,
    main: Session | None = None,
) -> Next:
    """What happens next on the pull request (module docstring): `state` the machine's kept state of it, `live` the work
    that runs on it, `given` the session its job was delivered to, `main` the task's main session while it runs."""
    kept = None if state is None else Kept(state)
    current = kept if kept is not None and kept.value.get("head") == pull.head else None
    if pull.request is not None:
        kind, step = (RUNNING, MERGE) if pull.request.running else (WAITING, MERGE_QUEUED)
        return Next(kind, step, HUB, None, pull.request.since, pull.request.until)
    if _owners(pull):
        return Next(OWNER, MERGE, PERSON)
    if live is not None:
        return _working(live, current)
    if pull.release and pull.verdict == "person":
        return Next(IDLE, RELEASE_MERGE)
    if not (pull.task and pull.leads):
        if pull.verdict == "merge":
            return Next(WAITING, machine.MERGE_PENDING, HUB)
        return Next(IDLE, NOT_LED if pull.task else NO_TASK)
    if kept is None:
        return Next(IDLE, NOT_SEEN)
    if kept.step == machine.HANDED_BACK:  # it keeps no head
        return _ordered(kept, given, now) or Next(IDLE, machine.HAND_BACK, since=kept.since)
    if kept.step == machine.START:
        return _started(kept)
    if current is None or kept.step == machine.CLOSED:
        return Next(WAITING, HEAD_UNREAD, HUB)
    return _ordered(kept, given, now) or _wait(kept, pull, main)


# ---------------------------------------------------------------------------------------------------- the statements

_LEADS = (
    "SELECT p.id, r.full_name, p.number, p.head_sha, p.base, p.release, l.id, l.wg_id, coalesce(l.leads, false),"
    " d.verdict, d.blockers, q.wg_id, q.state = 'running', q.created_at, q.lease_until"
    " FROM unnest(%(ids)s::uuid[]) AS i(id) JOIN hub.core_pull p ON p.id = i.id"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN LATERAL (SELECT t.id, t.wg_id, coalesce(m.state = 'on', false) AND "
    + store._TASK_LINK
    + " AS leads FROM hub.core_pull_task ct JOIN hub.task t ON t.id = ct.task_id"
    f" LEFT JOIN hub.task_mode m ON m.task_id = t.id AND m.mode = '{store.MODE}'"
    " WHERE ct.repo_id = p.repo_id AND ct.number = p.number AND t.state <> 'closed'"
    " AND (ct.source = 'title' OR ct.role = ANY(%(roles)s))"
    " ORDER BY 3 DESC, coalesce(t.id = p.responsible_task, false) DESC, t.id DESC LIMIT 1) l ON true"
    " LEFT JOIN hub.core_pull_decision d ON d.repo_id = p.repo_id AND d.number = p.number"
    " AND d.assessed_sha = p.head_sha AND d.source_changed_at IS NOT DISTINCT FROM p.changed_at"
    " LEFT JOIN hub.merge_request q ON q.org_id = p.org_id AND q.repo IN (r.full_name, lower(r.full_name))"
    " AND q.number = p.number AND q.state IN ('queued', 'running')"
)
"""The pull requests of the page with the task that works on each - the one the machine leads it for first, in the order
of `store.SOLE` -, the hub's decision on exactly its present state and its live merge request."""
_DROPPED = ("carry", "scope", "writes", "wait_read", "start_read", "reran", "limited")
"""The parts of a kept state this module does not read."""
_STATES = (
    "SELECT tm.task_id, (d.state - 'others') - %(dropped)s::text[],"
    " (SELECT jsonb_object_agg(o.key, o.value - %(dropped)s::text[]) FROM jsonb_each(CASE"
    " WHEN jsonb_typeof(d.state -> 'others') = 'object' THEN d.state -> 'others'"
    " ELSE '{}'::jsonb END) o WHERE jsonb_typeof(o.value) = 'object')"
    " FROM hub.task_mode tm CROSS JOIN LATERAL (SELECT tm.driver_state || '{}'::jsonb AS state OFFSET 0) d"
    f" WHERE tm.task_id = ANY(%(tasks)s) AND tm.mode = '{store.MODE}' AND tm.state = 'on'"
)
"""The kept states of the tasks. Each is unpacked once (`OFFSET 0`): a state of many pull requests is stored compressed,
and every expression that names the column would unpack it again."""
_OPERATIONS = (
    "SELECT k.task, o.id, o.session_id, o.type, o.created_at, coalesce(o.started_at, o.created_at)"
    " FROM unnest(%(tasks)s::uuid[]) AS k(task) CROSS JOIN LATERAL (SELECT * FROM hub.operation x"
    " WHERE x.task_id = k.task AND x.state IN ('accepted', 'executing')) o"
)
"""The pending operations of the tasks (`openpulls.store.PENDING_OPERATIONS`), as literals so that the partial index
`operation_task_running` serves it: a task keeps thousands of ended ones."""
_SESSIONS = (
    "SELECT s.task_id, s.id, s.depth = 0, s.state, s.created_at,"
    " coalesce(s.agent_profile ->> 'name' = 'review', false),"
    " (SELECT t.at FROM hub.session_transition t WHERE t.session_id = s.id ORDER BY t.seq DESC LIMIT 1),"
    " (SELECT max(t.received_at) FROM hub.session_transition t WHERE t.session_id = s.id AND t.state = 'working')"
    " FROM (SELECT x.* FROM unnest(%(tasks)s::uuid[]) AS k(task) JOIN hub.session x ON x.task_id = k.task"
    " AND x.state NOT IN ('stopped', 'failed') WHERE x.state <> ALL(%(quiet)s) UNION ALL"
    " SELECT x.* FROM hub.session x WHERE x.id = ANY(%(named)s) AND x.task_id = ANY(%(tasks)s)"
    " AND x.state = ANY(%(quiet)s)) s"
)
"""The sessions of the tasks that run, through the partial index `session_task_live`, and those a job or a pending
operation names, by their key; each with its newest state change and its newest `working` one."""
_WRITTEN = (
    "SELECT k.task, w.session_id, w.full_name, w.number, w.at, w.reads FROM unnest(%(tasks)s::uuid[]) AS k(task)"
    " CROSS JOIN LATERAL (SELECT ct.session_id, r.full_name, ct.number, ct.at, ct.role = ANY(%(reading)s) AS reads"
    " FROM hub.core_pull_task ct JOIN hub.core_repo r ON r.id = ct.repo_id WHERE ct.task_id = k.task"
    " AND (ct.role = ANY(%(writing)s) OR (ct.role = ANY(%(reading)s) AND ct.session_id = ANY(%(reviews)s)))"
    " ORDER BY ct.at DESC, ct.id DESC LIMIT 1000) w"
)
"""What the sessions of a task wrote, and what its reviews that run read (`store._WRITTEN`), the newest first."""
STATEMENTS = (_LEADS, _STATES, _OPERATIONS, _SESSIONS, _WRITTEN)
Operation = tuple[UUID, UUID, str, datetime, datetime]
"""A pending operation: its ID, its session, its type, when it was requested and when it started."""


@dataclass(frozen=True)
class Task:
    """What the hub keeps of a task that works on a pull request of the page."""

    state: Json
    others: Mapping[str, Json]
    operations: Sequence[Operation] = ()
    sessions: Mapping[UUID, Session] | None = None
    written: Sequence[store.Touch] = ()
    read: Mapping[UUID, str] | None = None

    def of(self, repo: str, number: int) -> Json | None:
        """The machine's kept state of the pull request, also a hand-back that names it."""
        found = [
            state
            for state in (self.state, *self.others.values())
            if state.get("repo") == repo and state.get("number") == number
        ]
        return next((state for state in found if state.get("step") != machine.HANDED_BACK), found[0] if found else None)

    def main(self) -> Session | None:
        """The task's main session while it runs."""
        running = [session for session in (self.sessions or {}).values() if session.main and session.runs]
        return max(running, key=lambda session: session.created_at, default=None)

    def lives(self) -> list[tuple[str | None, Live]]:
        """The task's running work, each with the pull request it works on by the machine's own rule (`store.Touches`;
        None: the hub cannot tell), the most telling first: a test run, another operation, a review, another subagent,
        the main session; of one sort the newest."""
        sessions = self.sessions or {}
        subagents = {
            session.id: store.Subagent(session.created_at, session.runs, session.reviews, session.moved)
            for session in sessions.values()
            if not session.main
        }
        given = store._given({**self.state, store.OTHERS: dict(self.others)})
        touches = store.Touches([*self.written, *given], subagents, self.read)
        found: list[tuple[int, datetime, str | None, Live]] = []
        for ident, session, kind, at, since in self.operations:
            test = kind == "test.run"
            pull = None if kind in store.HEAD_WRITES else touches.on(session, at)
            found.append((0 if test else 1, at, pull, Live(TEST_RUN if test else OPERATION, ident, since)))
        for item in sessions.values():
            if item.runs:
                reviews = not item.main and touches.reviews(item.id)
                live = Live(REVIEW if reviews else SESSION, item.id, item.moved)
                rank = 4 if item.main else 2 if reviews else 3
                found.append((rank, item.created_at, touches.on(item.id, None), live))
        found.sort(key=lambda item: item[1], reverse=True)
        return [(pull, live) for _rank, _at, pull, live in sorted(found, key=lambda item: item[0])]

    def alone(self) -> bool:
        """The hub knows one open pull request of the task at most, so work it can tie to none is that one's."""
        states = [self.state, *self.others.values()]
        named = {
            store.key_of(str(state.get("repo")), state["number"])
            for state in states
            if state.get("number") is not None and state.get("step") != machine.CLOSED
        }
        return len(named | {touch.pull for touch in self.written}) <= 1


def _named_sessions(states: Collection[Json]) -> set[UUID]:
    """The sessions the jobs of the kept states were delivered to."""
    orders = [state.get("order") for state in states]
    return {UUID(order["session_id"]) for order in orders if isinstance(order, Mapping) and order.get("session_id")}


def _tasks(connection: Connection, tasks: Sequence[UUID]) -> dict[UUID, Task]:
    """What the hub keeps of the tasks, each statement once for all of them."""
    if not tasks:
        return {}
    found = {task: Task({}, {}) for task in tasks}
    for task, state, others in connection.execute(_STATES, {"tasks": list(tasks), "dropped": list(_DROPPED)}):
        found[task] = Task(state or {}, others or {})
    operations: dict[UUID, list[Operation]] = {}
    for task, *values in connection.execute(_OPERATIONS, {"tasks": list(tasks)}):
        operations.setdefault(task, []).append((values[0], values[1], values[2], values[3], values[4]))
    named = {operation[1] for items in operations.values() for operation in items}
    for item in found.values():
        named |= _named_sessions([item.state, *item.others.values()])
    sessions: dict[UUID, dict[UUID, Session]] = {}
    asked = {"tasks": list(tasks), "quiet": list(store.QUIET), "named": sorted(named)}
    for task, *values in connection.execute(_SESSIONS, asked):
        sessions.setdefault(task, {})[values[0]] = Session(*values)
    busy = [task for task in tasks if operations.get(task) or any(s.runs for s in sessions.get(task, {}).values())]
    written: dict[UUID, list[store.Touch]] = {}
    read: dict[UUID, dict[UUID, str]] = {}
    if busy:
        reviews = [s.id for task in busy for s in sessions.get(task, {}).values() if s.reviews]
        roles = {"writing": list(store.WRITING_ROLES), "reading": list(store.READING_ROLES)}
        for task, session, repo, number, at, reads_it in connection.execute(
            _WRITTEN, {"tasks": busy, "reviews": reviews, **roles}
        ):
            pull = store.key_of(str(repo), int(number))
            if reads_it:
                read.setdefault(task, {}).setdefault(session, pull)  # the newest first
            else:
                written.setdefault(task, []).append(store.Touch(session, pull, at))
    return {
        task: replace(
            item,
            operations=operations.get(task, []),
            sessions=sessions.get(task, {}),
            written=written.get(task, []),
            read=read.get(task, {}),
        )
        for task, item in found.items()
    }


def read(
    connection: Connection, pulls: Mapping[str, bool], wgs: Collection[str], now: datetime
) -> dict[str, dict[str, Any]]:
    """The field `work` of every pull request of a page (module docstring), by its ID: `pulls` names each with whether
    the list shows it `ready`, `wgs` the workgroups the caller reads."""
    if not pulls:
        return {}
    params = {"ids": [UUID(ident) for ident in pulls], "roles": list(store.WRITING_ROLES)}
    rows = connection.execute(_LEADS, params).fetchall()
    seen = {row[6] for row in rows if row[6] is not None and str(row[7]) in wgs}
    tasks = _tasks(connection, sorted(seen))
    lives = {ident: task.lives() for ident, task in tasks.items()}
    found: dict[str, dict[str, Any]] = {}
    for ident, repo, number, head, base, release, task_id, _wg, leads, verdict, codes, *request in rows:
        merges = request[1] is not None and str(request[0]) in wgs
        pull = Pull(
            head=str(head),
            base=str(base),
            release=bool(release),
            ready=pulls[str(ident)],
            task=task_id is not None,
            leads=bool(leads),
            verdict=verdict,
            codes=frozenset(codes or ()),
            request=Request(request[1], request[2], request[3]) if merges else None,
        )
        task = tasks.get(task_id)
        if task_id is not None and task is None and not (merges or _owners(pull)):
            found[str(ident)] = Next(HIDDEN, None).json(now)
            continue
        state, live, given, main = None, None, None, None
        if task is not None:
            state, main = task.of(str(repo), int(number)), task.main()
            here = {store.key_of(str(repo), int(number)), *([None] if task.alone() else [])}
            live = next((item for on, item in lives[task_id] if on in here), None)
            session = _named_sessions([] if state is None else [state])
            given = (task.sessions or {}).get(next(iter(session))) if session else None
        found[str(ident)] = derive(pull, state, live, now, given=given, main=main).json(now)
    return found
