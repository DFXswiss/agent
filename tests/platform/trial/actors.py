"""The people, devices and sessions of a trial, through the hub's own routes.

A task has one main session on one of the two devices. It publishes the task's pull requests one after another and then
rests. Its device asks `GET /v1/device/notices` every `Times.poll` seconds and at once after a hint, reports each job as
delivered, and the session does what the job's text says: with several open pull requests it hands a review and a fix to
a session of its own and merges the base itself (`agent_hub.coordinator.texts`). A review ends in a review record
(`review.verdict`), a fix in a push.

Simplifications, each named in the result (`SIMPLIFIED`): a change on GitHub reaches the hub as an entry in the
reader's queue, without the stored delivery of the webhook relay; sessions run no program, only their transitions and
what they do at GitHub and at the hub exist; how long each step takes is a range of `Times`, no measurement.
"""

from __future__ import annotations

import random
import time
import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.coordinator import machine
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.profiles.model import BUILTIN
from agent_hub.pulls.queue import QUEUE, Key
from agent_hub.sessions.prompts import PLATFORM_TURN
from agent_hub.stream import publish
from tests.platform.hub.conftest import uuid7
from tests.platform.hub.contexts.support import INVOLVED
from tests.platform.hub.operations.support import tag
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.outbox.support import item
from tests.platform.hub.seeding import seeding
from tests.platform.trial.driver import Driver
from tests.platform.trial.github import DEFAULT, REPO, GitHub, Pull, Repo, Run
from tests.platform.trial.process import HubProcess

SIMPLIFIED = (
    "a change on GitHub reaches the hub as an entry of the reader's queue; the webhook relay and the mirror's rows are"
    " left out",
    "the passes due within a second run at once on threads of one Python process, so their times hold each other's;"
    " with one worker nothing shows that only two passes at once can show",
    "a person's instruction is only its turn of the main session, without the prompt's own delivery",
    "sessions run no program: only their transitions, their records and their pushes exist",
    "the times of turns, reviews, fixes and checks are assumed ranges, not measurements",
    "the review results are planned per pull request, no text is reviewed",
)
Range = tuple[float, float]
STARTUP = ("requested", "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering")
LIVE = ("working", "idle", "suspended")
"""The states of a session that can take a job."""
SHARED_FILE = "src/trial/shared.py"
MIGRATIONS = "src/agent_hub/db/migrations"
FIRST_MIGRATION = 20261123080000
"""The ID every migration of a trial takes first (`Plan.migration`)."""
CAPACITY = {
    "vm_memory_budget_mib": 262144,
    "vm_memory_used_mib": 0,
    "memory_free_mib": 200000,
    "pool_ready": 4,
}


@dataclass(frozen=True)
class Times:
    """How long each step takes, in seconds, drawn evenly from its range."""

    publish: Range = (120, 600)
    turn: Range = (60, 300)
    review: Range = (600, 1500)
    fix: Range = (600, 2400)
    conflict: Range = (180, 600)
    light: Range = (180, 480)
    quick: Range = (10, 40)
    webhook: Range = (1, 3)
    start: Range = (60, 180)
    poll: float = 60
    heartbeat: float = 30
    sample: float = 60


@dataclass(frozen=True)
class Plan:
    """What happens to one pull request: how many rounds of findings each review run brings, and whether it changes
    the file every pull request with `shared` changes."""

    rounds: Mapping[int, int] = field(default_factory=dict)
    shared: bool = False
    migration: bool = False
    """It adds a migration; every one of a trial takes the same ID first, so all but the first merged must rename it."""


