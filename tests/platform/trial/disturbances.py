"""The profiles of a trial: how many tasks and pull requests, what their reviews find, and what goes wrong meanwhile.

Each disturbance is also a profile of its own (`PROFILES`), `fast` the first one to look at after a change of the
coordinator and `all` every one together. The times are virtual minutes after the start.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

import httpx

from tests.platform.trial.actors import Crew, Plan, Task, Work, body_of
from tests.platform.trial.github import DEFAULT, OUTSIDE, Repo, Run, Write

MINUTE = 60.0
MOVES_EVERY = 7 * MINUTE
"""How often the base moves by a merge of somebody else in the profile `moving_base`."""
RESTART_EVERY = 5 * MINUTE
DIES_AFTER_WRITE = 4
"""The hub ends after every so manieth write GitHub took and before the hub learns of it."""
STRANGER = "dev-two"
"""The person who acts on GitHub beside the sessions."""
NO_ORDER = "- Merge order: none - it can merge at any time"


def _task(crew: Crew, place: int) -> Task:
    """The task at `place` of all, counted around, so that a small trial has every disturbance as well."""
    tasks = list(crew.tasks.values())
    return tasks[place % len(tasks)]


# --- sessions and devices ---


def _crash(crew: Crew) -> None:
    """The main session of the first task ends without a word: once after a job was delivered to it and before it acted
    on it, and once more while it rests."""
    task = _task(crew, 0)
    done = {"delivered": False}
    taken = crew.act

    def act(session, work, order):  # type: ignore[no-untyped-def]
        if session.task == task.id and not done["delivered"]:
            done["delivered"] = True
            crew.crash(task, "after a delivery")
        taken(session, work, order)

    crew.act = act  # type: ignore[method-assign]
    crew.driver.after(120 * MINUTE, "crash", lambda: crew.crash(task, "at rest"))


def _crash_before(crew: Crew) -> None:
    """The main session of the second task ends when its device has asked for a job and has not reported it yet."""
    task = _task(crew, 1)
    done = {"crashed": False}
    taken = crew.take

    def take(device, notice):  # type: ignore[no-untyped-def]
        if notice["session_id"] == task.main and not done["crashed"]:
            done["crashed"] = True
            crew.crash(task, "before the report of a delivery")
            return
        taken(device, notice)

    crew.take = take  # type: ignore[method-assign]


def _suspended(crew: Crew) -> None:
    """Every main session that rests is suspended a few minutes later, as a device frees its memory."""

    def suspend() -> None:
        for task in crew.tasks.values():
            session = crew.main_of(task)
            if session is not None and session.state == "idle" and session.device.id not in crew.lost:
                crew.process.desk.transition(session.id, "suspended", device=session.device)
                session.state = "suspended"

    crew.driver.every(10 * MINUTE, "suspend", suspend, 10 * MINUTE)


def _lost_device(crew: Crew) -> None:
    """The first device loses its connection for half an hour."""
    device = crew.devices[0]

    def lose() -> None:
        crew.lost.add(device.id)
        crew.process.desk.offline(device)

    crew.driver.after(40 * MINUTE, "device", lose)
    crew.driver.after(70 * MINUTE, "device", lambda: crew.lost.discard(device.id))


# --- the hub ---


def _restarts(crew: Crew) -> None:
    """The hub ends and starts again every few minutes, wherever its work stands."""
    crew.driver.every(RESTART_EVERY, "restart", crew.process.restart, RESTART_EVERY)


def _dies_after_write(crew: Crew) -> None:
    """The hub ends right after GitHub took a write of it, before it learns or stores that."""
    seen = {"writes": 0}

    def written(write: Write) -> None:
        seen["writes"] += write.effect
        if write.effect and seen["writes"] % DIES_AFTER_WRITE == 0:
            crew.driver.die()

    crew.github.after_write = written


# --- GitHub ---


def _fault(crew: Crew, answer: Callable[[httpx.Request], httpx.Response | None]) -> None:
    """Answer requests with `answer` before the state sees them, after the faults that are there already."""
    before = crew.github.fault

    def fault(request: httpx.Request) -> httpx.Response | None:
        found = None if before is None else before(request)
        return answer(request) if found is None else found

    crew.github.fault = fault


def _within(crew: Crew, first: float, last: float) -> bool:
    return first * MINUTE <= crew.driver.clock.elapsed() < last * MINUTE


def _expired_tokens(crew: Crew) -> None:
    """Every installation token is refused from time to time before the end its answer named, also inside a pass."""
    asked = {"count": 0}

    def expire(_request: httpx.Request) -> None:
        asked["count"] += 1
        if asked["count"] % 700 == 0:  # in the middle of whatever step asks then
            crew.github.expire_tokens()

    _fault(crew, expire)
    crew.driver.every(11 * MINUTE, "tokens", crew.github.expire_tokens, 11 * MINUTE)


def _down(first: float, last: float) -> Callable[[Crew], None]:
    def begin(crew: Crew) -> None:
        def answer(_request: httpx.Request) -> httpx.Response | None:
            return httpx.Response(503, json={"message": "Unavailable"}) if _within(crew, first, last) else None

        _fault(crew, answer)

    return begin


def _primary_limit(crew: Crew) -> None:
    """The hourly budget of the App is used up for 25 minutes."""

    def answer(request: httpx.Request) -> httpx.Response | None:
        if not _within(crew, 35, 60) or request.url.path.startswith("/app"):
            return None
        end = int(crew.driver.clock.epoch() - crew.driver.clock.elapsed() + 60 * MINUTE)
        limit = {
            "x-ratelimit-limit": "15000",
            "x-ratelimit-remaining": "0",
            "x-ratelimit-used": "15000",
            "x-ratelimit-reset": str(end),
            "x-ratelimit-resource": "graphql" if request.url.path == "/graphql" else "core",
        }
        text = {"message": "API rate limit exceeded for installation."}
        return httpx.Response(403, json=text, headers=limit)

    _fault(crew, answer)


def _secondary_limit(crew: Crew) -> None:
    """GitHub asks for a pause of a minute, for four minutes, twice."""

    def answer(request: httpx.Request) -> httpx.Response | None:
        if not (_within(crew, 45, 49) or _within(crew, 110, 114)) or request.url.path.startswith("/app"):
            return None
        text = {"message": "You have exceeded a secondary rate limit. Please wait a few minutes before you try again."}
        return httpx.Response(403, json=text, headers={"retry-after": "60", "x-ratelimit-remaining": "9000"})

    _fault(crew, answer)


def _webhooks(crew: Crew) -> None:
    """Of ten deliveries one is lost, two come 5 to 20 minutes late and two come twice."""
    usual = crew.deliveries

    def deliveries(number: int) -> list[float]:
        found = usual(number)
        lot = crew.draw(f"lot/{number}", (0, 10))
        if lot < 1:
            return []
        if lot < 3:
            return [crew.draw(f"late/{number}", (5 * MINUTE, 20 * MINUTE))]
        return [*found, found[0] + 1] if lot < 5 else found

    crew.deliveries = deliveries


# --- the base and the checks ---


def _moving_base(crew: Crew) -> None:
    """Somebody else's change reaches the base every few minutes, in a file of its own."""
    moved = {"count": 0}

    def move() -> None:
        moved["count"] += 1
        name = f"src/other/change_{moved['count']}.py"
        with crew.github.lock:
            crew.repo.push(DEFAULT, {name: f"CHANGE = {moved['count']}\n"}, "Change another file.", STRANGER)
            crew.github.pushed(crew.repo, DEFAULT)

    crew.driver.every(MOVES_EVERY, "base", move, MOVES_EVERY)


