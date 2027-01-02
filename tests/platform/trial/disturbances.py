"""The profiles of a trial: how many tasks and pull requests, what their reviews find, and what goes wrong meanwhile.

Each disturbance is also a profile of its own (`PROFILES`), `fast` the first one to look at after a change of the
coordinator and `all` every one together. The times are virtual minutes after the start (`WINDOWS`). Each disturbance
names the effects it must have had (`Disturbance.effects`): a trial in which one of them never happened fails, since it
proved nothing about it. It also explains the refusals and logged errors it brings with it, each only from the moment of
a fault on and for the time its errors can still come (`_excuse`); every other one fails.

`REACHED` says where a trial meets each gap of `docs/platform/coordinator-investigation.md`, `NOT_REACHED`, named in
every result, which it does not meet or does not judge, and why.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

import httpx

from agent_hub.automerge.reads import READ_REASONS
from agent_hub.coordinator import machine
from tests.platform.trial.actors import (
    NO_ORDER,
    READ_AGAIN,
    WORKED,
    Crew,
    Explained,
    Plan,
    Session,
    Task,
    Work,
    body_of,
)
from tests.platform.trial.clock import START
from tests.platform.trial.driver import IN_PASS
from tests.platform.trial.github import DEFAULT, JOBS, OUTSIDE, Repo, Run, Write

MINUTE = 60.0
MOVES_EVERY = 7 * MINUTE
"""How often the base moves by a merge of somebody else in the profile `moving_base`."""
RESTART_EVERY = 5 * MINUTE
DIES_AFTER_WRITE = 4
"""The hub ends after every so manieth write GitHub took and before the hub learns of it."""
HANGS = 180 * MINUTE
MOVED_AFTER = 10.0
"""The minutes after the loss of a device by which the hub must have moved its tasks: twice what it waits itself, so
that a restart or a pass that found a row locked has room."""
STRANGER = "dev-two"
"""The person who acts on GitHub beside the sessions."""
WINDOWS: dict[str, tuple[tuple[float, float], tuple[float, float]]] = {
    "github_down": ((20, 25), (22, 27)),
    "github_down_long": ((25, 145), (65, 185)),
    "primary_limit": ((20, 45), (30, 55)),
    "secondary_limit": ((15, 19), (15, 19)),
    "secondary_limit again": ((35, 39), (58, 62)),
    "red_base": ((15, 75), (30, 90)),
    "lost_device": ((20, 50), (40, 70)),
}
"""From and until which minute each of these lasts: alone, early enough for a small trial, and beside all others, where
no two of GitHub's troubles may hide each other."""
AFTERWARDS = 15.0
"""The minutes after a trouble of GitHub in which its errors may still come."""
AT_ONCE = 1.0
"""The minutes after a fault in which the pass that met it logs its error: a pass takes no virtual time, and one beside
it may be a second ahead."""
LATE_START = 20.0
"""The minutes after a refused start of a light workflow in which the hub may call it late: it does so after 15 minutes
(`machine.LATE_AFTER`), and only once it has read the head again."""
LATE_WEBHOOK = 20.0
"""The most minutes a delivery comes late; the hub's own reading finds a lost one sooner."""
UNHEARD = 10.0
"""The minutes in which the hub must find the end of a check no notice told it of (`invariants.MISSED_MINUTES`)."""
ON_ITS_WAY = 35.0
"""The minutes a review that began before a person pushed or closed can still take: the turn that reads its job, the
longest review and the minutes its record is given again (`actors.Times`)."""
AT_GITHUB = r"^agent_hub\.(pulls|prflow|merging|automerge|dfx_app|cistart|github\w*)\b(?s:.*)"
"""The begin of an error of what reads, writes and merges at GitHub. Alone it explains nothing: the error must also name
the code of a refused request."""
DOWN = rf"{AT_GITHUB}\b(unavailable|http_503|token_unavailable|token_http_503)\b"
LIMITED = rf"{AT_GITHUB}\b(rate_limited|throttled|http_403|token_rate_limited|token_throttled)\b"
OF_LATE_STEPS = (
    r"\b(late|light_late|review_late|head_not_seen)\b|^agent_hub\.prflow\S* prflow start missing |^record waits: 503\b"
)
"""What follows from a refused request without naming its code: a late start of the light checks or of a review, and a
head the hub could not read yet. A decision of the hub that fails is none of them."""
OF_TOKENS = r"\b(401|unauthorized|token_refused)\b"
OF_LIGHT_STARTS = r"^agent_hub\.(prflow|cistart)\b(?s:.*)\b(502|http_502|unavailable)\b|\blight_late\b"
OF_MERGES = r"^agent_hub\.merging\S* merging\.execute .*\bfailed\b(?s:.*)\b(502|http_502|unavailable)\b"
OF_LATE_FACTS = r"^agent_hub\.automerge\S* pulls\.facts late: "
"""The hub's error over the pull requests whose facts it has read too late. By itself it names only the five longest
waits (`hubfacts.LATE_SHOWN`); in a trial it names every one (`process.HubProcess._patched`), so each is judged."""
LAST_LIGHT = "platform-pr-check.yml"
"""The light workflow that ends last of a head's (`actors.Times`)."""
ITSELF = "the trial itself"
REACHED: Mapping[str, tuple[str, ...]] = {
    "G1": ("light_start_fails", "runner_failure"),
    "G2": ("merge_fails",),
    "G3": ("github_down_long",),
    "G4": ("hanging_turn",),
    "G5": ("twelve_rounds",),
    "G9": (ITSELF,),
    "G10": (ITSELF,),
    "G11": (ITSELF,),
    "G16": (ITSELF,),
    "G17": ("red_base",),
    "G18": ("migrations",),
    "G19": ("mutual_order",),
}
"""Where a trial meets each gap: the disturbance, or every trial by itself - the load (G9), the many tasks (G10), the
publishing turn that goes on over several pull requests and holds the first review (G11, the wait `turn_open`), and the
turn of each closing job (G16, in the turns per pull request)."""
NOT_REACHED = (
    "G6: an error in one pull request that stops the others of its task: repaired, and no such error is provoked here;"
    " a decision of the hub that fails three times in a row fails the trial",
    "G7: switching the hub's lead off for a whole workgroup",
    "G8: an open pull request of a closed task",
    "G12: what a session does by itself when the hub orders nothing: a session of the trial acts only on jobs",
    "G13: the rest of a person's instruction after a job",
    "G14: a restart of the runner",
    "G15: heavy runs and their rows",
    "G20: a review that waits for a device",
    "G21: that the two rules which carry a review to a new head disagree: only a merge on a wrong review fails",
    "G22: a refused start of a review for want of a device",
    "G23: a held back job that is audited as undelivered: the trial reads no audit row",
    "G24: a wait for a person that is really one for a session: it is counted under the hub's name and not judged",
    "G25: the head of a fork, whose wait the hub ends after 15 minutes: the trial has no fork",
    "G26: a change of the responsible task",
    "G27: the missing alert on a late or silent step: the trial has no monitoring, it judges the waits itself",
    "G28: a delivery of a webhook that always fails",
)


