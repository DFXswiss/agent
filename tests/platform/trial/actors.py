"""The people, devices and sessions of a trial, through the hub's own routes.

A task has one main session on one of the two devices. It publishes the task's pull requests one after another and then
rests. Its device asks `GET /v1/device/notices` every `Times.poll` seconds and at once after a hint, reports each job as
delivered, and the session does what the job's text says: with several open pull requests it hands a review and a fix to
a session of its own and merges the base itself (`agent_hub.coordinator.texts`). A job whose text says something else
than the hub decided is not done and fails the trial (`jobtext`, `Crew.wrong_jobs`). A review ends in a review record
(`review.verdict`), a fix in a push. A session whose device is away does nothing until it is back (`Crew.offline`).

Simplifications, each named in the result (`SIMPLIFIED`): a change on GitHub reaches the hub as an entry in the
reader's queue, without the stored delivery of the webhook relay; sessions run no program, only their transitions and
what they do at GitHub and at the hub exist; how long each step takes is a range of `Times`, no measurement.
"""

from __future__ import annotations

import random
import re
import uuid
from collections import Counter
from collections.abc import Callable, Collection, Hashable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID

import httpx
from psycopg.types.json import Jsonb

from agent_hub.coordinator import failing, machine
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.profiles.model import BUILTIN
from agent_hub.pulls.queue import QUEUE, Key
from agent_hub.sessions.derive import DEVICE_FAILED, ENDING
from agent_hub.sessions.prompts import PLATFORM_TURN
from agent_hub.stream import publish
from tests.platform.hub.conftest import uuid7
from tests.platform.hub.contexts.support import INVOLVED
from tests.platform.hub.operations.support import tag
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.outbox.support import item
from tests.platform.hub.seeding import seeding
from tests.platform.trial import jobtext
from tests.platform.trial.clock import START
from tests.platform.trial.driver import JOB, Driver
from tests.platform.trial.github import DEFAULT, LOST_RUNNER, REPO, GitHub, Pull, Repo, Run
from tests.platform.trial.process import HubProcess

SIMPLIFIED = (
    "a change on GitHub reaches the hub as an entry of the reader's queue; the webhook relay and the mirror's rows are"
    " left out",
    "the passes due within a second run at once on threads of one Python process, so their times hold each other's;"
    " with one worker nothing shows that only two passes at once can show",
    "a pass of a job takes no virtual time, so nothing the hub does ever comes later because a pass before it was slow;"
    " the real time of each pass is judged against the interval of its job instead",
    "when the hub ends right after a write, the passes beside it run to their end before it starts again; the end of a"
    " real process stops them all at once",
    "a person's instruction is only its turn of the main session, without the prompt's own delivery",
    "a job whose delivery the hub asks to report again begins only once the hub took the report; a real session begins"
    " it at once",
    "sessions run no program: only their transitions, their records and their pushes exist",
    "the times of turns, reviews, fixes and checks are assumed ranges, not measurements",
    "the review results are planned per pull request, no text is reviewed",
    "while GitHub is down nobody reaches it, neither the hub nor a session nor a person; runs that run go on to their"
    " end, and a review needs nothing of GitHub",
)
Range = tuple[float, float]
Span = tuple[float, float]
"""From and until when something lasts, in virtual seconds."""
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
UNDELIVERED = timedelta(minutes=15)
"""How long a job nobody got yet counts as what its pull request waits for, from its offer on (`offered`): the hub's own
bound of a delivery."""
WORKED = frozenset({machine.REVIEW_RUNNING, machine.FIX_RUNNING, machine.WORK_RUNNING, machine.TURN_OPEN})
"""The hub's reasons that say somebody works on the pull request."""
TURNS = frozenset({machine.TURN_OPEN, machine.PARKED, machine.SESSION_BUSY})
"""The hub's reasons that say a turn of the main session runs; the last two stand on a job no session got yet."""
IDLE = " (nobody works on it)"
"""Behind a reason of `WORKED` or `TURNS` while no actor does."""
OF_DEVICES = frozenset({machine.SESSION_OFFLINE, machine.SESSION_PAUSED, machine.SESSION_UPDATING, machine.NO_DEVICE})
"""The hub's reasons that say something of the main session's device or of all devices, which the trial knows itself
(`Crew.confirmed`)."""
WRONG = " (the trial's devices say otherwise)"
"""Behind a reason of `OF_DEVICES` that is not true: it names nothing the pull request waits for, so the wait counts as
one without a named reason (`Work.sampled`)."""
NO_EARLIER = " (no earlier pull request is open)"
"""Behind the wait for an earlier pull request of the merge order while none of them is open, judged like `WRONG`. What
the hub needs to read such an end is less than the bound of that limit."""
UNTRUE = (WRONG, NO_EARLIER)
JUST_BACK = 15 * 60.0
"""The seconds after its return in which a device still counts as offline for a job nobody took: the hub's own rule
(`agent_hub.coordinator.machine.TAKE_HOLDS`, `agent_hub.coordinator.untaken`)."""
CHECKED = frozenset({machine.CHECKS_PENDING, machine.RERUN_PENDING})
"""The hub's reasons that say a run of the head is on its way."""
NO_RUN = " (no run of its head is open)"
"""Behind a reason of `CHECKED` while GitHub has none: the hub missed an event, or a start that never came."""
ENDED_CHECKS = f"wait: {machine.CHECKS_PENDING}{NO_RUN}"
"""The hub waits for checks that had ended; for a rerun it may wait itself (`machine.RERUN_WAIT`)."""
PAUSES = (15 * 60.0, 30 * 60.0, 60 * 60.0, 120 * 60.0)
"""The seconds the hub must leave a delivered question alone before it asks again, growing with each time it asked
(`agent_hub.coordinator.machine`, "A job nobody works on"); written here on their own, so that a hub that asks sooner
than its rule says fails."""
REPLACED = 60 * 60.0
"""The seconds within which a crashed main session explains that nobody does the work the hub names: the hub's own bound
for a job no session takes (`machine.TAKE_WAIT`)."""
READ_AGAIN = 5 * 60.0
"""The seconds after GitHub refused the hub in which the hub may still not have read what happened meanwhile: the
longest interval of its reader."""
KNOWN = 2 * READ_AGAIN
"""The seconds after which the hub must know that a pull request ended or got another head, whatever notice was lost:
its own reading, and as much again for a pass that met a lock or a restart (`Crew._outdated`)."""
JUST_BEFORE = 60.0
"""The seconds before GitHub began to refuse the hub in which a change may not have reached it: a delivery, a pass."""
UNREAD = frozenset({"not_read_yet", "read_failed", "read_throttled"})
"""The hub's reasons for a task none of whose pull requests it has read; its state then names no pull request
(`agent_hub.coordinator.store.start_reason_of`)."""
OTHER_HEAD = re.compile(r"\b(stale_head|head_not_seen)\b")
"""The hub's refusals of a record because the pull request has another head (`agent_hub.operations.review_records`)."""
AGAIN = 60.0
"""The seconds after which somebody tries once more what a device, GitHub or the hub did not take."""
TRIES = 5
"""How often a reviewer gives a record again, and a device reports a delivery again: longer than the hub waits for its
own read of a head, three minutes, and than any lock of it may be held."""
KEPT = "SELECT task_id::text, driver_state FROM hub.task_mode WHERE mode = 'coordinator'"
KEPT_OF = f"{KEPT} AND task_id = ANY(%s::uuid[])"
MARKS = "SELECT task_id::text, xmin::text FROM hub.task_mode WHERE mode = 'coordinator'"
"""Each task with the transaction that wrote what the hub keeps of it, so only what changed is read again
(`Crew._kept`)."""
QUIET = frozenset({"sample", "heartbeat", "webhook", "wake"})
"""The events after which nothing a pull request waits for can be another; `sample` looks itself."""
JUST_AFTER = 0.001
"""The seconds after a moment at which what holds until then is over (`Crew.look_at`)."""
NAMED = re.compile(r"#(\d+)(?=\D)")
"""The pull requests an error names; a number a cut ended in is none."""
FOLLOWED = (
    "SELECT s.state, s.id <> (SELECT n.id FROM hub.session n WHERE n.task_id = s.task_id AND n.depth = 0"
    " ORDER BY n.created_at DESC, n.id DESC LIMIT 1) FROM hub.session s WHERE s.id = %s"
)
"""The hub's state of a main session, and whether its task has a newer one."""
MOVED = (
    "SELECT s.state, s.state_reason, EXISTS (SELECT 1 FROM hub.session f WHERE f.failover_of = s.id"
    " AND f.task_id = s.task_id AND f.depth = 0), n.id::text, n.device_id::text, n.state"
    " FROM hub.session s LEFT JOIN LATERAL (SELECT o.id, o.device_id, o.state FROM hub.session o"
    " WHERE o.task_id = s.task_id AND o.depth = 0 AND (o.created_at, o.id) > (s.created_at, s.id)"
    " ORDER BY o.created_at DESC, o.id DESC LIMIT 1) n ON true WHERE s.id = %s"
)
"""The hub's state of a main session and why it ended it, whether another one of the same task goes on for it, and the
newest main session the task got after it: its ID, its device and its state."""
OVER = ("stopped", "failed")
"""The states of a session that has ended."""
Handed = tuple[int, machine.Order, jobtext.Told]
"""A job of a prompt: the number of its pull request, what the hub decided, and what its text says."""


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
    at_once: bool = False
    """It is published right after the one before it, so the reviews of both are due at the same time."""