@dataclass
class Work:
    """One planned pull request and what became of it; the times are virtual seconds since the start."""

    name: str
    task: str
    plan: Plan
    number: int = 0
    published: float | None = None
    started: dict[int, float] = field(default_factory=dict)
    """When the first reviewer of each run began."""
    reviewed: list[tuple[float, int, str, str]] = field(default_factory=list)
    """Each accepted record: its time, run, head and result."""
    pushed: list[tuple[float, str, str]] = field(default_factory=list)
    """Each new head after the first: its time, why, and the head."""
    ended: float | None = None
    outcome: str | None = None
    orders: Counter[str] = field(default_factory=Counter)
    busy: Counter[str] = field(default_factory=Counter)
    waits: Counter[str] = field(default_factory=Counter)
    """Virtual seconds per named reason, as sampled."""
    unnamed: float = 0
    longest_unnamed: float = 0
    history: list[str] = field(default_factory=list)
    text: int = 0
    migration: str | None = None
    """The file of its migration now (`Plan.migration`)."""
    given: Counter[tuple[str, str]] = field(default_factory=Counter)
    """How often each kind of job was delivered for each head."""
    reviewing: list[tuple[int, str]] = field(default_factory=list)
    """The run and the head of each review that runs."""
    doubled: list[str] = field(default_factory=list)
    """Each review that began while one of the same run and head still ran."""

    @property
    def open(self) -> bool:
        return self.published is not None and self.ended is None


@dataclass
class Session:
    id: str
    task: str
    device: Actor
    state: str = "working"
    open: int = 0
    """The pieces of work of the turn that runs; the session rests once there is none."""
    parent: str | None = None


@dataclass
class Task:
    id: str
    index: int
    main: str | None = None
    works: list[Work] = field(default_factory=list)
    sessions: int = 1
    turns: int = 0
    helpers: int = 0
    most_active: int = 0
    """The most pull requests of the task somebody worked on at once."""
    person_leads: bool = False
    """A person switched the working mode off: until it is on again the person leads."""

    @property
    def id_key(self) -> str:
        """The task's name in the draws: the same for one seed, while its ID need not be."""
        return f"t{self.index + 1}"


class _Hints(publish.MemoryPublisher):
    """The publisher of the trial: it keeps no frame and tells the devices of the hub's hints."""

    def __init__(self, told: Callable[[str], None]) -> None:
        super().__init__()
        self._told = told

    def publish(self, item: publish.Published) -> None:
        if item.frame == NOTICE_HINT and item.audience.kind == "device":
            self._told(str(item.audience.id))


def task_id(at: datetime, index: int, rng: random.Random) -> str:
    """A UUIDv7 whose first eight digits differ from those of every other task: a title names a task by them."""
    millis = int((at - timedelta(seconds=70 * (index + 1))).timestamp() * 1000)
    value = (millis << 80) | (0x7 << 76) | (rng.getrandbits(12) << 64) | (0b10 << 62) | rng.getrandbits(62)
    return str(uuid.UUID(int=value))


def body_of(name: str) -> str:
    """A pull request text that keeps the rules of `CONTRIBUTING.md`."""
    return (
        f"**EN:** Changes the invented file of {name}.\n\n**DE:** Ändert die erfundene Datei von {name}.\n\n"
        "## Production impact\n"
        "- Running processes: none - no process reads the invented file\n"
        "- Customers and partners: none - nobody uses the invented file\n"
        "- Data changes: none - the change touches no table\n"
        "- Deploy concerns: none - it deploys with the usual release\n"
        "- Who has to act after the merge: nobody - the change needs no step\n\n"
        "## Depends on\n"
        "- Companion PRs: none - the change stands alone\n"
        "- PRs touching the same files or functions: none - no other one changes the file\n"
        "- Merge order: none - it can merge at any time\n"
    )