def _task(crew: Crew, place: int) -> Task:
    """The task at `place` of all, counted around, so that a small trial has every disturbance as well."""
    tasks = list(crew.tasks.values())
    return tasks[place % len(tasks)]


def _when(crew: Crew, first: float, label: str, act: Callable[[], bool]) -> None:
    """Try `act` every minute from the minute `first` on until it says that it did it."""

    def attempt() -> None:
        if not act():
            crew.driver.after(MINUTE, label, attempt)

    crew.driver.after(first * MINUTE, label, attempt)


def _window(name: str, alone: bool) -> tuple[float, float]:
    return WINDOWS[name][0 if alone else 1]


def _within(crew: Crew, window: tuple[float, float]) -> bool:
    return window[0] * MINUTE <= crew.driver.clock.elapsed() < window[1] * MINUTE


def _refuses(crew: Crew, window: tuple[float, float]) -> None:
    """GitHub refuses the hub in the window (`Crew.hub_refused`). That alone explains no error (`_refused`)."""
    first, last = window[0] * MINUTE, window[1] * MINUTE
    crew.hub_refused.append((first, last))
    crew.look_at(first)
    crew.look_at(last + READ_AGAIN)


def _refused(crew: Crew, name: str, pattern: str, pause: float = 0.0) -> None:
    """GitHub refused the hub a request now and, for a limit, named a `pause` in minutes, in which the hub refuses its
    own requests by the same code. That explains the errors with the code, and for longer what comes late by it."""
    _excuse(crew, name, pattern, pause + AT_ONCE)
    _excuse(crew, name, OF_LATE_STEPS, pause + AFTERWARDS)


def _excuse(crew: Crew, name: str, pattern: str, minutes: float, pull: int | None = None) -> None:
    """The disturbance `name` did its harm now: it explains what `pattern` finds from now on for `minutes`, of `pull`
    alone when it is named. A span that still runs only gets a later end, so many faults leave few spans."""
    now = crew.driver.clock.elapsed()
    found = Explained(name, pattern, now, now + minutes * MINUTE, pull)
    for place, one in enumerate(crew.explained):
        if (one.name, one.pattern, one.pull) == (name, pattern, pull) and one.first <= now <= one.last:
            crew.explained[place] = replace(one, last=max(one.last, found.last))
            return
    crew.explained.append(found)


# --- sessions and devices ---


def _crash(crew: Crew, _alone: bool) -> None:
    """The main session of the first task ends without a word: once after a job was delivered to it and before it acted
    on it, and once more while it rests beside open pull requests."""
    task = _task(crew, 0)
    done = {"delivered": False}
    taken = crew.act

    def act(session, work, order):  # type: ignore[no-untyped-def]
        if session.task == task.id and not done["delivered"]:
            done["delivered"] = True
            crew.crash(task, "after a delivery")
        taken(session, work, order)

    def rests() -> bool:
        session = crew.main_of(task)
        if session is None or session.state == "working" or not any(work.open for work in task.works):
            return False
        if session.device.id in crew.lost:  # it could not report the end
            return False
        crew.crash(task, "at rest")
        return True

    crew.act = act  # type: ignore[method-assign]
    _when(crew, 25, "crash", rests)


def _crash_before(crew: Crew, _alone: bool) -> None:
    """The main session of the second task ends when its device has asked for a job and has not reported it yet."""
    task = _task(crew, 1)
    done = {"crashed": False}
    taken = crew.take

    def take(device, notice):  # type: ignore[no-untyped-def]
        main = crew.main_of(task)
        # a job that reached another device is wrong, and `Crew.take` says so
        own = main is not None and (notice["session_id"], device.id) == (main.id, main.device.id)
        if own and not done["crashed"]:
            done["crashed"] = True
            crew.crash(task, "before the report of a delivery")
            return
        taken(device, notice)

    crew.take = take  # type: ignore[method-assign]


