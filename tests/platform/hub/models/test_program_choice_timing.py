"""U-HUB-models (timing, ADR-1191 sections 1 and 2; ADR-1027 section 5, "One choice across both agent programs").

The requests that choose an agent program answer within the maximum on every single call, by the hub's own measure
(`_hub_each`), with the freest subscription in either program: `POST /v1/tasks` without a combination and
`POST /v1/device/operations` with a `subagent.request` that names no model, of a task whose program the hub chose, and
with a `task.capture` that captures a new task.

The organization holds `RELEASED` subscriptions of the first program and `LOGINS` of the second one, each with a
reading; one record of the program under test is the freest. Every timed request reads and judges all of them and takes
one that [KONZEPT E-73](docs/platform/KONZEPT.md#e-73) prescribes after the requests before it (`_prescribed`), so the
sessions spread over the records of both programs. With `mine` the task's creator uses `MINE` records of each program
for the own sessions as well (ADR-1882) and may cross to the organization's better ones, so both are read and judged.
The volume is an estimate above production's (77 and 4 on 2026-12-27). Marked `timing`: it runs only in a measuring
run."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping

import pytest

from agent_hub.device.features import OWN_RECORDS
from agent_hub.models import access
from agent_hub.scheduler import settings
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further, _settings
from tests.platform.hub.models.test_admin_private_access_timing import (
    BOUND,
    SEEDED,
    TRIES,
    _hub_each,
    _ms,
    _ok,
    _warmed,
)
from tests.platform.hub.models.test_pinned import _desk, _order
from tests.platform.hub.models.test_program_choice import (
    OTHER,
    PROGRAM,
    RUNS,
    _new,
    _no_relay,
    _pin,
    _runs,
    _shared,
    _working,
    both,
)
from tests.platform.hub.models.test_review_child import _features
from tests.platform.hub.models.test_review_child_org import _holds_key
from tests.platform.hub.operations.support import CHILD_NEED
from tests.platform.hub.operations.test_task_capture import _body
from tests.platform.hub.operations.test_task_todos import _repo
from tests.platform.hub.quiet import quiet

__all__ = ("_no_relay",)

RELEASED, LOGINS, MINE = 120, 20, 10
ROOM = {
    **CAPACITY,
    "vm_memory_budget_mib": 1 << 20,
    "vm_slots_total": 8 * TRIES,
    "vm_slots_free": 8 * TRIES,
    "memory_free_mib": int(4 * TRIES * CHILD_NEED),
}
"""Room for every session of a series on the scene's device, the only one online."""
Free = dict[str, tuple[str, float]]
"""The program and the free quota in percent of each subscription of a test, by its record."""


def _prescribed(
    free: Mapping[str, tuple[str, float]],
    sessions: Counter[str],
    chosen: Iterable[tuple[str, str]],
    *,
    counts: bool = True,
) -> None:
    """Each choice of `chosen`, `(program, record)` in the order they were made, is one KONZEPT E-73 prescribes: no
    subscription of `free` ranks above its record, and the program is the record's. Which of several equal ones it is,
    the rule leaves open. `sessions`: those on each record before the first choice; with `counts` each choice adds its
    own (a captured task starts none)."""
    for number, (program, record) in enumerate(chosen):
        ranks = {key: access.share(quota, sessions[key]) for key, (_program, quota) in free.items()}
        better = {free[key]: sessions[key] for key, rank in ranks.items() if access.outranks(rank, ranks[record])}
        assert (program, better) == (free[record][0], {}), (number, free[record], sessions[record])
        sessions[record] += counts


def _won(keys: Keys, task: str) -> tuple[str, str]:
    """The program of `task` and the record the hub chose it for."""
    [row] = keys.rows("SELECT agent_program, access_key FROM hub.task_combination WHERE task_id = %s", task)
    return row[0], row[1]