@dataclass(frozen=True)
class Explained:
    """The refusals and logged errors a disturbance brings with it: those `pattern` finds between `first` and `last`,
    in virtual seconds. Every other one breaks a limit (`invariants`)."""

    name: str
    pattern: str
    first: float = 0.0
    last: float = float("inf")
    pull: int | None = None
    """The only pull request it explains something of; None for every one (`explains`)."""

    def covers(self, at: float, text: str) -> bool:
        return self.first <= at <= self.last and re.search(self.pattern, text) is not None


def explains(explained: Iterable[Explained], at: float, text: str) -> bool:
    """Whether the disturbances bring `text` with them at `at`. Those of single pull requests do only when they cover
    every one the text names: an error over two of them stands for the one nothing happened to."""
    found = {one.pull for one in explained if one.covers(at, text)}
    named = {int(number) for number in NAMED.findall(text)}
    return None in found or (bool(named) and named <= found)


@dataclass
class Given:
    """One delivery of a job to a session."""

    order: str
    kind: str
    reason: str | None
    head: str
    lost: str | None = None
    """Why it came to nothing, when it did: its session crashed or hung, or the hub refused its record."""
    at: float = 0.0
    """When it was delivered, in virtual seconds."""
    current: bool = True
    """Whether the pull request still had the head of the job then."""
    worked: bool = False
    """Whether the session did something for it, beyond reading it."""
    unread: bool = False
    """Its head was replaced, and the hub could not know it (`Crew.unread`): the session has nothing to do for it."""
    ordered: float = 0.0
    """When the hub decided it, in virtual seconds."""
    runs: tuple[int, ...] = ()
    """The runs its text asks to start again."""


def _left_alone(earlier: list[Given], at: float) -> bool:
    """Whether the hub may ask again at `at`: nobody worked on one of the `earlier` questions, and its growing pause
    since the last of them is over (`PAUSES`)."""
    pause = PAUSES[min(len(earlier), len(PAUSES)) - 1]
    return not any(one.worked for one in earlier) and at - earlier[-1].at >= pause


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
    waits: dict[str, float] = field(default_factory=dict)
    """Virtual seconds per named reason."""
    last: tuple[float, str | None] | None = None
    """When it was looked at last, and what it waited for then."""
    since: dict[str, float] = field(default_factory=dict)
    """When each stretch that still lasts began: `unnamed`, `idle` and `missed`."""
    longest_unnamed: float = 0
    history: list[str] = field(default_factory=list)
    text: int = 0
    migration: str | None = None
    """The file of its migration now (`Plan.migration`)."""
    given: list[Given] = field(default_factory=list)
    """Every delivered job."""
    reviewing: list[tuple[int, str]] = field(default_factory=list)
    """The run and the head of each review that runs."""
    doubled: list[str] = field(default_factory=list)
    """Each step that was done twice: a job given again without a crash, a review of a head that has its record or a
    running one, a change of the head beside another one (`Crew._change_begins`), a job `conflict` in the main session's
    own turn on the pull request (`Crew._in_own_turn`)."""
    longest_idle: float = 0
    """Virtual seconds the hub named work nobody did (`WORKED`) or a run nobody had open (`CHECKED`), in one stretch no
    disturbance explains (`Crew.idles`). A stretch that was only the wait for ended checks counts for `longest_missed`
    alone, whose bound is the lower one, so that one cause breaks one limit and hides no shorter stretch."""
    longest_missed: float = 0
    """The same for the wait for checks that had ended alone (`ENDED_CHECKS`)."""
    began: dict[str, float] = field(default_factory=dict)
    """When the longest stretch `unnamed`, `idle` and `missed` began, and the first `doubled` step was seen."""
    seen: bool = False
    """The hub kept a state of it at some time."""

    @property
    def open(self) -> bool:
        return self.published is not None and self.ended is None

    def sampled(self, now: float, reason: str | None, *, idle: bool) -> None:
        """From `now` on it waits for `reason`; `idle` when nobody does the work that names, and nothing explains it.
        A reason that is not true (`UNTRUE`) is shown as the hub named it and judged like none.
        What was seen before lasted until now: a look follows every change (`Crew.look`), so each stretch has its real
        begin and its real end."""
        if self.last is not None and self.last[1] is not None:
            self.waits[self.last[1]] = self.waits.get(self.last[1], 0) + now - self.last[0]
        # what the look before saw at this same moment was judged then
        other = self.since.get("idle") != self.since.get("missed") and self.last is not None and now > self.last[0]
        self.last = (now, reason)
        self._stretch("idle", now, lasts=idle, counts=other)
        self._stretch("missed", now, lasts=idle and reason == ENDED_CHECKS)
        self._stretch("unnamed", now, lasts=reason is None or reason.endswith(UNTRUE))

    def _stretch(self, name: str, now: float, *, lasts: bool, counts: bool = True) -> None:
        begun = self.since.get(name)
        if counts and begun is not None and now - begun > getattr(self, f"longest_{name}"):
            setattr(self, f"longest_{name}", now - begun)
            self.began[name] = begun
        if not lasts:
            self.since.pop(name, None)
        elif begun is None:
            self.since[name] = now

    def closed(self, now: float) -> None:
        """It ended at `now`, and with it whatever it waited for."""
        if self.last is not None:
            self.sampled(now, None, idle=False)
            self.last = None
            self.since.clear()

    def double(self, at: float, text: str) -> None:
        """A step was done twice."""
        self.began.setdefault("doubled", at)
        self.doubled.append(text)

    def give(self, given: Given) -> None:
        """Keep a delivery; one more of the same job is a doubled step unless the one before came to nothing, its result
        is a head the hub cannot read (`Given.unread`), or it is a question nobody worked on and the hub's pause since
        then is over (`_left_alone`)."""
        key = (given.kind, given.reason, given.head)
        before = [one for one in self.given if (one.kind, one.reason, one.head) == key]
        stands = [one for one in before if one.lost is None]
        name = f"the job {given.kind}{'' if given.reason is None else f' ({given.reason})'} for {given.head[:8]}"
        if any(one.order == given.order for one in before):
            self.double(given.at, f"{name} was delivered twice")
        elif stands and not given.unread and not (given.kind == machine.ASK and _left_alone(stands, given.at)):
            self.double(given.at, f"{name} was given again though no session lost it")
        self.given.append(given)


@dataclass
class Piece:
    """One piece of work a session does on a pull request; `over` ends it once, also when the session crashed."""

    work: Work
    kind: str
    given: Given | None = None
    review: tuple[int, str] | None = None
    open: bool = True
    record: dict[str, Any] | None = None
    """The request with its review record; the runner sends the same one again while the hub asks it to wait."""

    @property
    def current(self) -> bool:
        """Whether the pull request had the head of the job when it was given; a session that leads itself always takes
        the head there is."""
        return self.given is None or self.given.current

    def begin(self) -> Piece:
        if self.given is not None and self.kind != "turn":
            self.given.worked = True
        self.work.busy[self.kind] += 1
        if self.review is not None:
            self.work.reviewing.append(self.review)
        return self

    def over(self, lost: str | None = None) -> None:
        if not self.open:
            return
        self.open = False
        self.work.busy[self.kind] -= 1
        if self.review is not None:
            self.work.reviewing.remove(self.review)
        if lost is not None and self.given is not None:
            self.given.lost = lost