def _hanging_turn(crew: Crew, _alone: bool) -> None:
    """A turn of the main session of the third task never ends once it got a job; three hours later the session is
    ended from outside."""
    task = _task(crew, 2)
    done = {"hung": False}
    taken = crew.act

    def act(session, work, order):  # type: ignore[no-untyped-def]
        if session.task == task.id and not done["hung"]:
            done["hung"] = True
            crew.hang(session)
            crew.driver.after(HANGS, "hang", lambda: ended(session))
        taken(session, work, order)

    def ended(session: Session) -> None:
        if crew.main_of(task) is session and not crew.offline(session, "hang", lambda: ended(session)):
            crew.crash(task, "after it hung")

    crew.act = act  # type: ignore[method-assign]


def _suspended(crew: Crew, _alone: bool) -> None:
    """Every main session that rests is suspended a few minutes later, as a device frees its memory."""

    def suspend() -> None:
        for task in crew.tasks.values():
            session = crew.main_of(task)
            if session is not None and session.state == "idle" and session.device.id not in crew.lost:
                crew.process.desk.transition(session.id, "suspended", device=session.device)
                session.state = "suspended"

    crew.driver.every(5 * MINUTE, "suspend", suspend, 5 * MINUTE)


def _lost_device(crew: Crew, alone: bool) -> None:
    """The first device loses its connection for half an hour. The hub takes a device away for five minutes as failed
    (`agent_hub.config.DEFAULT_DEVICE_FAILOVER_SECONDS`), so `MOVED_AFTER` minutes after the loss it must have moved
    every main session with open pull requests that was on it (`Crew.moved`); a later move counts for nothing."""
    device = crew.devices[0]
    first, last = _window("lost_device", alone)
    held: list[tuple[Session, bool]] = []

    def lose() -> None:
        crew.leaves(device)
        for task in crew.tasks.values():
            session = crew.main_of(task)
            if session is not None and session.device.id == device.id and any(work.open for work in task.works):
                held.append((session, session.state == "working"))
        crew.effects["a device with open pull requests was away"] += len(held)

    def judge() -> None:
        moved = [crew.moved(session, worked=worked) for session, worked in held]
        crew.effects["the hub moved every task of the lost device"] += bool(moved) and all(moved)

    crew.driver.after(first * MINUTE, "device", lose)
    crew.driver.after((first + MOVED_AFTER) * MINUTE, "device", judge)
    crew.driver.after(last * MINUTE, "device", lambda: crew.returned(device))


# --- the hub ---


def _restarts(crew: Crew, _alone: bool) -> None:
    """The hub ends and starts again every few minutes, wherever its work stands."""

    def restart() -> None:
        crew.effects["the hub restarted beside open pull requests"] += any(work.open for work in crew.planned)
        crew.process.restart()

    crew.driver.every(RESTART_EVERY, "restart", restart, RESTART_EVERY)


def _dies_after_write(crew: Crew, _alone: bool) -> None:
    """The hub ends right after GitHub took a write of it, before it learns or stores that."""
    seen = {"writes": 0}

    def written(write: Write) -> None:
        seen["writes"] += write.effect
        if write.effect and seen["writes"] % DIES_AFTER_WRITE == 0:
            crew.effects["the hub died after a write"] += IN_PASS.get()
            crew.driver.die()

    crew.github.after_write = written


# --- GitHub ---


def _fault(crew: Crew, effect: str, answer: Callable[[httpx.Request], httpx.Response | None]) -> None:
    """Answer requests with `answer` before the state sees them, after the faults that are there already; each answer
    is the `effect`."""
    before = crew.github.fault

    def fault(request: httpx.Request) -> httpx.Response | None:
        found = None if before is None else before(request)
        if found is None:
            found = answer(request)
            crew.effects[effect] += found is not None
        return found

    crew.github.fault = fault


def _expired_tokens(crew: Crew, _alone: bool) -> None:
    """Every installation token is refused from time to time before the end its answer named, also inside a pass."""
    asked = {"count": 0}

    def expire(_request: httpx.Request) -> None:
        asked["count"] += 1
        if asked["count"] % 700 == 0:  # in the middle of whatever step asks then
            crew.github.expire_tokens()

    _fault(crew, "a token expired inside a step", expire)
    crew.github.on_expired = lambda: _excuse(crew, "expired_tokens", OF_TOKENS, AT_ONCE)
    crew.driver.every(11 * MINUTE, "tokens", crew.github.expire_tokens, 11 * MINUTE)


def _down(name: str, effect: str) -> Callable[[Crew, bool], None]:
    """GitHub is down for everybody: also a session and a person wait with what they want of it (`Crew.away`)."""

    def begin(crew: Crew, alone: bool) -> None:
        window = _window(name, alone)
        crew.github_away.append((window[0] * MINUTE, window[1] * MINUTE))

        def answer(_request: httpx.Request) -> httpx.Response | None:
            if not _within(crew, window):
                return None
            _refused(crew, name, DOWN)
            return httpx.Response(503, json={"message": "Unavailable"})

        _fault(crew, effect, answer)
        _refuses(crew, window)

    return begin


