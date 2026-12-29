"""U-HUB-automerge (ADR-695 section 10 point 9; Review 2 of #4209 at ac436270, merge blocker): among everything due, a
pull request that turns ready is decided in the first sweeps, whatever else waits.

A simulation of the sweeps of the job `automerge.hub_decide` (`hubdecide.decide_finished`) with the real limits on a
real PostgreSQL, as `test_hubdecide_progress.py`: `SIZES` finished pull requests of the hub - 280 with two links each,
12,500 with one -, every link waiting (a freeze, a busy pull request: the decision orders nothing), after a restart.
One of them (`ready_of`: key 141 of 280, key 501 of 12,500, so the windows find it only in the second sweep at
12,500) turns ready, with the newest build, in one of these scenes (`SCENES`):

- thaw: a freeze ends after the first sweep (`again` for every pull request);
- restart: it is ready when the hub starts;
- wake: a write wakes its workgroup after five sweeps (`again` with `wg`);
- build: after five sweeps a new build of it ends, and its own pass (`decide_finished` with `pulls`) meets another
  transaction's audit lock at its first link (`AuditHeld`), so the sweeps decide it.

And the scene of the refusals (`test_refused_hand_overs_hold_no_ready_pull_request`): 100 pull requests whose hand-over
the executor's queue refuses (each counts against `HAND_OVERS_PER_PASS`) and the ready one, woken after the first
sweep. Each prints after how many sweeps the ready one was decided, the sweep of the event counted as the first, and
holds it at `FIRST_SWEEPS` at most. The test reads only what every version of the module has (`decide_finished`,
`again`, `_decided`, `wake`), so it runs on the states before #4209 and on develop after it: there the thaw at 280 took
28 sweeps, the restart at 12,500 26, the refusals 11."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AuditHeld
from agent_hub.automerge import hubdecide
from tests.platform.hub.automerge.support import NUMBER
from tests.platform.hub.automerge.test_decision import facts, ready
from tests.platform.hub.automerge.test_executor_handover import core_repo
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass
from tests.platform.hub.automerge.test_hubdecide_progress import Model, restarted, seed
from tests.platform.hub.contexts.support import Checkpoints

SIZES = {280: (range(2000, 2280), 2), 12_500: (range(100_000, 112_500), 1)}
"""The finished pull requests of a scene by their number, and the links of each."""
SCENES = {"thaw": 1, "restart": 0, "wake": 5, "build": 5}
"""The sweep of each scene's event (module docstring)."""
FIRST_SWEEPS = 2
"""The most sweeps from the event to the decision of the ready one: the event's sweep and the next."""
CAP = 60
"""The most sweeps a scene runs after its event: an older version that has not decided it by then is printed as
never."""
STEADY = 40
"""The sweep of the wake of an old build (`test_a_woken_pull_request_with_an_old_build_comes_first`): by then every
pull request was decided once and they wait or are due again in turn."""
REFUSING = range(3000, 3100)
NEWEST = "UPDATE hub.core_pull_facts SET built_at = %(now)s + interval '1 hour' WHERE number = %(number)s"
"""The ready one's build, newer than every other (each is built at the seed's time plus its number in milliseconds)."""
ANALYZED = "ANALYZE hub.core_pull, hub.core_pull_facts, hub.core_pull_task, hub.pr_involvement, hub.pr_link"


@dataclass
class Order(Model):
    """`Model` with a refused hand-over (`refused`), another transaction's audit lock at the next decision (`held`)
    and a direct map of the links, for 12,500 pull requests."""

    numbers: dict[str, int] = field(default_factory=dict)
    held: bool = False

    def number_of(self, tag: str) -> int | None:
        return self.numbers.get(tag)

    def decide(self, _pool: Any, key: Any, _now: Any, tried: list[bool], *_args: Any, **_kwargs: Any) -> Any:
        if self.held:
            self.held = False
            raise AuditHeld
        if self.kinds.get(key[2]) == "refused":
            tried.append(True)  # a hand-over tried: the queue refused it, so the decision is rolled back
            return None
        return super().decide(_pool, key, _now, tried, *_args, **_kwargs)


def scene_of(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> tuple[Order, dict[str, Any]]:
    task, _session, _identity = ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts())
    desk = checkpoints.outbox.desk
    [(repo,)] = desk.rows("SELECT repo_id FROM hub.core_pull WHERE number = %s", NUMBER)
    wg = str(checkpoints.scene.wg)
    values = {
        "repo": UUID(str(repo)),
        "template": NUMBER,
        "task": task,
        "wg": wg,
        "user": checkpoints.scene.reader.id,
        "now": desk.hub.clock(),
    }
    monkeypatch.setattr(hubdecide, "wake", lambda _job: None)
    return Order(owner, wg), values