@dataclass
class Session:
    id: str
    task: str
    device: Actor
    state: str = "working"
    open: int = 0
    """The pieces of work of the turn that runs; the session rests once there is none."""
    parent: str | None = None
    pieces: list[Piece] = field(default_factory=list)
    hangs: bool = False
    """Its turn never ends and does nothing more."""
    crashed: float | None = None
    """When it crashed, in virtual seconds."""

    def begin(self, piece: Piece) -> Piece:
        self.pieces = [one for one in self.pieces if one.open]
        self.pieces.append(piece.begin())
        return piece

    def drop(self, why: str) -> None:
        """Whatever it does ends without a result."""
        for piece in self.pieces:
            piece.over(why)
        self.pieces = []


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
    most_reviews: int = 0
    """The most reviews of the task that ran at once."""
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


NO_ORDER = "- Merge order: none - it can merge at any time"
ORDER = re.compile(r"^- Merge order: .*$", re.MULTILINE)
AFTER = re.compile(r"\bafter #(\d+)")
"""An earlier pull request in that line, in the one form a trial writes (`disturbances._mutual_order`)."""


def earlier_named(pull: Pull) -> list[int]:
    """The pull requests the merge order of the text names as earlier ones."""
    line = ORDER.search(pull.body)
    return [] if line is None else [int(number) for number in AFTER.findall(line[0])]