def _primary_limit(crew: Crew, alone: bool) -> None:
    """The hourly budget of the App is used up for 25 minutes."""
    window = _window("primary_limit", alone)

    def answer(request: httpx.Request) -> httpx.Response | None:
        if not _within(crew, window) or request.url.path.startswith("/app"):
            return None
        _refused(crew, "primary_limit", LIMITED, window[1] - crew.driver.clock.elapsed() / MINUTE)
        end = int(crew.driver.clock.epoch() - crew.driver.clock.elapsed() + window[1] * MINUTE)
        limit = {
            "x-ratelimit-limit": "15000",
            "x-ratelimit-remaining": "0",
            "x-ratelimit-used": "15000",
            "x-ratelimit-reset": str(end),
            "x-ratelimit-resource": "graphql" if request.url.path == "/graphql" else "core",
        }
        text = {"message": "API rate limit exceeded for installation."}
        return httpx.Response(403, json=text, headers=limit)

    _fault(crew, "a request over the hourly budget", answer)
    _refuses(crew, window)


def _secondary_limit(crew: Crew, alone: bool) -> None:
    """GitHub asks for a pause of a minute, for four minutes, twice."""
    for name, effect in (
        ("secondary_limit", "a request during the first pause GitHub asked for"),
        ("secondary_limit again", "a request during the second pause GitHub asked for"),
    ):
        window = _window(name, alone)
        _fault(crew, effect, _paused(crew, name, window))
        _refuses(crew, window)


def _paused(crew: Crew, name: str, window: tuple[float, float]) -> Callable[[httpx.Request], httpx.Response | None]:
    def answer(request: httpx.Request) -> httpx.Response | None:
        if not _within(crew, window) or request.url.path.startswith("/app"):
            return None
        _refused(crew, name, LIMITED, 1.0)
        text = {"message": "You have exceeded a secondary rate limit. Please wait a few minutes before you try again."}
        return httpx.Response(403, json=text, headers={"retry-after": "60", "x-ratelimit-remaining": "9000"})

    return answer


def _light_start_fails(crew: Crew, _alone: bool) -> None:
    """Every third start of a light workflow is answered with an error, and no run begins. The hub starts two workflows
    of a head at once and counts such a start as not carried out, though the other one runs. Until it has read that run,
    which a lost or late notice delays, it calls the start of this head missing; of no other one."""
    asked = {"count": 0}

    def answer(request: httpx.Request) -> httpx.Response | None:
        if not request.url.path.endswith("/dispatches"):
            return None
        asked["count"] += 1
        if asked["count"] % 3 != 1:
            return None
        _excuse(crew, "light_start_fails", OF_LIGHT_STARTS, LATE_START)
        inputs = json.loads(request.content).get("inputs") or {}
        number, head = re.escape(str(inputs.get("pr"))), re.escape(str(inputs.get("head")))
        missing = rf"^agent_hub\.prflow\S* prflow start missing repo=\S+ number={number} head={head}: "
        _excuse(crew, "light_start_fails", missing, LATE_START)
        return httpx.Response(502, json={"message": "Bad Gateway"})

    _fault(crew, "a start of the light checks failed", answer)


def _merge_fails(crew: Crew, _alone: bool) -> None:
    """The merge calls of every second pull request fail for five minutes from the first one on."""
    began: dict[str, float] = {}

    def answer(request: httpx.Request) -> httpx.Response | None:
        path = request.url.path
        if request.method != "PUT" or not path.endswith("/merge") or int(path.split("/")[-2]) % 2 == 0:
            return None
        now = crew.driver.clock.elapsed()
        if now >= began.setdefault(path, now) + 5 * MINUTE:
            return None
        _excuse(crew, "merge_fails", OF_MERGES, AT_ONCE)
        return httpx.Response(502, json={"message": "Bad Gateway"})

    _fault(crew, "a merge call failed", answer)


def _unheard(crew: Crew, number: int) -> None:
    """A notice of the pull request does not reach the hub in time: for a while its facts may be late, and the hub may
    not know the head it has now. That explains nothing of another pull request or of another head."""
    head = crew.repo.head_of(crew.repo.pulls[number])
    _excuse(crew, "webhooks", OF_LATE_FACTS, LATE_WEBHOOK + AFTERWARDS, number)
    record = rf"^record (?s:.*)\bhead_not_seen\b(?s:.*) \(#{number} at {head[:8]}\)$"
    _excuse(crew, "webhooks", record, LATE_WEBHOOK + AFTERWARDS)


def _heard_of(crew: Crew, number: int) -> None:
    """The pull request has a new head: what a notice of the one before explained ends with it."""
    end = crew.driver.clock.elapsed() + AT_ONCE * MINUTE
    for place, one in enumerate(crew.explained):
        if (one.name, one.pull) == ("webhooks", number):
            crew.explained[place] = replace(one, last=min(one.last, end))