@pytest.fixture
def estate(keys: Keys, migrated_db: HubDatabase) -> Iterator[Free]:
    """Both programs' subscriptions with worse figures than those a test adds, the prepared rows built as a start builds
    them, and the scene's device with room for every session."""
    settings.bind(keys.hub.config)
    free: Free = {}
    with statement_budget.fixture_setup("program_choice"):
        for kind, count in zip(OTHER, (RELEASED, LOGINS), strict=True):
            for number in range(count):
                used = 20.0 + number % 70
                free[_shared(keys, kind, used)] = (PROGRAM[kind], 100 - used)
        _features(keys, keys.device, *RUNS, OWN_RECORDS)
        _desk(keys).online(keys.device, ROOM)
        _desk(keys).offline(keys.issuer)
        _holds_key(keys)
        quiet(migrated_db, *SEEDED)
    yield free
    settings.unbind()


@pytest.mark.timing
@pytest.mark.timeout(900)
@both
@pytest.mark.parametrize("mine", [False, True], ids=["shared", "mine"])
def test_the_choice_across_both_programs_answers_within_the_maximum(
    keys: Keys, estate: Free, caplog: pytest.LogCaptureFixture, kind: str, mine: bool
) -> None:
    desk, ops, writer, free = _desk(keys), keys.bill.meter.ops, keys.bill.scene.writer, estate
    if mine:
        _settings(keys, own_to_dfx=True)
        for program in OTHER:
            for number in range(MINE):
                used = 40.0 + number
                own = _further(keys, writer.id, used, fetched=keys.hub.clock(), orgs=[writer.id], kind=program)
                free[own] = (PROGRAM[program], 100 - used)
    busy = _shared(keys, OTHER[kind], 10)
    free[busy] = (PROGRAM[OTHER[kind]], 90)
    _warmed(keys, RELEASED)
    task, parent = _new(keys)
    assert _pin(keys, task) == (PROGRAM[OTHER[kind]], "subscription", True)
    _working(keys, parent)
    free[_shared(keys, kind, 0)] = (PROGRAM[kind], 100)
    _warmed(keys, RELEASED)
    tasks: list[str] = []
    children: list[str] = []
    bodies = iter([ops.request(parent, "subagent.request") for _ in range(TRIES)])
    _repo(ops)
    captures = [_body(ops, parent, f"hub/{number}") for number in range(TRIES)]
    capturing = iter([body for body, _found in captures])

    def created() -> None:
        response = desk.create(writer)
        _ok(response)
        tasks.append(response.json()["task"]["task_id"])

    def requested() -> None:
        response = ops.register(next(bodies))
        _ok(response)
        children.append(response.json()["child_session_id"])

    each = {"POST /v1/tasks": _hub_each(created, caplog)}
    desk.online(keys.device, ROOM)
    each["POST /v1/device/operations (subagent.request)"] = _hub_each(requested, caplog)
    each["POST /v1/device/operations (task.capture)"] = _hub_each(lambda: _ok(ops.register(next(capturing))), caplog)
    figures = {name: max(hub for hub, _client in found) for name, found in each.items()}
    for name, found in each.items():
        print(
            f"\nE-87 {name} (choice across both programs, own {mine}, {PROGRAM[kind]} freest):"
            f" hub {figures[name] * 1000:.1f} ms (slowest);"
            f" every request hub ms {_ms(found, 0)}, client ms {_ms(found, 1)}"
        )
    captured = [found for _params, found in captures]
    assert {_pin(keys, found)[1:] for found in tasks + captured} == {("subscription", True)}
    sessions = Counter([busy])
    _prescribed(free, sessions, [_won(keys, found) for found in tasks])
    # a subagent without a combination of its own runs the program of its task
    ran = [(_runs(keys, child)[0] or PROGRAM[OTHER[kind]], _order(keys, child)[2]) for child in children]
    _prescribed(free, sessions, ran)
    _prescribed(free, sessions, [_won(keys, found) for found in captured], counts=False)
    assert all(seconds < BOUND for seconds in figures.values()), figures
