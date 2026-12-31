"""The profiles of a trial: how many tasks and pull requests, what their reviews find, and what goes wrong meanwhile."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from tests.platform.trial.actors import Crew, Plan, Work
from tests.platform.trial.github import DEFAULT

MINUTE = 60.0
MOVES_EVERY = 7 * MINUTE
"""How often the base moves by a merge of somebody else in the profile `moving_base`."""


def _crash(crew: Crew) -> None:
    """The main session of the first task ends without a word: once after a job was delivered to it and before it acted
    on it, and once more while it rests."""
    task = next(iter(crew.tasks.values()))
    done = {"delivered": False}

    def fail(why: str) -> None:
        session = crew.main_of(task)
        if session is None:
            return
        crew.process.desk.transition(session.id, "failed", "agent_exited", device=session.device)
        session.state = "failed"
        for work in task.works:
            if work.open:
                crew.note(work, f"the main session crashed {why}")

    taken = crew.act

    def act(session, work, order):  # type: ignore[no-untyped-def]
        if session.task == task.id and not done["delivered"]:
            done["delivered"] = True
            fail("after a delivery")
        taken(session, work, order)

    crew.act = act  # type: ignore[method-assign]
    crew.driver.after(120 * MINUTE, "crash", lambda: fail("at rest"))


def _moving_base(crew: Crew) -> None:
    """Somebody else's change reaches the base every few minutes, in a file of its own."""
    moved = {"count": 0}

    def move() -> None:
        moved["count"] += 1
        name = f"src/other/change_{moved['count']}.py"
        with crew.github.lock:
            crew.repo.push(DEFAULT, {name: f"CHANGE = {moved['count']}\n"}, "Change another file.", "dev-two")
            crew.github.pushed(crew.repo, DEFAULT)

    crew.driver.every(MOVES_EVERY, "base", move, MOVES_EVERY)


def _restarts(crew: Crew) -> None:
    """The hub ends and starts again every quarter of an hour, wherever its work stands."""
    crew.driver.every(15 * MINUTE, "restart", crew.process.restart, 15 * MINUTE)


def _expired_tokens(crew: Crew) -> None:
    """Every installation token is refused from time to time before the end its answer named."""
    crew.driver.every(11 * MINUTE, "tokens", crew.github.expire_tokens, 11 * MINUTE)


def _lost_device(crew: Crew) -> None:
    """The first device loses its connection for half an hour."""
    device = crew.devices[0]

    def lose() -> None:
        crew.lost.add(device.id)
        crew.process.desk.offline(device)

    crew.driver.after(40 * MINUTE, "device", lose)
    crew.driver.after(70 * MINUTE, "device", lambda: crew.lost.discard(device.id))


@dataclass(frozen=True)
class Disturbance:
    """One kind of trouble: what it plans for the pull request at a place of all, and what it starts."""

    plan: Callable[[int, Plan], Plan] = lambda _place, plan: plan
    begin: Callable[[Crew], None] = lambda _crew: None


def _findings(place: int, plan: Plan) -> Plan:
    """Every second pull request gets findings in one to three rounds of Review 1, every fifth one in Review 2."""
    rounds = dict(plan.rounds)
    if place % 2:
        rounds[1] = 1 + place // 2 % 3
    if place % 5 == 4:
        rounds[2] = 1
    return Plan(rounds, plan.shared)


def _conflicts(place: int, plan: Plan) -> Plan:
    """Two of five pull requests change one file, so the later of them conflicts once the earlier is merged."""
    return Plan(plan.rounds, place % 5 < 2)


DISTURBANCES: dict[str, Disturbance] = {
    "findings": Disturbance(plan=_findings),
    "conflicts": Disturbance(plan=_conflicts),
    "moving_base": Disturbance(begin=_moving_base),
    "crash": Disturbance(begin=_crash),
    "restarts": Disturbance(begin=_restarts),
    "expired_tokens": Disturbance(begin=_expired_tokens),
    "lost_device": Disturbance(begin=_lost_device),
}
PROFILES: dict[str, tuple[str, ...]] = {
    "undisturbed": (),
    "fast": ("findings", "moving_base", "crash"),
    **{name: (name,) for name in DISTURBANCES},
    "all": tuple(DISTURBANCES),
}
"""The disturbances of each profile; `fast` is the first one to look at after a change of the coordinator."""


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


def rounds_of(work: Work) -> int:
    return sum(work.plan.rounds.values())