def _webhooks(crew: Crew, _alone: bool) -> None:
    """Of ten deliveries one is lost, two come 5 to 20 minutes late and two come twice; and of one final light check no
    notice arrives at all (`_unheard_check`)."""
    usual = crew.deliveries
    heads: dict[int, str] = {}

    def deliveries(number: int) -> list[float]:
        found = usual(number)
        head = crew.repo.head_of(crew.repo.pulls[number])
        if heads.setdefault(number, head) != head:
            heads[number] = head
            _heard_of(crew, number)
        lot = crew.draw(f"lot/{number}", (0, 10))
        if lot < 3:
            _unheard(crew, number)
        if lot < 1:
            crew.effects["a webhook was lost"] += 1
            return []
        if lot < 3:
            crew.effects["a webhook came late"] += 1
            return [crew.draw(f"late/{number}", (5 * MINUTE, LATE_WEBHOOK * MINUTE))]
        if lot < 5:
            crew.effects["a webhook came twice"] += 1
            return [*found, found[0] + 1]
        return found

    crew.deliveries = deliveries
    _unheard_check(crew)


@dataclass
class _Unheard:
    """The final light check no notice tells the hub of."""

    work: Work | None = None
    head: str = ""
    at: float = 0.0
    done: bool = False


def _awaited(crew: Crew, work: Work, head: str) -> bool:
    """Whether the hub says that it waits for the checks of `work` at `head`; what it says of another head says nothing
    of this one."""
    return any(
        (state.number, state.head, state.wait_reason) == (work.number, head, machine.CHECKS_PENDING)
        for state in crew.states(work.task)
    )


NO_PROGRESS = frozenset(
    {
        *(machine.CHECKS_PENDING, machine.CHECKS_HELD, machine.LIGHT_MISSING, machine.RERUN_PENDING),
        *(machine.BASE_RED, machine.SILENT, machine.SESSION_ASKED),
        *(machine.AUTO_FIX, machine.CONFLICT_LIST, machine.TURN_OPEN, machine.MERGE_UNKNOWN, machine.CHANGE_UNREAD),
        *(machine.NO_CHANGE_YET, machine.FORK_HEAD, machine.CARRY_PENDING, machine.REVIEW2_UNREAD),
        *WORKED,
        *READ_REASONS,
    }
)
"""The reasons of the hub that do not show that it knows the end of a check: it waits for one still, it could not read,
also where the checks only look held (`Facts.light_unread`), it names work somebody does, which may have begun before
that end, or the machine names it whatever the checks are, as the waits for a conflict, for an open turn, for GitHub's
merge state, for the changed files of the head and for what the hub is to know of a review. `SESSION_ASKED` stands for
every delivered job `ask`, so only the job itself shows something (`_comes_after`)."""
NEXT_JOBS = (machine.REVIEW_2, machine.CLOSING, machine.FIX_CHECKS)
"""The jobs the hub orders once it knows how the light checks of a head ended."""
FINISHED = (*machine.JOB_HOLDS, machine.NOT_MERGED)
"""The reasons of the job `ask` at a finished head, whose every light check passed (`machine._finished`)."""


def _comes_after(order: machine.Order) -> bool:
    """Whether the hub gives the job only once it knows how the light checks ended. It asks also before: for migrations
    in place of a review, which the job then names (`Order.run`), and with `CHECKS_REASON` because its wait for the
    checks is over, which says that it does not know their end."""
    if order.kind == machine.ASK:
        return order.reason in FINISHED and order.run is None
    return order.kind in NEXT_JOBS


def _went_on(crew: Crew, work: Work, head: str, since: float) -> bool:
    """Whether the hub shows that it knows the end of the checks of `work` at `head` at the second `since`: it names
    what comes after them, for this very head. What it says of another head, and no word at all, shows nothing."""
    for state in crew.states(work.task):
        if (state.number, state.head) != (work.number, head):
            continue
        order = state.order
        if order is not None and _comes_after(order) and (order.at - START).total_seconds() >= since:
            return True
        if state.wait_reason is not None and state.wait_reason not in NO_PROGRESS:
            return True
    return False


def _is_final(crew: Crew, run: Run, work: Work) -> bool:
    """Whether the end of `run` is the last one the head of `work` waits for: the newest run of every other light
    workflow (`github.JOBS`) passed at that head, so one that was not started yet still waits."""
    head = crew.repo.head_of(crew.repo.pulls[work.number])
    if run.file != LAST_LIGHT or run.sha != head:
        return False
    others = [one for one in crew.repo.runs.values() if one.sha == head and one is not run]
    newest = {one.file: one.conclusion for one in others if not one.moved}
    passed = all(newest.get(file) == "success" for file in JOBS if file != LAST_LIGHT)
    return passed and all(one.status == "completed" for one in others)