def person_holds(pull: Pull) -> bool:
    """Whether a person other than the account that opened it holds the draft: only such a person's Ready ends it
    (ADR-1905)."""
    others = [
        one["event"]
        for one in pull.timeline
        if one["event"] in ("convert_to_draft", "ready_for_review")
        and one["actor"]["type"] == "User"
        and one["actor"]["login"] != pull.author
    ]
    return others[-1:] == ["convert_to_draft"]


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
        f"{NO_ORDER}\n"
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
        self.back: dict[str, float] = {}
        """When each device that was away came back last, in virtual seconds."""
        self.reporting: set[tuple[str, str]] = set()
        """The session and the ID of each job whose delivery the hub asked to report again (`_report`)."""
        self.refusals: list[tuple[float, str]] = []
        """Everything the hub refused an actor, with its time."""
        self.explained: list[Explained] = []
        self.expected: dict[str, str] = {}
        """What each disturbance must have brought about, with the disturbance's name (`disturbances`)."""
        self.effects: Counter[str] = Counter()
        self.mixed: set[str] = set()
        """Each sign that the hub took a pull request for another one."""
        self.wrong_jobs: list[tuple[float, str]] = []
        """Each job a session cannot do by what it was given: a text that says something else than the hub decided, and
        an ID of `covers` that is doubled, unknown or outdated; with its time."""
        self.known_jobs: set[str] = set()
        """The ID of every job the hub was seen to keep."""
        self.kept_before: dict[str, dict[str, machine.State]] = {}
        """The jobs of each task right before a device asked for them (`poll`)."""
        self.failing: dict[str, tuple[float, str]] = {}
        """Each decision of the hub that failed `failing.LIMIT` times in a row: when it was seen, and the error."""
        self.hub_refused: list[Span] = []
        """When GitHub answers the hub nothing: it is down, or a limit of the App is used up."""
        self.github_away: list[Span] = []
        """When GitHub answers nobody."""
        self.other_notices: Counter[str] = Counter()
        self.samples: list[int] = []
        self.reviews: list[int] = []
        self.checks_end: Callable[[Repo, Run], str] = lambda _repo, _run: "success"
        self.deliveries: Callable[[int], list[float]] = lambda number: [
            self.draw(f"webhook/{number}", self.times.webhook)
        ]
        """After how many seconds each delivery of a change of a pull request reaches the hub; none when it is lost."""
        self.arrives: Callable[[int], bool] = lambda _number: True
        """Whether a delivery of the pull request that is due now reaches the hub."""
        self._repo_id: UUID | None = None
        self._asked: set[str] = set()
        self._watch()

    def _watch(self) -> None:
        """Nothing was looked at yet (`look`, `_kept`); from now on the crew is told what happens."""
        self._moments: set[float] = set()
        self._marks: dict[str, str] = {}
        self._states: dict[str, list[machine.State]] = {}
        self._found: tuple[dict[int, machine.State], dict[str, machine.State]] = ({}, {})
        self._parked: dict[str, datetime | None] = {}
        self._begun: dict[int, tuple[Hashable, datetime]] = {}
        self.driver.on_events = self.look
        self.github.on_run = self.run_started
        self.github.on_change = self.webhook
        self.process.published = _Hints(self.hinted)
        publish.set_publisher(self.process.published)

    def draw(self, key: str, span: Range) -> float:
        """A duration of `span` that depends only on the seed, `key` and how often it was asked for `key`."""
        self.drawn[key] += 1
        return random.Random(f"{self.seed}/{key}/{self.drawn[key]}").uniform(*span)

    def note(self, work: Work, text: str) -> None:
        work.history.append(f"{self.driver.clock.elapsed() / 60:.1f}m {text}")

    def refuse(self, text: str) -> None:
        self.refusals.append((self.driver.clock.elapsed(), text))

    def away(self) -> bool:
        """Whether nobody reaches GitHub now: whoever wants something of it tries again a minute later."""
        now = self.driver.clock.elapsed()
        return any(first <= now < last for first, last in self.github_away)

    def offline(self, session: Session, label: str, again: Callable[[], object], *, github: bool = False) -> bool:
        """Whether the session can do nothing now, since its device is away or, for something of `github`, GitHub
        answers nobody: `again` then runs a minute later."""
        held = session.device.id in self.lost or (github and self.away())
        if held:
            self.driver.after(AGAIN, label, again)
        return held

    def leaves(self, device: Actor) -> None:
        """The connection of the device ends, as `agent_hub.stream.presence.disconnect` stores it: from `offline_since`
        on the hub counts until it moves the device's tasks (`agent_hub.failover.sweep`)."""
        self.lost.add(device.id)
        self.process.desk.offline(device)
        since = "UPDATE hub.device SET offline_since = %s WHERE id = %s AND offline_since IS NULL"
        self.process.desk.execute(since, self.driver.clock(), device.id)

    def moved(self, session: Session, *, worked: bool) -> bool:
        """Whether the hub took the main session from its lost device: it ended it for that reason, and one of the same
        task goes on in its place if it `worked`. For one that rested the coordinator starts another with its next job.
        The newest one the task then has must be of use: it lives, or starts, on a device that is there. One the trial
        itself let crash meanwhile was."""
        rows = self.process.rows(MOVED, session.id)
        if not rows:
            return False
        state, reason, followed, newest, device, lives = rows[0]
        if state not in OVER or reason != DEVICE_FAILED or not (followed or not worked):
            return False
        if newest is None:
            return not worked
        own = self.sessions.get(newest)
        crashed = own is not None and own.crashed is not None
        there = device is not None and device != session.device.id and device not in self.lost
        return bool(there and (crashed or lives in (*STARTUP, *LIVE)))

    def returned(self, device: Actor) -> None:
        """The device is back, as `agent_hub.stream.presence.connect` stores it. It ends the sessions the hub ended
        meanwhile; the others go on."""
        self.process.desk.online(device, CAPACITY)
        self.process.desk.execute("UPDATE hub.device SET offline_since = NULL WHERE id = %s", device.id)
        self.lost.discard(device.id)
        self.back[device.id] = self.driver.clock.elapsed()
        self.look_at(self.back[device.id] + JUST_BACK)
        ended = "SELECT id::text FROM hub.session WHERE device_id = %s AND state IN ('stopped', 'failed')"
        for (ident,) in self.process.rows(ended, device.id):
            if ident in self.sessions:
                self.replaced(self.sessions[ident])

    def replaced(self, session: Session) -> None:
        """The hub ended a session of a device that was away: what it did came to nothing."""
        if session.state in (*LIVE, "starting"):
            session.state = "stopped"
            session.drop("its device was away and the hub replaced it")

    def _hidden(self, at: float) -> bool:
        """Whether the hub may still not know what happened on GitHub at `at`, since GitHub refused it then."""
        now = self.driver.clock.elapsed()
        return any(first - JUST_BEFORE <= at < last and now < last + READ_AGAIN for first, last in self.hub_refused)

    def unread(self, work: Work, head: str | None) -> bool:
        """Whether `head`, which the hub names, was replaced and the hub cannot know it. What it could know by itself -
        a record, the end of a turn or of a session - excuses nothing."""
        if head is None or not work.pushed or head == self.repo.head_of(self.repo.pulls[work.number]):
            return False
        return self._hidden(work.pushed[-1][0])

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
            self.effects["a suspended session resumed"] += 1
        self.process.desk.transition(session.id, "working", PLATFORM_TURN, device=session.device)
        session.state = "working"
        self.tasks[session.task].turns += 1

    def crash(self, task: Task, why: str) -> None:
        """The main session ends without a word; its device then stops the sessions it started, as the runner does
        (`agent_runner.subagents.turns.Turns.parent_ended`). What they did is over and came to nothing."""
        session = self.main_of(task)
        if session is None:
            return
        self.process.desk.transition(session.id, "failed", "agent_exited", device=session.device)
        session.state, session.crashed = "failed", self.driver.clock.elapsed()
        self.look_at(session.crashed + REPLACED)
        session.drop("its session crashed")
        for helper in self.sessions.values():
            if helper.parent == session.id and helper.state == "working":
                self.process.desk.transition(helper.id, "stopped", device=helper.device)
                helper.state = "stopped"
                helper.drop("its session crashed")
        self.effects[f"a session crashed {why}"] += 1
        for work in task.works:
            if work.open:
                self.note(work, f"the main session crashed {why}")

    def hang(self, session: Session) -> None:
        """The turn of a main session stays open and nothing comes of it any more."""
        session.hangs = True
        session.drop("its session hung")
        self.effects["a turn hung"] += 1
        for work in self.tasks[session.task].works:
            if work.open:
                self.note(work, "the turn of the main session hangs")

    # --- publishing ---

    def publish(self, task: Task, place: int) -> None:
        """The main session opens its next pull request as a draft; without a live session or GitHub it waits."""
        session = self.main_of(task)
        if session is None or session.hangs or session.device.id in self.lost or self.away():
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
            again = 5.0 if task.works[place + 1].plan.at_once else again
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
        self._ends(device, operation)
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

    def _ends(self, device: Actor, operation: str, tries: int = 0) -> None:
        """The device's report that it carried out an accepted operation, as the runner gives it for every one. Without
        it the hub counts the operation as running work of the task. While the hub asks to wait, or the device is away,
        the report comes again a minute later."""
        again = partial(self._ends, device, operation)
        if device.id in self.lost:
            self.driver.after(AGAIN, "operation", partial(again, tries))
            return
        ops = self.process.ops
        seq = ops.outbox.position(device) + 1
        event = ops.scene.wg_event(device, "operation.result", ref=operation)
        step = {"operation_id": operation, "at": ops.outbox.now()}
        done = {**step, "state": "succeeded", "result_event_id": event["header"]["id"]}
        items = [
            item(seq, "operation_transition", {**step, "state": "executing"}),
            ops.outbox.event(seq + 1, event),
            item(seq + 2, "operation_transition", done),
        ]
        path = "/v1/device/outbox"
        answer = self.process.fleet.client(device).post(path, json={"items": items})
        if answer.status_code == 503 and tries < TRIES:
            self.other_notices["the end of an operation was reported again a minute later"] += 1
            self.driver.after(AGAIN, "operation", partial(again, tries + 1))
            return
        self._answered(path, answer)

    def _post(self, device: Actor, path: str, body: Mapping[str, Any]) -> None:
        self._answered(path, self.process.fleet.client(device).post(path, json=body))

    def _answered(self, path: str, answer: httpx.Response) -> None:
        found = [one for one in answer.json().get("results", ()) if one["status"] != "ok"]
        if answer.status_code != 200 or found:
            self.refuse(f"{path} {answer.status_code} {found or answer.text[:200]}")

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

    def poll(self, device: Actor) -> None:
        if device.id in self.lost:
            return
        self._new_sessions(device)
        # a pass of the hub may run beside this call: what it kept before and what it keeps after may both be listed
        self.kept_before = self._kept_jobs()
        answer = self.process.fleet.client(device).get("/v1/device/notices")
        if answer.status_code != 200:
            self.refuse(f"notices {answer.status_code} {answer.text[:200]}")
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
            for old in list(self.sessions.values()):
                if old.task == task and old.device.id in self.lost:
                    self.replaced(old)
            session = Session(ident, task, device, state="starting", open=1)
            self._known(session, main=True)
            self.tasks[task].sessions += 1
            for work in self.tasks[task].works:
                if work.open:
                    self.note(work, "the hub started a main session")
            span = self.draw(f"{self.tasks[task].id_key}/start", self.times.start)
            self.driver.after(span, "start", partial(self._up, session))

    def _up(self, session: Session) -> None:
        if session.state != "starting" or self.offline(session, "start", partial(self._up, session)):
            return
        self.process.desk.transition(session.id, "prompt_delivering", device=session.device)
        self.process.desk.transition(session.id, "working", PLATFORM_TURN, device=session.device)
        session.state = "working"
        self.tasks[session.task].turns += 1
        span = self.draw(f"{self.tasks[session.task].id_key}/turn", self.times.turn)
        self.driver.after(span, "turn", lambda: self.finished(session))

    # --- turns ---

    def finished(self, session: Session) -> None:
        """One piece of work of the turn is done; the last one ends the turn, which its device reports once it can."""
        if session.state != "working" or session.hangs:
            return
        if self.offline(session, "turn", lambda: self.finished(session)):
            return
        session.open -= 1
        if session.open <= 0:
            session.open = 0
            self.process.desk.transition(session.id, "idle", device=session.device)
            session.state = "idle"

    def take(self, device: Actor, notice: Mapping[str, Any]) -> None:
        """A prompt of the coordinator: reported as delivered, then each of its jobs is done. One whose report the hub
        asked to wait for is listed again meanwhile and is not taken twice. One that reached another device than that of
        its session is of no use there: the hub sent it wrong, and nobody does it."""
        session = self.sessions.get(notice["session_id"])
        if session is not None and session.device.id != device.id:
            self.wrong(f"a prompt for the main session of {self.tasks[session.task].id_key} came to another device")
            return
        if session is None or session.state not in LIVE:
            self.refuse(f"a job for a session that is {'unknown' if session is None else session.state}")
            return
        if self.tasks[session.task].person_leads:
            self.refuse(f"a job for {self.tasks[session.task].id_key} while its working mode is off")
            return
        if session.hangs:
            return  # a prompt waits behind the turn that runs, so nothing is reported
        if self.reporting.isdisjoint((session.id, str(ident)) for ident in notice["covers"]):
            self._report(session, notice, self._orders(session.task, notice), 0)

    def _report(self, session: Session, notice: Mapping[str, Any], orders: list[Handed], tries: int) -> None:
        """Report the delivery. A hub whose lock is held asks to wait (503), and the same report comes again a minute
        later, at most `TRIES` times; it may refuse one only of jobs it no longer has for the session (404)."""
        jobs = {(session.id, str(ident)) for ident in notice["covers"]}
        again = partial(self._report, session, notice, orders)
        self.reporting |= jobs
        if tries > 0 and self.offline(session, "delivery", partial(again, tries)):
            return
        if session.state not in LIVE or session.hangs or self.tasks[session.task].person_leads:
            self.reporting -= jobs
            self.other_notices["a delivery was not reported again: its session or its mode had ended"] += 1
            return
        body = {
            "kind": notice["kind"],
            "outcome": "delivered",
            "session_id": session.id,
            "covers": notice["covers"],
        }
        client = self.process.fleet.client(session.device)
        answer = client.post(f"/v1/device/notices/{notice['id']}", json=body)
        if answer.status_code == 503 and tries < TRIES:
            self.other_notices["a delivery was reported again a minute later"] += 1
            self.driver.after(AGAIN, "delivery", partial(again, tries + 1))
            return
        self.reporting -= jobs
        if answer.status_code == 200:
            kept = self._kept_jobs(session.task)[session.task] if tries > 0 else {}
            self._begin_jobs(session, [one for one in orders if tries == 0 or str(one[1].id) in kept])
        elif answer.status_code == 404 and self._taken_back(session, notice):
            self.other_notices["a delivery of jobs the hub had taken back was refused"] += 1
        else:
            self.refuse(f"delivery {answer.status_code} {answer.text[:200]}")

    def _taken_back(self, session: Session, notice: Mapping[str, Any]) -> bool:
        """Whether the hub has none of the jobs for the session any more: it keeps none of them, or it ended the session
        and a newer one gets them (`agent_hub.notices.coordinator.outcome`). A newer one beside a session that still
        lives is a second main session of the task and excuses nothing."""
        kept = self._kept_jobs(session.task)[session.task]
        if not any(str(ident) in kept for ident in notice["covers"]):
            return True
        rows = self.process.rows(FOLLOWED, session.id)
        return bool(rows and rows[0][0] in ENDING and rows[0][1])

    def _begin_jobs(self, session: Session, orders: list[Handed]) -> None:
        """The hub knows of the delivery: the turn begins, and the session reads each job."""
        self.work_begins(session)
        if not orders:  # only jobs of pull requests the hub does not coordinate, or wrong ones: it reads them, no more
            self.other_notices["job without a pull request of the trial"] += 1
            session.open += 1
            span = self.draw(f"{self.tasks[session.task].id_key}/turn", self.times.turn)
            self.driver.after(span, "turn", lambda: self.finished(session))
        for number, order, told in orders:
            work = self.works[number]
            work.orders[order.kind] += 1
            given = Given(str(order.id), order.kind, order.reason, order.head, at=self.driver.clock.elapsed())
            given.ordered, given.runs = (order.at - START).total_seconds(), told.runs
            given.current = order.head == self.repo.head_of(self.repo.pulls[number])
            given.unread = self.unread(work, order.head)
            why = self._outdated(work, order)
            if why is not None:
                self.wrong(f"{order.kind} of #{number} was ordered {why}")
            self.other_notices["a job came for a head whose end the hub could not read"] += given.unread
            work.give(given)
            if order.reason == machine.MERGE_RING:
                self._one_of_the_ring(work)
            if order.kind == machine.CONFLICT:
                self._in_own_turn(session, work)
            self.note(work, f"job {order.kind}{'' if order.reason is None else f' ({order.reason})'} delivered")
            session.open += 1
            reads = session.begin(Piece(work, "turn", given))
            span = self.draw(f"{work.name}/turn", self.times.turn)
            self.driver.after(span, "turn", partial(self._read, session, order, reads))

    def _outdated(self, work: Work, order: machine.Order) -> str | None:
        """Why the hub should not have ordered the job: its pull request had ended, or its head was replaced, and the
        hub had `KNOWN` seconds to read that in which GitHub did not refuse it; None for a right one. A session takes
        such a job without doing anything, so nothing else tells of it. A hand-back is about no head. Of both the
        earlier one counts: an end of just now hides no head that was replaced long before. When a head was replaced
        the branch itself says (`Repo.activity`), also where the hub took the base into it, which no push tells of."""
        if order.kind == machine.HAND_BACK:
            return None
        gone = [] if work.ended is None else [(work.ended, "its end")]
        pull = self.repo.pulls[work.number]
        left = (f"refs/heads/{pull.head}", order.head)
        moves = [one["at"] for one in self.repo.activity if (one["ref"], one["before"]) == left]
        replaced = [(at - START).total_seconds() for at in moves]
        if not replaced and work.pushed and order.head != self.repo.head_of(pull):
            replaced = [work.pushed[-1][0]]  # the branch never had this head: the last push counts
        gone += [(at, "its head was replaced") for at in replaced[:1]]
        if not gone:
            return None
        at, what = min(gone)
        ordered = (order.at - START).total_seconds()
        blind = sum(max(0.0, min(last + READ_AGAIN, ordered) - max(first, at)) for first, last in self.hub_refused)
        return f"{(ordered - at) / 60:.0f} minutes after {what}" if ordered - at - blind > KNOWN else None

    def _read(self, session: Session, order: machine.Order, reads: Piece) -> None:
        """The session has read its job and acts on it, which it can only while its device is there."""
        if session.state == "working" and self.offline(session, "turn", partial(self._read, session, order, reads)):
            return
        reads.over()
        self.act(session, reads.work, order)

    def wrong(self, text: str) -> None:
        self.wrong_jobs.append((self.driver.clock.elapsed(), text))

    def _kept_jobs(self, task: str | None = None) -> dict[str, dict[str, machine.State]]:
        """The state of every job the hub keeps now, by its task and its ID; of the one `task` when it is named."""
        rows: list[tuple[Any, ...]]
        rows = self.process.rows(KEPT) if task is None else [(task, self._driver_state(task))]
        found = {
            str(name): {str(state.order.id): state for state in states_of(value or {}) if state.order is not None}
            for name, value in rows
        }
        self.known_jobs.update(ident for jobs in found.values() for ident in jobs)
        return found

    def _orders(self, task: str, notice: Mapping[str, Any]) -> list[Handed]:
        """The jobs of a prompt the session can do, each with what its text says; every other one is named in
        `wrong_jobs`, but for a right one of a pull request the trial does not lead."""
        kept = {**self.kept_before.get(task, {}), **self._kept_jobs(task)[task]}
        covers, texts = Counter(map(str, notice["covers"])), jobtext.read(str(notice["text"]))
        told = {one.ident: one for one in texts}
        for ident in told.keys() - covers.keys():
            self.wrong(f"the text has a job {told[ident].kind} that covers does not name")
        for ident, count in Counter(one.ident for one in texts).items():
            if count > 1:
                self.wrong(f"the text has a job {told[ident].kind} twice")
        found = []
        for ident, count in covers.items():
            state = kept.get(ident)
            if state is None or state.order is None:
                self.wrong(f"covers names an {'outdated' if ident in self.known_jobs else 'unknown'} job")
                continue
            order, name = state.order, f"{state.order.kind} of {state.repo}#{state.number}"
            if count > 1:
                self.wrong(f"covers names the job {name} twice")
            why = jobtext.wrong(told.get(ident), order, state.repo, state.number)
            if why is not None:
                self.wrong(f"{name}: {why}")
            elif state.number in self.works and (state.repo or "").lower() == REPO.lower():
                found.append((state.number, order, told[ident]))
        return found

    def _driver_state(self, task: str) -> Mapping[str, Any]:
        rows = self.process.rows(
            "SELECT driver_state FROM hub.task_mode WHERE task_id = %s AND mode = 'coordinator'", task
        )
        return {} if not rows or rows[0][0] is None else rows[0][0]

    def states(self, task: str) -> list[machine.State]:
        return states_of(self._driver_state(task))

    def act(self, session: Session, work: Work, order: machine.Order) -> None:
        """What the session does with a job once it has read it (`agent_hub.coordinator.texts`)."""
        given = next((one for one in work.given if one.order == str(order.id)), None)
        if session.state != "working" or session.hangs:
            self.note(work, f"job {order.kind} lost with its session")
            if given is not None:
                given.lost = "its session crashed or hung"
            return
        if not work.open or (given is not None and given.unread):
            self.finished(session)
            return
        if order.kind in (machine.REVIEW_1, machine.REVIEW_2):
            self.review(session, work, 1 if order.kind == machine.REVIEW_1 else 2, order.head, given)
        elif order.kind in (machine.FIX_REVIEW, machine.FIX_CHECKS):
            self.fix(session, work, order.kind, given)
        elif order.kind == machine.CONFLICT:
            self.resolve(session, work, given)
            return  # the main session merges the base itself: its turn goes on
        elif order.kind == machine.CLOSING:
            self.asked_ready(work)
        elif order.kind == machine.ASK:
            self.decide(session, work, order, given)
        elif order.kind == machine.RERUN:
            self.rerun(session, work, () if given is None else given.runs)
            return  # it may wait for GitHub
        else:  # `hand_back`, `write_back`: the session of a trial does nothing for them, and the result names them
            self.other_notices[f"job {order.kind} without an action"] += 1
        self.finished(session)

    def rerun(self, session: Session, work: Work, runs: tuple[int, ...]) -> None:
        """The session starts the runs its job names again, once GitHub answers; none where the text leaves that to
        the hub."""
        if self.offline(session, "turn", lambda: self.rerun(session, work, runs), github=True):
            return
        head = self.repo.head_of(self.repo.pulls[work.number])
        for run in [self.repo.runs[ident] for ident in runs if ident in self.repo.runs]:
            if run.sha == head and run.conclusion not in (None, "success") and session.state == "working":
                self.github.rerun(self.repo, run)
                self.note(work, f"the session started {run.file} again")
        self.finished(session)

    def decide(self, session: Session, work: Work, order: machine.Order, given: Given | None) -> None:
        """The hub stopped and leaves the next step to the session, which repeats what is missing."""
        if order.reason == machine.NO_VERDICT:
            self.review(session, work, order.run or 1, order.head, given)
        elif order.reason == machine.NOT_MERGED:
            made = self.asked_ready(work)
            if given is not None:
                given.worked = made
        elif order.reason == machine.MERGE_RING:
            made = self.unordered(work)
            if given is not None:
                given.worked = made
        else:
            self.fix(session, work, f"ask ({order.reason})", given)

    def _cut_off(self, work: Work) -> bool:
        """Whether the main session of `work` reaches GitHub not at all now."""
        main = self.main_of(self.tasks[work.task])
        return self.away() or (main is not None and main.device.id in self.lost)

    def unordered(self, work: Work) -> bool:
        """The session takes the merge order out of the text, so that no ring is left; whether it changed one now."""
        pull = self.repo.pulls[work.number]
        text = ORDER.sub(NO_ORDER, pull.body)
        if text == pull.body or self._cut_off(work):
            return False
        self.github.edit(self.repo, pull, text)
        self.effects["a job ended the ring of merge orders"] += 1
        self.note(work, "the session took the merge order out")
        return True

    def _one_of_the_ring(self, work: Work) -> None:
        """`work` got the job to correct its merge order. The hub gives it to one pull request of a ring, always the
        same (`agent_hub.coordinator.finish.in_ring`): two of them would each take their order out. A trial has one
        ring at most."""
        for other in self.works.values():
            if other is not work and any(one.reason == machine.MERGE_RING for one in other.given):
                self.wrong(f"#{work.number} and #{other.number} of one ring both got the job to correct their order")

    def _earlier(self, pull: Pull) -> list[int]:
        """The open pull requests the merge order of the text names as earlier ones."""
        pulls = self.repo.pulls
        return [number for number in earlier_named(pull) if number in pulls and pulls[number].state == "open"]

    def asked_ready(self, work: Work) -> bool:
        """A job of the hub asks for Ready. One that comes while an earlier pull request is open asks for what the
        platform refuses, so it is wrong; whether the session made the pull request Ready now."""
        pull = self.repo.pulls[work.number]
        if pull.draft and (earlier := self._earlier(pull)):
            self.wrong(f"Ready of #{work.number} was asked for while the earlier #{earlier[0]} is open")
        return self.ready(work)

    def ready(self, work: Work) -> bool:
        """Ready, which the platform grants a session only with both reviews of exactly this head clean (ADR-1298), no
        draft a person holds (ADR-1905) and no earlier pull request of its merge order open
        (`agent_hub.operations.readying`, `earlier_open`); whether the session made it so now."""
        pull = self.repo.pulls[work.number]
        if pull.draft and (earlier := self._earlier(pull)):
            self.note(work, f"Ready refused: the earlier #{earlier[0]} is open")
            return False
        clean = {one[1] for one in work.reviewed if one[2] == self.repo.head_of(pull) and one[3] == "clean"}
        if not pull.draft or clean != {1, 2} or self._cut_off(work):
            return False
        if person_holds(pull):
            self.note(work, "Ready refused: a person holds the draft")
            return False
        self.github.set_draft(self.repo, pull, False, self.author)
        self.note(work, "the session made it Ready")
        return True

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

    def review(self, parent: Session, work: Work, run: int, head: str, given: Given | None = None) -> None:
        helper, now = self.helper(parent, "review"), self.driver.clock.elapsed()
        work.started.setdefault(run, now)
        self.note(work, f"Review {run} begins")
        if (run, head) in work.reviewing:
            work.double(now, f"Review {run} of {head[:8]} began while one of the same head ran")
        for _at, _run, _head, result in work.reviewed:
            if (_run, _head) == (run, head):
                work.double(now, f"Review {run} of {head[:8]} began though its record says {result}")
        others = [one for one in self.tasks[work.task].works if one is not work]
        self.effects["two reviews of one task ran at once"] += any(one.reviewing for one in others)
        piece = helper.begin(Piece(work, "review", given, (run, head)))
        span = self.draw(f"{work.name}/review{run}", self.times.review)
        self.driver.after(span, "review", lambda: self.verdict(helper, piece, run, head, 0))

    def verdict(self, helper: Session, piece: Piece, run: int, head: str, tries: int) -> None:
        """The reviewer gives its record. While the hub asks to wait, its runner sends the same one again a minute
        later; one refused for a head the hub does not know yet is given anew, as the text of the job asks for."""
        work = piece.work
        if helper.state != "working":
            return
        if self.offline(helper, "review", lambda: self.verdict(helper, piece, run, head, tries)):
            return
        body = piece.record = piece.record or self._record(helper, work, run, head)
        client = self.process.fleet.client(helper.device)
        answer = client.post("/v1/device/operations", json=body)
        waits, replaced = answer.status_code == 503, head != self.repo.head_of(self.repo.pulls[work.number])
        if (waits or ("head_not_seen" in answer.text and not replaced)) and tries < TRIES:
            piece.record = body if waits else None
            self._record_waits(piece, head, answer.status_code, answer.text)
            self.driver.after(AGAIN, "review", lambda: self.verdict(helper, piece, run, head, tries + 1))
            return
        told = answer.json() if answer.status_code == 200 else {}
        if told.get("state") == "accepted":
            self._ends(helper.device, body["operation_id"])
        if (told.get("review_record") or {}).get("accepted"):
            result = "findings" if body["review_record"]["findings"] else "clean"
            work.reviewed.append((self.driver.clock.elapsed(), run, head, result))
            self.note(work, f"Review {run} recorded: {result}")
            found = sum(one[1] == run and one[3] == "findings" for one in work.reviewed)
            self.effects["findings recorded"] += result == "findings"
            self.effects["twelve rounds of findings"] += result == "findings" and found == 12
            piece.over()
        else:
            why = told.get("review_record") or told.get("error_code") or answer.text[:200]
            self._record_refused(piece, run, head, str(why))
        self.finished(helper)
        self.told(work, "review")

    def _record(self, helper: Session, work: Work, run: int, head: str) -> dict[str, Any]:
        """The request of a verdict with its record: findings as long as the plan has a round of them left."""
        given = sum(one[1] == run and one[3] == "findings" for one in work.reviewed)
        findings = [{"class": "merge_blocker", "harm": "regression"}] if given < work.plan.rounds.get(run, 0) else []
        pull = self.repo.pulls[work.number]
        model = self.process.review2_model(REPO, pull.base) if run == 2 else None
        body: dict[str, Any] = self.process.ops.request(helper.id, "review.verdict", device=helper.device)
        body["review_record"] = {
            "repo": REPO,
            "number": work.number,
            "head_sha": head,
            "run": run,
            "passes": 2,
            "models": [model] if model is not None else ["model-a", "model-b"],
            "findings": findings,
        }
        return body

    def _record_waits(self, piece: Piece, head: str, status: int, text: str) -> None:
        """The hub did not take the record now. That is right while it cannot know yet which head the pull request has:
        the head was replaced meanwhile, or a session that leads itself reviews one the hub had no time to read. A job
        names a head the hub has read, so every other such answer needs an explanation (`invariants.unexplained`)."""
        work = piece.work
        self.other_notices["a verdict was given again a minute later"] += 1
        since = work.pushed[-1][0] if work.pushed else work.published or 0.0
        young = self.driver.clock.elapsed() - since < READ_AGAIN or self._hidden(since)
        replaced = head != self.repo.head_of(self.repo.pulls[work.number])
        if not (piece.current if replaced else piece.given is None and young):
            self.refuse(f"record waits: {status} {text[:120]} {self._of(work, head)}")

    @staticmethod
    def _of(work: Work, head: str) -> str:
        """The pull request and the head of a record, named behind what the hub said to it (`disturbances._unheard`)."""
        return f"(#{work.number} at {head[:8]})"

    def _record_refused(self, piece: Piece, run: int, head: str, why: str) -> None:
        """The hub takes no record of the review. That it names another head is right when the head was replaced while
        the review was on its way; every other refusal needs an explanation (`invariants.unexplained`)."""
        self.note(piece.work, f"Review {run} refused: {why}")
        replaced = head != self.repo.head_of(self.repo.pulls[piece.work.number])
        if piece.current and replaced and OTHER_HEAD.search(why):
            self.other_notices["a review whose head was replaced meanwhile was refused"] += 1
            piece.over("its head was replaced")
            return
        self.refuse(f"record {why} {self._of(piece.work, head)}")
        piece.over("the hub refused its record")

    def _in_own_turn(self, session: Session, work: Work) -> None:
        """The main session gets a job `conflict` of `work`. The hub holds it back while that session's own turn is on
        the pull request (ADR-3486, point 5): while it reads another job of it or merges its base. What its subagents
        do there is none of its turn."""
        own = [one.kind for one in session.pieces if one.open and one.work is work]
        if own:
            text = f"the job {machine.CONFLICT} came during the main session's own turn ({own[0]}) on the pull request"
            work.double(self.driver.clock.elapsed(), text)

    def _change_begins(self, work: Work, what: str, *, allowed: bool = False) -> None:
        """Somebody begins to change the head: a second change beside a running one is a doubled step, but beside a
        subagent's fix when that is `allowed`."""
        self.note(work, f"{what} begins")
        beside = [kind for kind in ("fix", "conflict") if work.busy[kind] > 0 and not (allowed and kind == "fix")]
        if beside:
            text = f"{what} began while a {beside[0]} of the same pull request ran"
            work.double(self.driver.clock.elapsed(), text)

    def fix(self, parent: Session, work: Work, kind: str, given: Given | None = None) -> None:
        helper = self.helper(parent, "development")
        self._change_begins(work, kind)
        piece = helper.begin(Piece(work, "fix", given))
        span = self.draw(f"{work.name}/fix", self.times.fix)
        self.driver.after(span, "fix", lambda: self.push(helper, piece, kind))

    def push(self, helper: Session, piece: Piece, why: str) -> None:
        work = piece.work
        again = partial(self.push, helper, piece, why)
        if helper.state == "working" and self.offline(helper, "fix", again, github=True):
            return
        piece.over()
        if helper.state != "working":
            return
        if work.open:
            branch = f"trial/{work.name}"
            changed = self._change(work)
            if machine.MIGRATIONS in why:
                changed |= self._migration(work, FIRST_MIGRATION + work.number)
                self.effects["a migration renamed"] += 1
            with self.github.lock:
                sha = self.repo.push(branch, changed, f"Fix {work.name}.", self.author)
                self.github.pushed(self.repo, branch)
            work.pushed.append((self.driver.clock.elapsed(), why, sha))
            self.note(work, f"pushed {sha[:8]} for {why}")
        self.finished(helper)
        self.told(work, "push")

    def resolve(self, session: Session, work: Work, given: Given | None = None) -> None:
        """The main session merges the base into the head itself. For a job of the hub it does so also beside the fix of
        a subagent: a conflict is ordered at once (ADR-1417), and the subagent is told that the branch moved (ADR-1088,
        amendment of 2026-12-27). One that leads itself has no such job and waits for the fix."""
        own = any(one.open and one.work is work and one.kind == "fix" for one in session.pieces)
        self._change_begins(work, machine.CONFLICT, allowed=given is not None and not own)
        piece = session.begin(Piece(work, "conflict", given))
        span = self.draw(f"{work.name}/conflict", self.times.conflict)
        self.driver.after(span, "conflict", lambda: self.merged_base(session, piece))

    def merged_base(self, session: Session, piece: Piece) -> None:
        work, works = piece.work, session.state == "working" and not session.hangs
        if works and self.offline(session, "conflict", partial(self.merged_base, session, piece), github=True):
            return
        piece.over()
        if not works:
            return
        pull = self.repo.pulls[work.number]
        if work.open and self.repo.conflicts(pull):
            with self.github.lock:
                sha = self.repo.take_base(pull, self.author)
                self.github.pushed(self.repo, pull.head)
            work.pushed.append((self.driver.clock.elapsed(), "conflict", sha))
            self.note(work, f"merged the base: {sha[:8]}")
            self.effects["a conflict resolved"] += 1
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
                self.github.end_run(repo, run, conclusion, LOST_RUNNER if conclusion == "cancelled" else ())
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
            if ident is not None and self.arrives(number):
                QUEUE.enqueue(Key.pull(ident, number), reason)

        for span in self.deliveries(number):
            self.driver.after(span, "webhook", tell)

    def repo_id(self) -> UUID | None:
        if self._repo_id is None:
            rows = self.process.rows("SELECT id FROM hub.core_repo WHERE lower(full_name) = %s", REPO.lower())
            self._repo_id = rows[0][0] if rows else None
        return self._repo_id

    # --- the sample ---

    def look(self, labels: Collection[str]) -> None:
        """The events `labels` are over (`Driver.on_events`): look at once when an actor did something or the hub stored
        what it decided, so that no wait seems shorter or longer than it was."""
        wrote = self.process.wrote()
        if wrote or any(not (label in QUIET or label.startswith(JOB)) for label in labels):
            self.sample()

    def look_at(self, at: float) -> None:
        """At `at` something that explained a wait is over by the time alone: look right after it, once."""
        if at not in self._moments and at >= self.driver.clock.elapsed():
            self._moments.add(at)
            self.driver.at(at + JUST_AFTER, "look", lambda: None)

    def sample(self) -> None:
        """What each open pull request waits for now, by the hub's own state of it, and how many are worked on. It is
        looked at after every change (`look`) and every `Times.sample` seconds besides."""
        now = self.driver.clock.elapsed()
        states, unread = self._kept()
        active: Counter[str] = Counter()
        reviews: Counter[str] = Counter()
        for number, work in self.works.items():
            reviews[work.task] += len(work.reviewing)
            if not work.open:
                if work.ended is not None:
                    work.closed(work.ended)
                continue
            active[work.task] += sum(work.busy.values()) > 0
            work.seen = work.seen or number in states
            found = states.get(number) or unread.get(work.task)
            begin = self._waits_since(found, work)
            if begin is not None:
                self.look_at((begin - START + UNDELIVERED).total_seconds())
            reason = self.reason(found, work, begin)
            idle = self.idles(work, reason, None if found is None else found.head)
            work.sampled(now, reason, idle=idle)
        for task, count in active.items():
            self.tasks[task].most_active = max(self.tasks[task].most_active, count)
        for task, count in reviews.items():
            self.tasks[task].most_reviews = max(self.tasks[task].most_reviews, count)
        self.samples.append(sum(active.values()))
        self.reviews.append(sum(reviews.values()))

    def _kept(self) -> tuple[dict[int, machine.State], dict[str, machine.State]]:
        """The hub's state of each pull request, and that of each task none of whose pull requests it has read. Only
        what it wrote since the last look is read again."""
        marks = {str(task): str(mark) for task, mark in self.process.rows(MARKS)}
        changed = [task for task, mark in marks.items() if self._marks.get(task) != mark]
        if not changed:
            return self._found
        self._marks = marks
        for task, value in self.process.rows(KEPT_OF, changed):
            self._failures(task, value or {})
            self._states[task] = states_of(value or {})
            for state in self._states[task]:
                self._told_apart(task, state)
        states: dict[int, machine.State] = {}
        unread: dict[str, machine.State] = {}
        for task, own in self._states.items():
            for state in own:
                # beside the machine's own state of a pull request a hand-back that is ending says nothing
                ending = state.step == machine.HANDED_BACK and state.number in states
                if state.number is None and state.start_reason in UNREAD:
                    unread[task] = state
                elif state.number is not None and (state.repo or REPO).lower() == REPO.lower() and not ending:
                    states[state.number] = state
        self._found = (states, unread)
        return self._found

    def _waits_since(self, state: machine.State | None, work: Work) -> datetime | None:
        """Since when a session could get the job of `state` that none got yet (`offered`); None without such a job.
        One the hub takes back and orders again under another ID, with no delivery and no other reason between, is the
        same wait and goes on from its first begin, unless the new one waited for a turn itself. While a person leads
        nobody can get a job, though the hub still keeps the last one: the wait ends, and a later job begins its own."""
        if self.tasks[work.task].person_leads:
            self._begun.pop(work.number, None)
            return None
        order = None if state is None else state.order
        if state is None or order is None or order.delivered_at is not None:
            if order is not None or (state is not None and state.wait_reason not in (None, machine.SILENT)):
                self._begun.pop(work.number, None)
            return None
        freed = self._parking(order, self.tasks[work.task])
        job, begin = (order.kind, order.reason, order.run, order.head), offered(order, freed)
        before = self._begun.get(work.number)
        if freed is None and before is not None and before[0] == job:
            begin = min(begin, before[1])
        self._begun[work.number] = (job, begin)
        return begin

    def _parking(self, order: machine.Order, task: Task) -> datetime | None:
        """When the turn a parked job waited for ended (`machine.Order.parked`), by the crew's own looks and not by what
        the hub says: a job parked while the main session has no turn waits for none, so it confirms nothing. None for
        one that never waited for a turn, or still does. A review waits for no turn, so one is never parked (ADR-4700
        point 6)."""
        if order.kind in (machine.REVIEW_1, machine.REVIEW_2):
            return None
        ident, main = str(order.id), self.main_of(task)
        if order.parked and main is not None and main.state == "working":
            self._parked[ident] = None
        elif ident in self._parked and self._parked[ident] is None:
            self._parked[ident] = self.driver.clock()
        return self._parked.get(ident)

    def idles(self, work: Work, reason: str | None, head: str | None) -> bool:
        """Whether the hub names, at its `head`, work nobody does or a run nobody has open, and no disturbance explains
        it. The end of a run may stay unknown to the hub only while GitHub refuses it and until it has read again
        (`READ_AGAIN`), whatever became of the session: a lost or late delivery is found by the hub's own reading. A
        session that crashed, hangs or is away explains only what a session has to do, so also a job `rerun`."""
        if reason is None or self.unread(work, head):
            return False
        if reason.endswith(NO_RUN):
            if self._blind():
                return False
            if reason == ENDED_CHECKS:
                return True
        elif not reason.endswith(IDLE):
            return False
        return self.trouble(self.tasks[work.task]) is None

    def _blind(self) -> bool:
        """Whether GitHub refuses the hub now, or did until so short ago that the hub may not have read again."""
        now = self.driver.clock.elapsed()
        return any(first <= now < last + READ_AGAIN for first, last in self.hub_refused)

    def _runs(self, work: Work) -> bool:
        """Whether GitHub has an open run of the head the pull request has now."""
        head = self.repo.head_of(self.repo.pulls[work.number])
        idents = {check.run for check in self.repo.checks.get(head, ()) if check.run is not None}
        runs = [self.repo.runs[ident] for ident in idents if ident in self.repo.runs]
        return any(run.sha == head and run.status != "completed" for run in runs)

    def trouble(self, task: Task) -> str | None:
        """What explains now that nobody does the work the hub names: the main session crashed and the hub still has
        time to replace it (`REPLACED`), its turn hangs, or its device is away. An outage of GitHub does not: a session
        that wants to push then is still at work, and only a new head the hub cannot read excuses it (`unread`)."""
        main = None if task.main is None else self.sessions[task.main]
        if main is None:
            return None
        if main.crashed is not None:
            return "crash" if self.driver.clock.elapsed() - main.crashed <= REPLACED else None
        if main.hangs:
            return "hang"
        return "lost device" if main.device.id in self.lost else None

    def _failures(self, task: str, value: Mapping[str, Any]) -> None:
        """The decisions of the task the hub shows as failing (`agent_hub.coordinator.failing`, `step_failed`)."""
        kept = value.get(failing.FAILED)
        for key in kept if isinstance(kept, Mapping) else ():
            shown = failing.shown(kept, [key])
            if shown is not None:
                name = self.tasks[task].id_key if task in self.tasks else task
                self.failing.setdefault(f"{name} {key}", (self.driver.clock.elapsed(), shown.error))

    def _told_apart(self, task: str, state: machine.State) -> None:
        """Whether the hub keeps `state` for the task that published its pull request, and leaves one outside the core
        repositories to its session (`Crew.mixed`)."""
        name = f"{state.repo}#{state.number}"
        order = state.order
        if state.repo is None or state.number is None:
            return
        if state.repo.lower() == REPO.lower():
            work = self.works.get(state.number)
            if work is not None and work.task != task:
                self.mixed.add(f"{name} of {work.name} is led in another task")
        elif order is not None and order.kind != machine.HAND_BACK:
            self.mixed.add(f"{name} outside the core repositories got the job {order.kind}")

    def reason(self, state: machine.State | None, work: Work, begin: datetime | None) -> str | None:
        """What `work` waits for now; `begin` is that of its job no session got yet (`_waits_since`)."""
        task = self.tasks[work.task]
        if task.person_leads:
            return "person: the working mode is off"
        main = None if task.main is None else self.sessions[task.main]
        found = reason_of(state, work, self.driver.clock(), begin)
        if found is None and main is not None and main.device.id in self.lost:
            return "disturbance: the device is away"
        if state is None and not work.seen and work.published is not None and self._hidden(work.published):
            return "disturbance: GitHub refuses the hub, which never read the pull request"
        return None if found is None else f"{found}{self._untrue(found, work, main)}"

    def _untrue(self, found: str, work: Work, main: Session | None) -> str:
        """What the trial's own world says against `found`, where that is a wait the hub names: nobody does the work, no
        run is open, the devices do not confirm it, or no earlier pull request is open; empty without an objection."""
        named = found.removeprefix("wait: ")
        if named == found:
            return ""
        if named in WORKED | TURNS and sum(work.busy.values()) == 0:
            at_work = main is not None and main.state == "working" and not main.hangs
            if named not in TURNS or not at_work:
                return IDLE
        if named in CHECKED and not self._runs(work):
            return NO_RUN
        if named in OF_DEVICES and not self.confirmed(named, main):
            return WRONG
        if named == machine.EARLIER_OPEN and not self._earlier(self.repo.pulls[work.number]) and not self._blind():
            return NO_EARLIER
        return ""

    def confirmed(self, named: str, main: Session | None) -> bool:
        """Whether the trial's own devices confirm the reason `named` of `OF_DEVICES`. The session is offline while its
        device is away and for `JUST_BACK` after that. No device can take the next session only while every one is away,
        since each reports free places all the time (`CAPACITY`). No session of a trial is paused and no device gets a
        new runner, so those two are never true; a disturbance that brings one about must say so here."""
        if named == machine.NO_DEVICE:
            return all(device.id in self.lost for device in self.devices)
        if named != machine.SESSION_OFFLINE or main is None:
            return False
        back = self.back.get(main.device.id)
        return main.device.id in self.lost or (back is not None and self.driver.clock.elapsed() - back < JUST_BACK)