def seeded(model: Order, values: dict[str, Any], numbers: range, links: int) -> None:
    seed(model.owner, model, values, list(numbers), links)
    model.numbers.update({tag: number for number, tags in model.tags_of.items() for tag in tags})


def started(model: Order, monkeypatch: pytest.MonkeyPatch) -> None:
    model.owner.execute("UPDATE hub.core_pull SET review2_result = 'defects' WHERE number = %s", (NUMBER,))
    model.owner.execute(ANALYZED)
    monkeypatch.setattr(hubdecide, "_decided", model.decide)
    restarted()


def ready_of(numbers: range) -> int:
    return numbers[min(500, len(numbers) // 2)]


def swept(checkpoints: Checkpoints, model: Order, number: int, event: int, at: Any) -> int | None:
    """Sweep until `number` is decided, at most `CAP` sweeps; `at` happens before each sweep. After how many sweeps it
    was decided, the sweep of the event counted as the first; None: not within `CAP`."""
    clock = checkpoints.outbox.desk.hub.clock
    for sweep in range(event + CAP):
        model.sweep = sweep
        at(sweep)
        hub_pass(checkpoints)
        if number in model.decided:
            return model.decided[number] - event + 1
        clock.advance(hubdecide.SWEEP_SECONDS)
    return None


@pytest.mark.parametrize("size", sorted(SIZES))
@pytest.mark.parametrize("scene", list(SCENES))
def test_a_ready_pull_request_is_decided_in_the_first_sweeps(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    scene: str,
    size: int,
) -> None:
    model, values = scene_of(checkpoints, owner, monkeypatch)
    numbers, links = SIZES[size]
    seeded(model, values, numbers, links)
    number = ready_of(numbers)
    event = SCENES[scene]
    if scene != "build":
        owner.execute(NEWEST, {"now": values["now"], "number": number})
    started(model, monkeypatch)
    clock = checkpoints.outbox.desk.hub.clock
    pull = (values["repo"], number)

    def at(sweep: int) -> None:
        if sweep != event:
            return
        model.turn_ready(number)
        if scene == "thaw":
            hubdecide.again(every=True)
        if scene == "wake":
            hubdecide.again(wg=model.wg)
        if scene == "build":
            owner.execute(NEWEST, {"now": clock(), "number": number})
            model.held = True
            hub_pass(checkpoints, pulls=[pull])

    taken = swept(checkpoints, model, number, event, at)
    print()  # after the test's name
    print("order:", scene, size, "sweeps", taken)
    assert taken is not None
    assert taken <= FIRST_SWEEPS


def test_a_woken_pull_request_with_an_old_build_comes_first(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4320 at 3eb9e02f, finding 1: 280 pull requests of two links each wait in turn (every one decided
    once by `STEADY`); a setting or a merge order of one workgroup (`again` with `wg`) wakes the one with the oldest
    build, now ready. The others are of another workgroup here (`Waiting.wgs`), so the write wakes it alone. It is due
    now, ahead of every one due again, also of those a pass took and did not reach."""
    model, values = scene_of(checkpoints, owner, monkeypatch)
    numbers, links = SIZES[280]
    seeded(model, values, numbers, links)
    number = numbers[0]
    started(model, monkeypatch)
    pull = (values["repo"], number)

    def at(sweep: int) -> None:
        if sweep != STEADY:
            return
        waiting = getattr(hubdecide, "WAITING", {})
        for other, entry in list(waiting.items()):
            if other != pull and hasattr(entry, "wgs"):
                waiting[other] = entry._replace(wgs=frozenset({"another workgroup"}))
        model.turn_ready(number)
        hubdecide.again(wg=model.wg)

    taken = swept(checkpoints, model, number, STEADY, at)
    print()
    print("order: wake-old 280 sweeps", taken)
    assert taken is not None
    assert taken <= FIRST_SWEEPS


def test_refused_hand_overs_hold_no_ready_pull_request(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4209 at ac436270: a pass ends after `HAND_OVERS_PER_PASS` tried hand-overs, those the queue refused
    included (`store.decide`). 100 refused ones and the ready one, frozen in the first sweep and woken after it."""
    model, values = scene_of(checkpoints, owner, monkeypatch)
    seeded(model, values, REFUSING, 1)
    number = REFUSING[-1] + 1
    seeded(model, values, range(number, number + 1), 1)
    owner.execute(NEWEST, {"now": values["now"], "number": number})
    for refusing in REFUSING:
        for tag in model.tags_of[refusing]:
            model.kinds[tag] = "refused"
    started(model, monkeypatch)

    def at(sweep: int) -> None:
        if sweep == 1:
            model.turn_ready(number)
            hubdecide.again(wg=model.wg)

    taken = swept(checkpoints, model, number, 1, at)
    print()
    print("order: refusals 100 sweeps", taken)
    assert taken is not None
    assert taken <= FIRST_SWEEPS