def _unheard_check(crew: Crew) -> None:
    """The first final light check that ends green while the hub waits for it: no notice of its end arrives, and none of
    its pull request either until the hub went on at that head (`_went_on`) or the head is gone, so only the hub's own
    reading can find the end. It counts once the hub went on, or waited for checks longer than it may, at whatever head
    it believes in, which breaks the limit of that wait."""
    found, before = _Unheard(), crew.checks_end

    def same(work: Work) -> bool:
        """Whether `work` is open and still has the head of that check: the notice of a push or of its end arrives."""
        return work.open and crew.repo.head_of(crew.repo.pulls[work.number]) == found.head

    def arrives(number: int) -> bool:
        return found.work is None or found.work.number != number or not same(found.work)

    def ends(repo: Repo, run: Run) -> str:
        conclusion, work = before(repo, run), crew.works.get(run.pull or 0)
        fits = work is not None and work.open and conclusion == "success" and found.work is None and not found.done
        if work is not None and fits and _is_final(crew, run, work) and _awaited(crew, work, run.sha):
            found.work, found.head, found.at = work, run.sha, crew.driver.clock.elapsed()
            _unheard(crew, work.number)
            crew.note(work, "no notice of the end of its final check arrives")
            crew.driver.after(MINUTE, "unheard", watch)
        return conclusion

    def watch() -> None:
        work = found.work
        if work is None:
            return
        stays = same(work)
        knows = stays and _went_on(crew, work, found.head, found.at)
        waits = any(
            (state.number, state.wait_reason) == (work.number, machine.CHECKS_PENDING)
            for state in crew.states(work.task)
        )
        long = waits and crew.driver.clock.elapsed() - found.at > UNHEARD * MINUTE
        if stays and not found.done and (long or knows):
            found.done = True
            crew.effects["no notice of one final check arrived"] += 1
        if stays and not knows:
            crew.driver.after(MINUTE, "unheard", watch)
        else:
            found.work = None

    crew.checks_end = ends
    crew.arrives = arrives


# --- the base and the checks ---


def _moving_base(crew: Crew, _alone: bool) -> None:
    """Somebody else's change reaches the base every few minutes, in a file of its own."""
    moved = {"count": 0}

    def move() -> None:
        if crew.away():
            return
        moved["count"] += 1
        name = f"src/other/change_{moved['count']}.py"
        with crew.github.lock:
            crew.repo.push(DEFAULT, {name: f"CHANGE = {moved['count']}\n"}, "Change another file.", STRANGER)
            crew.github.pushed(crew.repo, DEFAULT)
        crew.effects["the base moved beside open pull requests"] += any(work.open for work in crew.planned)

    crew.driver.every(MOVES_EVERY, "base", move, MOVES_EVERY)


def _ends(crew: Crew, effect: str, conclusion: Callable[[Repo, Run], str | None]) -> None:
    """`conclusion` decides how a run ends, where it says None what decided before; each such end is the `effect`."""
    before = crew.checks_end

    def ends(repo: Repo, run: Run) -> str:
        found = conclusion(repo, run)
        crew.effects[effect] += found is not None
        return found or before(repo, run)

    crew.checks_end = ends


def _red_base(crew: Crew, alone: bool) -> None:
    """The base is broken for an hour: its own run and the tests of every pull request fail, until somebody repairs
    the base."""
    window = _window("red_base", alone)

    def conclusion(_repo: Repo, run: Run) -> str | None:
        failing = run.file == "platform-pr-check.yml" and run.branch != DEFAULT and _within(crew, window)
        return "failure" if failing else None

    def own(_repo: Repo, run: Run) -> str | None:
        failing = run.file == "platform-pr-check.yml" and run.branch == DEFAULT and _within(crew, window)
        return "failure" if failing else None

    def push(text: str) -> bool:
        if crew.away():
            return False
        with crew.github.lock:
            crew.repo.push(DEFAULT, {"src/other/base.py": text}, "Change the base.", STRANGER)
            crew.github.pushed(crew.repo, DEFAULT)
        crew.github.start_run(crew.repo, "platform-pr-check.yml", DEFAULT, "push")
        return True

    _ends(crew, "a run of a pull request failed for the red base", conclusion)
    _ends(crew, "the run of the base failed", own)
    _when(crew, window[0], "base", lambda: push("BROKEN = 1\n"))
    _when(crew, window[1], "base", lambda: push("BROKEN = 0\n"))


def _runner_failure(crew: Crew, _alone: bool) -> None:
    """The first attempt of every third run of a pull request ends because its runner was lost; the next attempt is
    green. The runs of the base are left alone: `red_base` needs its one red run."""
    seen: dict[int, int] = {}

    def conclusion(_repo: Repo, run: Run) -> str | None:
        if run.branch == DEFAULT:
            return None
        place = seen.setdefault(run.id, len(seen))
        return "cancelled" if place % 3 == 0 and run.attempt == 1 else None

    _ends(crew, "a run lost its runner", conclusion)


# --- pull requests ---


def _findings(place: int, plan: Plan) -> Plan:
    """Every second pull request gets findings in one to three rounds of Review 1, every fifth one in Review 2."""
    rounds = dict(plan.rounds)
    if place % 2:
        rounds[1] = 1 + place // 2 % 3
    if place % 5 == 4:
        rounds[2] = 1
    return replace(plan, rounds=rounds)


def _twelve_rounds(place: int, plan: Plan) -> Plan:
    """The first pull request gets findings twelve times."""
    return replace(plan, rounds={**plan.rounds, 1: 12}) if place == 0 else plan


def _conflicts(place: int, plan: Plan) -> Plan:
    """Two of five pull requests change one file, so the later of them conflicts once the earlier is merged."""
    return replace(plan, shared=place % 5 < 2)


def _migrations(place: int, plan: Plan) -> Plan:
    """Two of ten pull requests add a migration of the same ID, so the later one must rename it."""
    return replace(plan, migration=place % 10 in (1, 2))


def _side_by_side(place: int, plan: Plan) -> Plan:
    """The last two of five pull requests come right after the one before, so the reviews of three are due at once and
    must run beside each other."""
    return replace(plan, at_once=place % 5 in (3, 4))