def states_of(value: Mapping[str, Any]) -> list[machine.State]:
    """The states of a driver state: the newest pull request's, then those of the task's other open ones. One the hub
    itself cannot read is none, as for the hub (`failing.readable`); its pull request then has no reason."""
    own = {key: item for key, item in value.items() if key not in ("others", failing.FAILED)}
    kept = [*([own] if own else []), *(value.get("others") or {}).values()]
    return [state for state in map(failing.readable, kept) if state is not None]


def offered(order: machine.Order, freed: datetime | None) -> datetime:
    """Since when a session could get the job: since its order, or since the end of the turn it waited for
    (`machine.Order.offered`), from which the hub counts its delivery anew (ADR-4700 point 6). The hub's word for that
    end counts only for a job the trial itself saw wait for a turn, and never for a time after `freed`, when it saw that
    the turn was over: a wrong word would else hide how long nobody got the job."""
    if freed is None or order.offered is None:
        return order.at
    return max(order.at, min(order.offered, freed))


def reason_of(state: machine.State | None, work: Work, now: datetime, begin: datetime | None = None) -> str | None:
    """What a pull request waits for: work an actor really does, the hub's named reason, or a job on its way for at most
    `UNDELIVERED` after `begin` (`Crew._waits_since`; its order without one), then what the hub says on the job itself
    (`machine.Order.parked`, `machine.Order.held`), as its list of pull requests shows it; None without any. `silent` is
    the hub's word for having no reason, so it is none."""
    for kind, count in work.busy.items():
        if count > 0:
            return f"work: {kind}"
    if state is None:
        return None
    order, named = state.order, state.wait_reason or state.start_reason
    if named is not None and named != machine.SILENT:
        return f"wait: {named}"
    if order is None or order.delivered_at is not None:
        return None
    if now - (begin or order.at) <= UNDELIVERED:
        return f"job: {order.kind} (undelivered)"
    waits = machine.PARKED if order.parked else order.held
    return None if waits is None else f"wait: {waits}"