def _ends(crew: Crew, conclusion: Callable[[Repo, Run], str | None]) -> None:
    """`conclusion` decides how a run ends, where it says None what decided before."""
    before = crew.checks_end
    crew.checks_end = lambda repo, run: conclusion(repo, run) or before(repo, run)


def _red_base(crew: Crew) -> None:
    """The base is broken for an hour: its own run and the tests of every pull request fail, until somebody repairs
    the base."""

    def conclusion(_repo: Repo, run: Run) -> str | None:
        return "failure" if run.file == "platform-pr-check.yml" and _within(crew, 30, 90) else None

    def push(text: str) -> None:
        with crew.github.lock:
            crew.repo.push(DEFAULT, {"src/other/base.py": text}, "Change the base.", STRANGER)
            crew.github.pushed(crew.repo, DEFAULT)
        crew.github.start_run(crew.repo, "platform-pr-check.yml", DEFAULT, "push")

    _ends(crew, conclusion)
    crew.driver.after(30 * MINUTE, "base", lambda: push("BROKEN = 1\n"))
    crew.driver.after(90 * MINUTE, "base", lambda: push("BROKEN = 0\n"))


def _runner_failure(crew: Crew) -> None:
    """The first attempt of every third run ends because its runner was lost; the next attempt is green."""
    seen: dict[int, int] = {}

    def conclusion(_repo: Repo, run: Run) -> str | None:
        place = seen.setdefault(run.id, len(seen))
        return "cancelled" if place % 3 == 0 and run.attempt == 1 else None

    _ends(crew, conclusion)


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