def _mutual_order(crew: Crew, _alone: bool) -> None:
    """Two pull requests of the first task name each other in their merge order. No person helps: the hub must find the
    ring and give a session the job to correct the text of exactly one of them (`machine.MERGE_RING`,
    `Crew.unordered`). When it never does, both stay open and the trial fails; when both get it, the second is a wrong
    job (`Crew._one_of_the_ring`)."""

    def name() -> bool:
        found = _task(crew, 0).works[:2]
        if len(found) < 2 or not all(work.open for work in found) or crew.away():
            return False
        for work, other in (found, found[::-1]):
            text = body_of(work.name).replace(NO_ORDER, f"- Merge order: after #{other.number}")
            crew.github.edit(crew.repo, crew.repo.pulls[work.number], text)
            crew.note(work, f"names #{other.number} as the earlier one")
        return True

    _when(crew, 8, "order", name)


def _outside(crew: Crew, _alone: bool) -> None:
    """The first task also opens a pull request in a repository that is no core repository; the hub must leave it to
    the session and must not mix it with the pull request of the same number (`Crew.mixed`)."""

    def publish() -> bool:
        session = crew.main_of(_task(crew, 0))
        repo = crew.github.repos[OUTSIDE.lower()]
        if session is None or session.device.id in crew.lost or not crew.repo.pulls or crew.away():
            return False
        repo.branches["outside"] = repo.branches[DEFAULT]
        repo.push("outside", {"src/outside.py": "OUTSIDE = 1\n"}, "Change outside.", crew.author)
        title = f"{session.task[:8]} - Invented change outside"
        pull = crew.github.open_pull(repo, "outside", title, body_of("outside"), crew.author)
        crew.created(session, OUTSIDE, pull.number)
        same = pull.number in crew.repo.pulls
        crew.effects["a pull request outside has the number of one inside"] += same
        return True

    _when(crew, 12, "outside", publish)


def _switch(crew: Crew, off: Task, on_again: bool) -> bool:
    """A person switches the mode of the task `off` off, and 40 minutes later on again."""
    if not any(work.open for work in off.works):
        return False
    browser, path = crew.process.desk.scene.writer.browser, f"/v1/tasks/{off.id}/modes/coordinator"
    answer = browser.put(path, json={}) if on_again else browser.delete(path)
    if answer.status_code != 200:
        crew.refuse(f"mode {answer.status_code} {answer.text[:120]}")
        return True
    off.person_leads = not on_again
    crew.effects[f"a person switched the mode {'on' if on_again else 'off'}"] += 1
    for work in off.works:
        if work.open:
            crew.note(work, f"a person switched the mode {'on' if on_again else 'off'}")
    if not on_again:
        again = crew.driver.clock.elapsed() / MINUTE + 40
        _when(crew, 40, "person", lambda: crew.driver.clock.elapsed() / MINUTE >= again and _switch(crew, off, True))
    return True


def _instruct(crew: Crew) -> bool:
    """A person instructs the main session of the first task while it rests."""
    session = crew.main_of(_task(crew, 0))
    if session is None or session.state != "idle" or session.device.id in crew.lost:
        return False
    crew.process.desk.transition(session.id, "working", device=session.device)  # no reason: a person's prompt
    session.state, session.open = "working", session.open + 1
    crew.effects["a person instructed a session"] += 1
    crew.driver.after(20 * MINUTE, "turn", lambda: crew.finished(session))
    return True


def _gone(crew: Crew, work: Work) -> None:
    """A person pushed to the pull request or ended it: the head a review of it read is gone."""
    record = rf"^record (?s:.*)\b(stale_head|not_open)\b(?s:.*) \(#{work.number} at \w+\)$"
    _excuse(crew, "person", record, ON_ITS_WAY)


def _person(crew: Crew, _alone: bool) -> None:
    """A person acts in the middle: on four pull requests of the last task, on the mode of the task before it and in
    the main session of the first."""
    own, off = _task(crew, -1), _task(crew, -2)

    def on(place: int, effect: str, does: Callable[[Work], str | None]) -> Callable[[], bool]:
        def act() -> bool:
            work = own.works[place] if place < len(own.works) else None
            said = does(work) if work is not None and work.open and not crew.away() else None
            if work is None or said is None:
                return False
            crew.note(work, f"a person {said}")
            crew.effects[effect] += 1
            return True

        return act

    def push(work: Work) -> str:
        _gone(crew, work)
        with crew.github.lock:
            branch = f"trial/{work.name}"
            sha = crew.repo.push(branch, {f"src/trial/{work.name}_two.py": "TWO = 2\n"}, "Add a file.", STRANGER)
            crew.github.pushed(crew.repo, branch)
        work.pushed.append((crew.driver.clock.elapsed(), "a person", sha))
        return f"pushed {sha[:8]}"

    def close(work: Work) -> str:
        _gone(crew, work)
        crew.github.close(crew.repo, crew.repo.pulls[work.number])
        return "closed it"

    def draft(value: bool) -> Callable[[Work], str]:
        def does(work: Work) -> str:
            pull = crew.repo.pulls[work.number]
            if value:  # GitHub knows a person's hold by the change to a draft
                crew.github.set_draft(crew.repo, pull, False, STRANGER)
            crew.github.set_draft(crew.repo, pull, value, STRANGER)
            return "holds it as a draft" if value else "made it Ready"

        return does

    def merge(work: Work) -> str | None:
        pull = crew.repo.pulls[work.number]
        if crew.repo.conflicts(pull):
            return None
        _gone(crew, work)
        crew.github.merge(crew.repo, pull, STRANGER)
        return "merged it"

    _when(crew, 15, "person", on(0, "a person pushed", push))
    _when(crew, 20, "person", on(2, "a person held a pull request", draft(True)))
    _when(crew, 100, "person", on(2, "a person made it Ready again", draft(False)))
    _when(crew, 25, "person", on(1, "a person closed a pull request", close))
    _when(crew, 30, "person", on(3, "a person merged a pull request", merge))
    _when(crew, 35, "person", lambda: _switch(crew, off, False))
    _when(crew, 40, "person", lambda: _instruct(crew))