class Crew:
    """Every actor of a trial (module docstring)."""

    def __init__(
        self, seed: int, driver: Driver, github: GitHub, process: HubProcess, *, times: Times, author: str
    ) -> None:
        self.seed = seed
        self.driver = driver
        self.github = github
        self.process = process
        self.times = times
        self.author = author
        self.repo: Repo = github.repos[REPO.lower()]
        self.tasks: dict[str, Task] = {}
        self.sessions: dict[str, Session] = {}
        self.works: dict[int, Work] = {}
        self.planned: list[Work] = []
        self.drawn: Counter[str] = Counter()
        self.lost: set[str] = set()
        """The devices without a connection."""
        self.routes: dict[str, list[float]] = {}
        self.refused: Counter[str] = Counter()
        self.other_notices: Counter[str] = Counter()
        self.samples: list[int] = []
        self.checks_end: Callable[[Repo, Run], str] = lambda _repo, _run: "success"
        self.deliveries: Callable[[int], list[float]] = lambda number: [
            self.draw(f"webhook/{number}", self.times.webhook)
        ]
        """After how many seconds each delivery of a change of a pull request reaches the hub; none when it is lost."""
        self._repo_id: UUID | None = None
        self._asked: set[str] = set()
        github.on_run = self.run_started
        github.on_change = self.webhook
        process.published = _Hints(self.hinted)
        publish.set_publisher(process.published)

    def draw(self, key: str, span: Range) -> float:
        """A duration of `span` that depends only on the seed, `key` and how often it was asked for `key`."""
        self.drawn[key] += 1
        return random.Random(f"{self.seed}/{key}/{self.drawn[key]}").uniform(*span)

    def note(self, work: Work, text: str) -> None:
        work.history.append(f"{self.driver.clock.elapsed() / 60:.1f}m {text}")

    @property
    def devices(self) -> tuple[Actor, Actor]:
        return self.process.desk.scene.device, self.process.desk.scene.other_device

    # --- the begin ---

    def begin(self, plans: list[list[Plan]]) -> None:
        """Every task with its main session, and the loops of the devices."""
        rng = random.Random(f"{self.seed}/tasks")
        for index, planned in enumerate(plans):
            task = Task(task_id(self.driver.clock(), index, rng), index)
            self.tasks[task.id] = task
            self._task_rows(task)
            for place, plan in enumerate(planned):
                work = Work(f"t{index + 1}p{place + 1}", task.id, plan)
                task.works.append(work)
                self.planned.append(work)
            # after the first passes of the jobs: a hub in use has long listed the repository
            self.driver.after(self.draw(task.id_key, (180, 300)), "publish", partial(self.publish, task, 0))
        for place, device in enumerate(self.devices):
            self.driver.every(self.times.heartbeat, "heartbeat", partial(self.heartbeat, device))
            first = 5 + place * self.times.poll / 2
            self.driver.every(self.times.poll, "poll", partial(self.poll, device), first)
        self.github.pushed(self.repo, DEFAULT)

    def _task_rows(self, task: Task) -> None:
        desk, scene, now = self.process.desk, self.process.desk.scene, self.driver.clock()
        device = self.devices[task.index % 2]
        session = str(uuid.UUID(task_id(now, 100_000 + task.index, random.Random(f"{self.seed}/{task.index}"))))
        desk.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)",
            *(task.id, desk.org, desk.wg, scene.writer.id, now, now, now),
        )
        desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 0, 'prompt_delivering', %s)",
            *(session, task.id, desk.org, desk.wg, scene.writer.id, device.id, now),
        )
        self._known(Session(session, task.id, device, open=1), main=True)
        # the hub tells by the transition whose prompt a turn began with: here the person's, so no reason
        desk.transition(session, "working", device=device)

    def _known(self, session: Session, *, main: bool = False) -> None:
        self.sessions[session.id] = session
        self.process.desk.scene.sessions[session.id] = (session.task, self.process.desk.wg)
        if main:
            self.tasks[session.task].main = session.id

    def main_of(self, task: Task) -> Session | None:
        found = None if task.main is None else self.sessions[task.main]
        return found if found is not None and found.state in LIVE else None

    def work_begins(self, session: Session) -> None:
        """A turn a prompt of the platform began; a suspended session is resumed first."""
        if session.state == "working":
            return
        if session.state == "suspended":
            self.process.desk.transition(session.id, "resuming", device=session.device)
        self.process.desk.transition(session.id, "working", PLATFORM_TURN, device=session.device)
        session.state = "working"
        self.tasks[session.task].turns += 1

    def crash(self, task: Task, why: str) -> None:
        """The main session ends without a word; its device then stops the sessions it started, as the runner does
        (`agent_runner.subagents.turns.Turns.parent_ended`)."""
        session = self.main_of(task)
        if session is None:
            return
        self.process.desk.transition(session.id, "failed", "agent_exited", device=session.device)
        session.state = "failed"
        for helper in self.sessions.values():
            if helper.parent == session.id and helper.state == "working":
                self.process.desk.transition(helper.id, "stopped", device=helper.device)
                helper.state = "stopped"
        for work in task.works:
            if work.open:
                self.note(work, f"the main session crashed {why}")

    # --- publishing ---

    def publish(self, task: Task, place: int) -> None:
        """The main session opens its next pull request as a draft; without a live session it waits for the next."""
        session = self.main_of(task)
        if session is None or session.device.id in self.lost:
            self.driver.after(120, "publish", lambda: self.publish(task, place))
            return
        work = task.works[place]
        branch = f"trial/{work.name}"
        self.repo.branches[branch] = self.repo.branches[DEFAULT]
        self.repo.push(branch, self._change(work), f"Change the invented file of {work.name}.", self.author)
        title = f"{task.id[:8]} - Invented change {work.name}"
        pull = self.github.open_pull(self.repo, branch, title, body_of(work.name), self.author)
        work.number, work.published = pull.number, self.driver.clock.elapsed()
        self.works[pull.number] = work
        self.note(work, f"published #{pull.number}")
        self.created(session, REPO, pull.number)
        self.told(work, "published")
        if place + 1 < len(task.works):
            again = self.draw(f"{task.id_key}/publish", self.times.publish)
            self.driver.after(again, "publish", lambda: self.publish(task, place + 1))
        else:
            self.driver.after(self.draw(task.id_key, self.times.turn), "turn", lambda: self.finished(session))

    def told(self, work: Work, what: str) -> None:
        """Something of `work` ended that a session leading itself would act on (`selfled.SelfLed`); while the hub
        leads, its jobs say what comes next."""

    def created(self, session: Session, repo: str, number: int) -> None:
        """The device's report of the creation: the operation `github.create_pull_request` with its end, then who took
        part, which tells the hub whose task published the pull request (`agent_hub.contexts.involvement`)."""
        device, ops = session.device, self.process.ops
        body = ops.request(session.id, "github.create_pull_request", device=device)
        operation = body["operation_id"]
        self._post(device, "/v1/device/operations", body)
        seq = ops.outbox.position(device) + 1
        event = ops.scene.wg_event(device, "operation.result", ref=operation)
        step = {"operation_id": operation, "at": ops.outbox.now()}
        done = {**step, "state": "succeeded", "result_event_id": event["header"]["id"]}
        items = [
            item(seq, "operation_transition", {**step, "state": "executing"}),
            ops.outbox.event(seq + 1, event),
            item(seq + 2, "operation_transition", done),
        ]
        self._post(device, "/v1/device/outbox", {"items": items})
        involved = {
            "session_id": session.id,
            "operation_id": operation,
            "epoch": 1,
            "tag": tag(f"pull-{number}" if repo == REPO else f"{repo}-{number}"),
            "role": "created",
            "sealed": INVOLVED,
            "pull": {"repo": repo, "number": number},
        }
        self._post(device, "/v1/device/pr-involvement", involved)

    def _post(self, device: Actor, path: str, body: Mapping[str, Any]) -> None:
        client = self.process.fleet.client(device)
        answer = self._timed(f"POST {path}", lambda: client.post(path, json=body))
        found = [one for one in answer.json().get("results", ()) if one["status"] != "ok"]
        if answer.status_code != 200 or found:
            self.refused[f"{path} {answer.status_code} {found or answer.text[:200]}"] += 1

    def _change(self, work: Work) -> dict[str, str | None]:
        """The next text of the files a pull request changes."""
        work.text += 1
        own = "".join(f"STEP_{step} = {step}\n" for step in range(1, work.text + 1))
        found: dict[str, str | None] = {f"src/trial/{work.name}.py": own}
        if work.plan.shared and work.text == 1:
            held = self.repo.commits[self.repo.branches[f"trial/{work.name}"]].files[SHARED_FILE]
            found[SHARED_FILE] = f"{held}{work.name.upper()} = 1\n"
        if work.plan.migration and work.migration is None:
            found |= self._migration(work, FIRST_MIGRATION)
        return found

    @staticmethod
    def _migration(work: Work, ident: int) -> dict[str, str | None]:
        """The migration of `work` under the ID `ident`, in place of the one it has."""
        before, work.migration = work.migration, f"{MIGRATIONS}/{ident}_{work.name}.sql"
        gone: dict[str, str | None] = {} if before is None else {before: None}
        return {**gone, work.migration: "SELECT 1;\n"}

    # --- devices ---

    def heartbeat(self, device: Actor) -> None:
        if device.id not in self.lost:
            self.process.desk.online(device, CAPACITY)

    def hinted(self, device_id: str) -> None:
        """A hint of the hub: the device asks a second later, once for any number of hints."""
        if device_id in self._asked:
            return
        self._asked.add(device_id)

        def ask() -> None:
            self._asked.discard(device_id)
            for device in self.devices:
                if device.id == device_id:
                    self.poll(device)

        self.driver.after(1, "hinted", ask)

    def _timed(self, route: str, call: Callable[[], Any]) -> Any:
        began = time.perf_counter()
        answer = call()
        self.routes.setdefault(route, []).append(time.perf_counter() - began)
        return answer

    def poll(self, device: Actor) -> None:
        if device.id in self.lost:
            return
        self._new_sessions(device)
        client = self.process.fleet.client(device)
        answer = self._timed("GET /v1/device/notices", lambda: client.get("/v1/device/notices"))
        if answer.status_code != 200:
            self.refused[f"notices {answer.status_code}"] += 1
            return
        for notice in answer.json()["notices"]:
            if notice["kind"] == "coordinator":
                self.take(device, notice)
            else:
                self.other_notices[notice["kind"]] += 1

    def _new_sessions(self, device: Actor) -> None:
        """The main sessions the hub started on the device since: each starts and begins to work."""
        rows = self.process.rows(
            "SELECT id::text, task_id::text FROM hub.session WHERE device_id = %s AND state = ANY(%s) AND depth = 0",
            *(device.id, list(STARTUP)),
        )
        for ident, task in rows:
            if ident in self.sessions or task not in self.tasks:
                continue
            session = Session(ident, task, device, state="starting", open=1)
            self._known(session, main=True)
            self.tasks[task].sessions += 1
            for work in self.tasks[task].works:
                if work.open:
                    self.note(work, "the hub started a main session")
            span = self.draw(f"{self.tasks[task].id_key}/start", self.times.start)
            self.driver.after(span, "start", partial(self._up, session))

    def _up(self, session: Session) -> None:
        self.process.desk.transition(session.id, "prompt_delivering", device=session.device)
        self.process.desk.transition(session.id, "working", PLATFORM_TURN, device=session.device)
        session.state = "working"
        self.tasks[session.task].turns += 1
        span = self.draw(f"{self.tasks[session.task].id_key}/turn", self.times.turn)
        self.driver.after(span, "turn", lambda: self.finished(session))

    # --- turns ---

    def finished(self, session: Session) -> None:
        """One piece of work of the turn is done; the last one ends the turn."""
        if session.state != "working":
            return
        session.open -= 1
        if session.open <= 0:
            session.open = 0
            self.process.desk.transition(session.id, "idle", device=session.device)
            session.state = "idle"

    def take(self, device: Actor, notice: Mapping[str, Any]) -> None:
        """A prompt of the coordinator: reported as delivered, then each of its jobs is done."""
        session = self.sessions.get(notice["session_id"])
        if session is None or session.state not in LIVE:
            self.refused["no such session"] += 1
            return
        orders = self._orders(session.task, set(notice["covers"]))
        body = {
            "kind": notice["kind"],
            "outcome": "delivered",
            "session_id": session.id,
            "covers": notice["covers"],
        }
        client = self.process.fleet.client(device)
        path = f"/v1/device/notices/{notice['id']}"
        answer = self._timed("POST /v1/device/notices/{id}", lambda: client.post(path, json=body))
        if answer.status_code != 200:
            self.refused[f"delivery {answer.status_code}"] += 1
            return
        self.work_begins(session)
        if not orders:  # a job of a pull request the hub does not coordinate: the session reads it, no more
            self.other_notices["job without a pull request of the trial"] += 1
            session.open += 1
            span = self.draw(f"{self.tasks[session.task].id_key}/turn", self.times.turn)
            self.driver.after(span, "turn", lambda: self.finished(session))
        for number, order in orders:
            work = self.works[number]
            work.orders[order.kind] += 1
            work.given[(order.kind, order.head)] += 1
            self.note(work, f"job {order.kind}{'' if order.reason is None else f' ({order.reason})'} delivered")
            session.open += 1
            span = self.draw(f"{work.name}/turn", self.times.turn)
            self.driver.after(span, "turn", partial(self.act, session, work, order))

    def _orders(self, task: str, covers: set[str]) -> list[tuple[int, machine.Order]]:
        return [
            (state.number, state.order)
            for state in self.states(task)
            if state.order is not None
            and state.number is not None
            and (state.repo or "").lower() == REPO.lower()
            and str(state.order.id) in covers
        ]

    def states(self, task: str) -> list[machine.State]:
        rows = self.process.rows(
            "SELECT driver_state FROM hub.task_mode WHERE task_id = %s AND mode = 'coordinator'", task
        )
        return [] if not rows or rows[0][0] is None else states_of(rows[0][0])

    def act(self, session: Session, work: Work, order: machine.Order) -> None:
        """What the session does with a job once it has read it (`agent_hub.coordinator.texts`)."""
        if session.state != "working":
            self.note(work, f"job {order.kind} lost with its session")
            return
        if not work.open:
            self.finished(session)
            return
        if order.kind in (machine.REVIEW_1, machine.REVIEW_2):
            self.review(session, work, 1 if order.kind == machine.REVIEW_1 else 2, order.head)
        elif order.kind in (machine.FIX_REVIEW, machine.FIX_CHECKS):
            self.fix(session, work, order.kind)
        elif order.kind == machine.CONFLICT:
            span = self.draw(f"{work.name}/conflict", self.times.conflict)
            work.busy["conflict"] += 1
            self.driver.after(span, "conflict", lambda: self.merged_base(session, work))
            return  # the main session merges the base itself: its turn goes on
        elif order.kind == machine.CLOSING:
            self.ready(work)
        elif order.kind == machine.ASK:
            self.decide(session, work, order)
        elif order.kind == machine.RERUN:
            head = self.repo.head_of(self.repo.pulls[work.number])
            for run in list(self.repo.runs.values()):
                if run.sha == head and run.conclusion not in (None, "success"):
                    self.github.rerun(self.repo, run)
                    self.note(work, f"the session started {run.file} again")
        else:  # `hand_back`, `write_back`: the session of a trial does nothing for them, and the result names them
            self.other_notices[f"job {order.kind} without an action"] += 1
        self.finished(session)

    def decide(self, session: Session, work: Work, order: machine.Order) -> None:
        """The hub stopped and leaves the next step to the session, which repeats what is missing."""
        if order.reason == machine.NO_VERDICT:
            self.review(session, work, order.run or 1, order.head)
        elif order.reason == machine.NOT_MERGED:
            self.ready(work)
        else:
            self.fix(session, work, f"ask ({order.reason})")

    def ready(self, work: Work) -> None:
        """Ready, which the platform grants a session only with both reviews of exactly this head clean (ADR-1298)."""
        pull = self.repo.pulls[work.number]
        clean = {one[1] for one in work.reviewed if one[2] == self.repo.head_of(pull) and one[3] == "clean"}
        if pull.draft and clean == {1, 2}:
            self.github.set_draft(self.repo, pull, False, self.author)
            self.note(work, "the session made it Ready")

    def helper(self, parent: Session, profile: str) -> Session:
        """A session the main session starts for one job."""
        now = self.driver.clock()
        ident = str(uuid7(now))
        with seeding(self.process.pool) as connection:
            connection.execute(
                "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth,"
                " state, created_at, agent_profile) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1,"
                " 'working', %s, %s FROM hub.session WHERE id = %s",
                (ident, now, Jsonb(BUILTIN[profile].as_json()), parent.id),
            )
        found = Session(ident, parent.task, parent.device, open=1, parent=parent.id)
        self._known(found)
        self.tasks[parent.task].helpers += 1
        return found

    # --- reviews and fixes ---

    def review(self, parent: Session, work: Work, run: int, head: str) -> None:
        helper = self.helper(parent, "review")
        work.started.setdefault(run, self.driver.clock.elapsed())
        work.busy["review"] += 1
        self.note(work, f"Review {run} begins")
        live = [one for one in work.reviewing if one == (run, head)]
        if live:
            work.doubled.append(f"Review {run} of {head[:8]} began while one of the same head ran")
        work.reviewing.append((run, head))
        span = self.draw(f"{work.name}/review{run}", self.times.review)
        self.driver.after(span, "review", lambda: self.verdict(helper, work, run, head, 0))

    def _review_over(self, work: Work, run: int, head: str) -> None:
        work.busy["review"] -= 1
        work.reviewing.remove((run, head))

    def verdict(self, helper: Session, work: Work, run: int, head: str, tries: int) -> None:
        """The reviewer gives its record; a head the hub has not read yet is asked again a minute later."""
        if helper.state != "working":
            self._review_over(work, run, head)
            return
        if helper.device.id in self.lost:
            self.driver.after(60, "review", lambda: self.verdict(helper, work, run, head, tries))
            return
        planned = work.plan.rounds.get(run, 0)
        given = sum(one[1] == run and one[3] == "findings" for one in work.reviewed)
        findings = [{"class": "merge_blocker", "harm": "regression"}] if given < planned else []
        pull = self.repo.pulls[work.number]
        model = self.process.review2_model(REPO, pull.base) if run == 2 else None
        body = self.process.ops.request(helper.id, "review.verdict", device=helper.device)
        body["review_record"] = {
            "repo": REPO,
            "number": work.number,
            "head_sha": head,
            "run": run,
            "passes": 2,
            "models": [model] if model is not None else ["model-a", "model-b"],
            "findings": findings,
        }
        client = self.process.fleet.client(helper.device)
        answer = self._timed("POST /v1/device/operations", lambda: client.post("/v1/device/operations", json=body))
        if answer.status_code == 503 and tries < 5:
            self.driver.after(60, "review", lambda: self.verdict(helper, work, run, head, tries + 1))
            return
        told = answer.json() if answer.status_code == 200 else {}
        if (told.get("review_record") or {}).get("accepted"):
            result = "findings" if findings else "clean"
            work.reviewed.append((self.driver.clock.elapsed(), run, head, result))
            self.note(work, f"Review {run} recorded: {result}")
        else:
            why = told.get("review_record") or told.get("error_code") or answer.text[:200]
            self.refused[f"record {why}"] += 1
            self.note(work, f"Review {run} refused: {why}")
        self._review_over(work, run, head)
        self.finished(helper)
        self.told(work, "review")

    def fix(self, parent: Session, work: Work, kind: str) -> None:
        helper = self.helper(parent, "development")
        work.busy["fix"] += 1
        self.note(work, f"{kind} begins")
        span = self.draw(f"{work.name}/fix", self.times.fix)
        self.driver.after(span, "fix", lambda: self.push(helper, work, kind))

    def push(self, helper: Session, work: Work, why: str) -> None:
        work.busy["fix"] -= 1
        if helper.state != "working":
            return
        if work.open:
            branch = f"trial/{work.name}"
            changed = self._change(work)
            if machine.MIGRATIONS in why:
                changed |= self._migration(work, FIRST_MIGRATION + work.number)
            with self.github.lock:
                sha = self.repo.push(branch, changed, f"Fix {work.name}.", self.author)
                self.github.pushed(self.repo, branch)
            work.pushed.append((self.driver.clock.elapsed(), why, sha))
            self.note(work, f"pushed {sha[:8]} for {why}")
        self.finished(helper)
        self.told(work, "push")

    def merged_base(self, session: Session, work: Work) -> None:
        work.busy["conflict"] -= 1
        if session.state != "working":
            return
        pull = self.repo.pulls[work.number]
        if work.open and self.repo.conflicts(pull):
            with self.github.lock:
                sha = self.repo.take_base(pull, self.author)
                self.github.pushed(self.repo, pull.head)
            work.pushed.append((self.driver.clock.elapsed(), "conflict", sha))
            self.note(work, f"merged the base: {sha[:8]}")
        self.finished(session)
        self.told(work, "push")

    # --- GitHub's side ---

    def run_started(self, repo: Repo, run: Run) -> None:
        """A light run ends after its time; `checks_end` says how."""
        attempt = run.attempt
        span = self.times.quick if run.file == "platform-static.yml" else self.times.light
        name = f"{run.branch}/{run.file}"
        work = self.works.get(run.pull or 0)
        if work is not None:
            self.note(work, f"run {run.file} starts on {run.sha[:8]}")

        def end() -> None:
            if run.attempt == attempt and run.status != "completed":
                conclusion = self.checks_end(repo, run)
                self.github.end_run(repo, run, conclusion)
                if work is not None:
                    self.note(work, f"run {run.file} ended {conclusion}")
                    self.told(work, "checks")

        self.driver.after(self.draw(f"run/{name}", span), "run", end)

    def webhook(self, repo: Repo, number: int, reason: str) -> None:
        """GitHub tells the hub of a change: the reader's queue takes the pull request (`SIMPLIFIED`)."""
        work = self.works.get(number) if repo is self.repo else None
        pull: Pull = repo.pulls[number]
        if work is not None and work.ended is None and pull.state != "open":
            work.ended = self.driver.clock.elapsed()
            work.outcome = "closed" if pull.merged_at is None else f"merged by {pull.merged_by}"
            self.note(work, work.outcome)
        if repo is not self.repo:
            return  # the reader's queue holds core repositories only

        def tell() -> None:
            ident = self.repo_id()
            if ident is not None:
                QUEUE.enqueue(Key.pull(ident, number), reason)

        for span in self.deliveries(number):
            self.driver.after(span, "webhook", tell)

    def repo_id(self) -> UUID | None:
        if self._repo_id is None:
            rows = self.process.rows("SELECT id FROM hub.core_repo WHERE lower(full_name) = %s", REPO.lower())
            self._repo_id = rows[0][0] if rows else None
        return self._repo_id

    # --- the sample ---

    def sample(self) -> None:
        """What each open pull request waits for now, by the hub's own state of it, and how many are worked on."""
        states: dict[int, machine.State] = {}
        for (value,) in self.process.rows("SELECT driver_state FROM hub.task_mode WHERE mode = 'coordinator'"):
            for state in states_of(value or {}):
                if state.number is not None:
                    states[state.number] = state
        active: Counter[str] = Counter()
        for number, work in self.works.items():
            if not work.open:
                continue
            active[work.task] += sum(work.busy.values()) > 0
            reason = self.reason(states.get(number), work)
            if reason is None:
                work.unnamed += self.times.sample
                work.longest_unnamed = max(work.longest_unnamed, work.unnamed)
            else:
                work.unnamed = 0
                work.waits[reason] += int(self.times.sample)
        for task, count in active.items():
            self.tasks[task].most_active = max(self.tasks[task].most_active, count)
        self.samples.append(sum(active.values()))

    def reason(self, state: machine.State | None, work: Work) -> str | None:
        """What `work` waits for now."""
        if self.tasks[work.task].person_leads:
            return "person: the working mode is off"
        return reason_of(state, work)


def states_of(value: Mapping[str, Any]) -> list[machine.State]:
    """The states of a driver state: the newest pull request's, then those of the task's other open ones."""
    own = {key: item for key, item in value.items() if key != "others"}
    found = [machine.State.of(own)] if own else []
    return found + [machine.State.of(item) for item in (value.get("others") or {}).values()]


def reason_of(state: machine.State | None, work: Work) -> str | None:
    """What a pull request waits for: work an actor does, a job, the hub's named reason; None without any."""
    for kind, count in work.busy.items():
        if count > 0:
            return f"work: {kind}"
    if state is None:
        return None
    order, named = state.order, state.wait_reason or state.start_reason
    if order is not None and (order.delivered_at is None or named is None):
        return f"job: {order.kind}" + (" (undelivered)" if order.delivered_at is None else "")
    return None if named is None else f"wait: {named}"