def _mutual_order(crew: Crew) -> None:
    """Two pull requests of the first task name each other in their merge order; three hours later a person takes the
    order out of one of them."""

    def works() -> list[Work]:
        return _task(crew, 0).works[:2]

    def name() -> None:
        found = works()
        if any(not work.number for work in found):
            crew.driver.after(MINUTE, "order", name)
            return
        if len(found) < 2 or not all(work.open for work in found):
            return
        for work, other in (found, found[::-1]):
            text = body_of(work.name).replace(NO_ORDER, f"- Merge order: after #{other.number}")
            crew.github.edit(crew.repo, crew.repo.pulls[work.number], text)
            crew.note(work, f"names #{other.number} as the earlier one")

    def free() -> None:
        work = works()[0]
        if work.open:
            crew.github.edit(crew.repo, crew.repo.pulls[work.number], body_of(work.name))
            crew.note(work, "a person took the merge order out")

    crew.driver.after(8 * MINUTE, "order", name)
    crew.driver.after(180 * MINUTE, "order", free)


def _outside(crew: Crew) -> None:
    """The first task also opens a pull request in a repository that is no core repository; the hub must leave it to
    the session and must not mix it with the pull request of the same number."""

    def publish() -> None:
        session = crew.main_of(_task(crew, 0))
        repo = crew.github.repos[OUTSIDE.lower()]
        if session is None:
            return
        repo.branches["outside"] = repo.branches[DEFAULT]
        repo.push("outside", {"src/outside.py": "OUTSIDE = 1\n"}, "Change outside.", crew.author)
        title = f"{session.task[:8]} - Invented change outside"
        pull = crew.github.open_pull(repo, "outside", title, body_of("outside"), crew.author)
        crew.created(session, OUTSIDE, pull.number)

    crew.driver.after(12 * MINUTE, "outside", publish)