@dataclass(frozen=True)
class Disturbance:
    """One kind of trouble: what it plans for the pull request at a place of all, what it starts, and what must have
    happened by the end of a trial with it. What it explains it says itself when it does its harm (`_excuse`)."""

    effects: tuple[str, ...]
    plan: Callable[[int, Plan], Plan] = lambda _place, plan: plan
    begin: Callable[[Crew, bool], None] = lambda _crew, _alone: None


DISTURBANCES: dict[str, Disturbance] = {
    "findings": Disturbance(("findings recorded",), plan=_findings),
    "twelve_rounds": Disturbance(("twelve rounds of findings",), plan=_twelve_rounds),
    "conflicts": Disturbance(("a conflict resolved",), plan=_conflicts),
    "migrations": Disturbance(("a migration renamed",), plan=_migrations),
    "side_by_side": Disturbance(("two reviews of one task ran at once",), plan=_side_by_side),
    "moving_base": Disturbance(("the base moved beside open pull requests",), begin=_moving_base),
    "red_base": Disturbance(
        ("a run of a pull request failed for the red base", "the run of the base failed"), begin=_red_base
    ),
    "runner_failure": Disturbance(("a run lost its runner",), begin=_runner_failure),
    "mutual_order": Disturbance(("a job ended the ring of merge orders",), begin=_mutual_order),
    "outside": Disturbance(("a pull request outside has the number of one inside",), begin=_outside),
    "person": Disturbance(
        (
            "a person pushed",
            "a person held a pull request",
            "a person made it Ready again",
            "a person closed a pull request",
            "a person merged a pull request",
            "a person switched the mode off",
            "a person switched the mode on",
            "a person instructed a session",
        ),
        begin=_person,
    ),
    "crash": Disturbance(("a session crashed after a delivery", "a session crashed at rest"), begin=_crash),
    "crash_before": Disturbance(("a session crashed before the report of a delivery",), begin=_crash_before),
    "hanging_turn": Disturbance(("a turn hung",), begin=_hanging_turn),
    "suspended": Disturbance(("a suspended session resumed",), begin=_suspended),
    "lost_device": Disturbance(
        ("a device with open pull requests was away", "the hub moved every task of the lost device"),
        begin=_lost_device,
    ),
    "restarts": Disturbance(("the hub restarted beside open pull requests",), begin=_restarts),
    "dies_after_write": Disturbance(("the hub died after a write",), begin=_dies_after_write),
    "expired_tokens": Disturbance(("an expired token was refused",), begin=_expired_tokens),
    "github_down": Disturbance(
        ("a request while GitHub was down for minutes",),
        begin=_down("github_down", "a request while GitHub was down for minutes"),
    ),
    "github_down_long": Disturbance(
        ("a request while GitHub was down for hours",),
        begin=_down("github_down_long", "a request while GitHub was down for hours"),
    ),
    "primary_limit": Disturbance(("a request over the hourly budget",), begin=_primary_limit),
    "secondary_limit": Disturbance(
        (
            "a request during the first pause GitHub asked for",
            "a request during the second pause GitHub asked for",
        ),
        begin=_secondary_limit,
    ),
    "light_start_fails": Disturbance(("a start of the light checks failed",), begin=_light_start_fails),
    "merge_fails": Disturbance(("a merge call failed",), begin=_merge_fails),
    "webhooks": Disturbance(
        (
            "a webhook was lost",
            "a webhook came late",
            "a webhook came twice",
            "no notice of one final check arrived",
        ),
        begin=_webhooks,
    ),
}
PROFILES: dict[str, tuple[str, ...]] = {
    "undisturbed": (),
    "fast": ("findings", "moving_base", "crash"),
    **{name: (name,) for name in DISTURBANCES},
    "all": tuple(DISTURBANCES),
}
"""The disturbances of each profile (module docstring)."""


def plans(profile: str, tasks: int, pulls: int) -> list[list[Plan]]:
    """The plan of every pull request of every task."""
    found = []
    for task in range(tasks):
        own = []
        for place in range(pulls):
            plan = Plan()
            for name in PROFILES[profile]:
                plan = DISTURBANCES[name].plan(task * pulls + place, plan)
            own.append(plan)
        found.append(own)
    return found


def begin(profile: str, crew: Crew) -> None:
    """Start the disturbances of the profile and note what each must bring about."""
    names = PROFILES[profile]
    for name in names:
        found = DISTURBANCES[name]
        crew.expected |= dict.fromkeys(found.effects, name)
        found.begin(crew, len(names) == 1)


def end(crew: Crew) -> None:
    """The effects only the stand-in of GitHub counted."""
    crew.effects["an expired token was refused"] = crew.github.unauthorized