def _person(crew: Crew) -> None:
    """A person acts in the middle: on five pull requests of the last task, on the mode of the task before it and in
    the main session of the first."""
    own, off = _task(crew, -1), _task(crew, -2)
    scene = crew.process.desk.scene

    def on(place: int, does: Callable[[Work], str]) -> Callable[[], None]:
        def act() -> None:
            work = own.works[place] if place < len(own.works) else None
            if work is not None and work.open:
                crew.note(work, f"a person {does(work)}")

        return act

    def push(work: Work) -> str:
        with crew.github.lock:
            branch = f"trial/{work.name}"
            sha = crew.repo.push(branch, {f"src/trial/{work.name}_two.py": "TWO = 2\n"}, "Add a file.", STRANGER)
            crew.github.pushed(crew.repo, branch)
        work.pushed.append((crew.driver.clock.elapsed(), "a person", sha))
        return f"pushed {sha[:8]}"

    def close(work: Work) -> str:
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

    def merge(work: Work) -> str:
        pull = crew.repo.pulls[work.number]
        if crew.repo.conflicts(pull):
            return "could not merge it"
        crew.github.merge(crew.repo, pull, STRANGER)
        return "merged it"

    def switch(on_again: bool) -> None:
        browser, path = scene.writer.browser, f"/v1/tasks/{off.id}/modes/coordinator"
        answer = browser.put(path, json={}) if on_again else browser.delete(path)
        if answer.status_code != 200:
            crew.refused[f"mode {answer.status_code} {answer.text[:120]}"] += 1
            return
        off.person_leads = not on_again
        for work in off.works:
            if work.open:
                crew.note(work, f"a person switched the mode {'on' if on_again else 'off'}")

    def instruct() -> None:
        session = crew.main_of(_task(crew, 0))
        if session is None or session.state == "working":
            return
        crew.process.desk.transition(session.id, "working", device=session.device)  # no reason: a person's prompt
        session.state, session.open = "working", session.open + 1
        crew.driver.after(20 * MINUTE, "turn", lambda: crew.finished(session))

    crew.driver.after(45 * MINUTE, "person", on(0, push))
    crew.driver.after(60 * MINUTE, "person", on(1, close))
    crew.driver.after(50 * MINUTE, "person", on(2, draft(True)))
    crew.driver.after(200 * MINUTE, "person", on(2, draft(False)))
    crew.driver.after(70 * MINUTE, "person", on(3, merge))
    crew.driver.after(75 * MINUTE, "person", lambda: switch(False))
    crew.driver.after(135 * MINUTE, "person", lambda: switch(True))
    crew.driver.after(100 * MINUTE, "person", instruct)


@dataclass(frozen=True)
class Disturbance:
    """One kind of trouble: what it plans for the pull request at a place of all, and what it starts."""

    plan: Callable[[int, Plan], Plan] = lambda _place, plan: plan
    begin: Callable[[Crew], None] = lambda _crew: None


DISTURBANCES: dict[str, Disturbance] = {
    "findings": Disturbance(plan=_findings),
    "twelve_rounds": Disturbance(plan=_twelve_rounds),
    "conflicts": Disturbance(plan=_conflicts),
    "migrations": Disturbance(plan=_migrations),
    "moving_base": Disturbance(begin=_moving_base),
    "red_base": Disturbance(begin=_red_base),
    "runner_failure": Disturbance(begin=_runner_failure),
    "mutual_order": Disturbance(begin=_mutual_order),
    "outside": Disturbance(begin=_outside),
    "person": Disturbance(begin=_person),
    "crash": Disturbance(begin=_crash),
    "crash_before": Disturbance(begin=_crash_before),
    "suspended": Disturbance(begin=_suspended),
    "lost_device": Disturbance(begin=_lost_device),
    "restarts": Disturbance(begin=_restarts),
    "dies_after_write": Disturbance(begin=_dies_after_write),
    "expired_tokens": Disturbance(begin=_expired_tokens),
    "github_down": Disturbance(begin=_down(50, 55)),
    "github_down_long": Disturbance(begin=_down(80, 200)),
    "primary_limit": Disturbance(begin=_primary_limit),
    "secondary_limit": Disturbance(begin=_secondary_limit),
    "webhooks": Disturbance(begin=_webhooks),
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
    for name in PROFILES[profile]:
        DISTURBANCES[name].begin(crew)
