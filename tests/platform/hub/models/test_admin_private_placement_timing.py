"""U-HUB-models (timing, rule E-87, ADR-1191 section 6), ADR-1907 section 2, #2397, ADR-2431: the routes that leave a
number of sessions of an admin's private organization for the scheduler's worker, which places each right after the
answer by the one rule of the access decision (`agent_hub.scheduler.reach.subscriptions`, through
`scheduler.reschedule` and `load.choose_reaching`), driven through the hub with the scene of
`test_admin_private_access_timing.py` (`Trio`: the switch on, the volume bound of 180 candidates, a private-only device
online beside a device serving the admin organizations, the hub's measure of every single request):

- `PUT /v1/tasks/{task}/placement` stores the choice and leaves every waiting session of the task's workgroup to the
  worker (`agent_hub.placement.routes._put_task`, the signal `sessions.waiting`, `scheduler.reschedule`);
- `PUT /v1/me/credentials/{kind}` with a model credential creates the attempt of at most `model_retry.IN_REQUEST` of
  the owner's tasks that failed for want of model access waiting (`sessions.model_retry.after_credential`,
  `retry.start` with `later`), marks the rest, and the worker creates those (`model_retry.continue_later`) and places
  every attempt; `PUT /v1/device/credentials/{owner}/{kind}` runs the same function and is not driven here;
- `POST /v1/device/pr-watch` starts at most `watch.STARTS_PER_REPORT` new main sessions per report for the conflict
  notices of tasks whose newest main session ended (`contexts.watch._wake`, `_start`), each created waiting and placed
  by the worker; the notices of the others are kept and answered `waits`.

Each route is driven with `REALISTIC` session per request (`TRIES` requests) and with a heavy number (`HEAVY_TRIES`
requests): `PLACEMENT_HEAVY` waiting sessions of one workgroup, `CREDENTIAL_HEAVY` failed tasks of one owner, and the
report's own bound `WATCH_HEAVY` (`ITEMS_MAX`). Every request of every series is held to `BOUND` by the hub's own
measure (`_hub_each`, the line `hub.request ... ms=` of `agent_hub.http.timing`), strict, no percentile. After each
request, outside the measure, the scheduler's worker is drained and then the notification worker that decides the
model access of each placed session (`real_decisions`, as production runs them), and the check asserts that every
session the request left was placed by the rule: none on the private-only device while the switch is on, except after
the owner stored a credential of their own, which that device opens as well. The
statements of the scheduler's worker are read from a fresh `timing.TIMINGS` under their owner `signal scheduler`, each
held to `BOUND` as well. Before #2431 these routes placed every session inside the request, and the heavy series
crossed 100 ms on develop 6b89102 and on #2397 with the switch off and on (V-PR2431, V48 and V17 of
`docs/platform/hub-call-inventory`); those figures stay there as the state before. The volume is an estimate, not a
reading of production.

**Before and after (ADR-1191 section 6).** Each route runs twice on the same scene (`SWITCHES`): with the switch
`admin_private_accesses` on, every placement judged by the one rule, and with it off in the hub's configuration (the
routes' and the one the hub bound, `agent_hub.scheduler.settings`), where the placement makes exactly the statements it
made before #2397 and the rule is never read (`_judged` stays empty). The switch-off figures are the figures before the
change; they are printed beside those with the switch on and held to `BOUND` as well.

**What every test run judges.** The bound is judged only by a measuring run (ADR-3753). What the three routes leave to
the worker, where it places each session and how often it reads the rule stands in functions of its own, which a test
without the mark `timing` runs as well, over the sizes of `SMALL` and `SCENE` (`small`)."""

from __future__ import annotations

import dataclasses
import secrets
from collections.abc import Callable, Iterator, Mapping
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.config import HubConfig, load_config
from agent_hub.contexts import watch
from agent_hub.crypto import context as crypto
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.features import Switches
from agent_hub.http import timing
from agent_hub.notifications import signals as worker
from agent_hub.scheduler import reach, sessionvms, settings
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import model_retry
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase, hub_environ, real_decisions
from tests.platform.hub.contexts.support import WK
from tests.platform.hub.contexts.test_pr_links import BODY_KEY
from tests.platform.hub.contexts.test_pr_watch import KEY, NOTICE
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.models import test_admin_private_access_timing as access_timing
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_admin_private_access import WITHOUT
from tests.platform.hub.models.test_admin_private_access_timing import (
    ANY_LINE,
    BOUND,
    SEEDED,
    TRIES,
    Trio,
    _beside_each,
    _hub_each,
    _joined_device,
    _judged,
    _ms,
    _newest_on,
    _ok,
    _private_scene,
    _serving,
    _warmed,
)
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.access_cases import unpinned
from tests.platform.hub.scheduler.test_reach import crossing

pytestmark = pytest.mark.usefixtures("unsigned_records")
"""The records of these tests are inserted by SQL, without a signature."""

REALISTIC = 1
"""The sessions one request leaves in the common case: the task whose placement a person changes waits alone, an
owner who stores a model credential has one task that failed for want of it, a report names one conflict of a task
whose session ended."""
HEAVY_TRIES = 3
"""The requests of a heavy series: each leaves a whole batch, so three show its figure without hundreds more tasks."""
PLACEMENT_HEAVY = 20
"""Waiting sessions of one workgroup left to the worker by one `PUT /v1/tasks/{task}/placement`: `scheduler.reschedule`
takes every waiting session of the workgroup; 20 is a backlog of a workgroup whose devices were away, chosen, not read
from production."""
CREDENTIAL_HEAVY = 20
"""Failed tasks of one owner continued after one credential write: `model_retry.IN_REQUEST` in the request, the rest
by the worker; 20 is an owner whose model access lapsed while 20 tasks started, chosen, not read from production."""
WATCH_HEAVY = watch.ITEMS_MAX
"""Items of one `POST /v1/device/pr-watch`, each a conflict notice of a task whose session ended: the report's own bound
(`watch.ITEMS_MAX`); it starts at most `watch.STARTS_PER_REPORT` of them."""
SMALL = {
    "TRIES": 1,
    "HEAVY_TRIES": 1,
    "PLACEMENT_HEAVY": 3,
    "CREDENTIAL_HEAVY": model_retry.IN_REQUEST + 1,
    "WATCH_HEAVY": watch.STARTS_PER_REPORT + 1,
}
"""The sizes above for the tests that judge no time (`small`): one request of each series, the heavy one leaving more to
the worker than the request itself starts."""
SCENE = {"ADMIN_ORGS": 2, "RELEASED": 2, "NOISE": 100}
"""The sizes of the scene of `test_admin_private_access_timing` for the same tests."""
CORES, FIRST_CORES = 16, 1024
"""The CPU cores a device and the private-only device report in the tests of `private_only_first`."""
ROOM = {**CAPACITY, "vm_memory_budget_mib": 1 << 20, "pool_ready": 100}
"""The capacity of every device of these scenes: room for every session they place, so no placement waits for room
and the worker places exactly what each request left."""
HIDDEN = timedelta(days=3650)
"""How far `not_before` holds a waiting session back until its request (`scheduler.reschedule` skips it until then)."""
MODEL_KIND = "anthropic_api_key"
"""The model credential the owner stores (`model_kinds.MODEL_KINDS`); the scene's owner holds no primary one. It serves
the tasks of `failed_tasks`, which have no pin (`agent_hub.sessions.model_kinds`)."""
WORKER = "signal scheduler"
"""The owner of the scheduler worker's statements (`agent_hub.scheduler.signals._queue`)."""
SWITCHES = pytest.mark.parametrize("switches", [None, WITHOUT], ids=["admin-private-on", "admin-private-off"])
"""Each route with the switch `admin_private_accesses` on (the test hub's switches, `tests/platform/hub/conftest.py`)
and off in the test hub's configuration (`WITHOUT`): the figures after and before #2397 (module docstring)."""


def _on(switches: Switches | None) -> bool:
    """Whether the test hub runs with the switch on (`SWITCHES`)."""
    return switches is None


@pytest.fixture
def hub_config(scene_db: HubDatabase, start_credit: str, switches: Switches | None) -> HubConfig:
    """The models suites' hub configuration (`tests/platform/hub/billing/conftest.py`) with the feature switches of the
    test (`SWITCHES`), as `test_admin_private_access.hub_config` builds it: the routes and the configuration the hub
    binds (`bound`) both read them."""
    config = load_config(
        hub_environ(
            scene_db,
            AGENT_HUB_BILLING_START_CREDIT_USD=start_credit,
            AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY="",
        )
    )
    return config if switches is None else dataclasses.replace(config, features=switches)


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


@pytest.fixture
def statements(monkeypatch: pytest.MonkeyPatch) -> timing.Timings:
    """A fresh measure of the hub's statements, so only those of this test count (the worker's among them)."""
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    return found


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scene and the series of the test at the sizes of `SCENE` and `SMALL`, not quieted, as nothing is measured;
    requested ahead of the scene (`usefixtures`)."""
    for name, size in SCENE.items():
        monkeypatch.setattr(access_timing, name, size)
    for name, value in {**SMALL, "quiet": lambda *_: None}.items():
        monkeypatch.setitem(globals(), name, value)


@pytest.fixture
def private_only_first(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The private-only device is the one the hub's order takes for every session, so with the switch on only the rule
    moves a session off it: it reports far more cores than the others (`FIRST_CORES`; the order takes the fewest work
    units per core, `occupancy.after`), and no session placed before counts as one whose VM the next one joins
    (`sessionvms.AWAIT`), which would keep every later session on the first one's device. Requested ahead of the scene
    (`usefixtures`)."""
    desk, first = keys.bill.meter.desk, keys.bill.scene.other_device
    stored = desk.set_capacity

    def reported(device: Actor, capacity: Mapping[str, int]) -> None:
        stored(device, {**capacity, "cpus": FIRST_CORES if device.id == first.id else CORES})

    monkeypatch.setattr(desk, "set_capacity", reported)
    monkeypatch.setattr(sessionvms, "AWAIT", timedelta(0))
    for device in (keys.device, first):
        desk.online(device)


@pytest.fixture
def trio(keys: Keys, migrated_db: HubDatabase, bound: None) -> Trio:
    """The scene of `test_admin_private_access_timing.trio_estate`: `_private_scene` (the volume bound of 180
    candidates) with a third device serving the admin organizations, loaded as the fixture's setup and warmed as
    production is (`_warmed`)."""
    with statement_budget.fixture_setup("trio"):
        source = _joined_device(keys)
        _private_scene(keys)
        _serving(keys, source)
        quiet(migrated_db, *SEEDED)
    _warmed(keys, access_timing.ADMIN_ORGS * access_timing.RELEASED)
    return Trio(keys.device, keys.bill.scene.other_device, source)


def _groups(items: list[Any], heavy: int) -> tuple[list[list[Any]], list[list[Any]]]:
    """`items` dealt into `TRIES` groups of `REALISTIC` and `HEAVY_TRIES` groups of `heavy`."""
    first = TRIES * REALISTIC
    realistic = [items[index : index + REALISTIC] for index in range(0, first, REALISTIC)]
    rest = items[first:]
    return realistic, [rest[index : index + heavy] for index in range(0, HEAVY_TRIES * heavy, heavy)]


def _count(heavy: int) -> int:
    return TRIES * REALISTIC + HEAVY_TRIES * heavy


def _on_source(keys: Keys, trio: Trio, count: int) -> list[tuple[str, str]]:
    """`count` tasks of the private organization whose main session was placed on the source (only it online), then
    the serving and the private-only device online beside it, every device with `ROOM`. `(task, session)` each."""
    desk, writer = keys.bill.meter.desk, keys.bill.scene.writer
    desk.offline(trio.serving)
    desk.offline(trio.private_only)
    desk.online(trio.source, ROOM)
    started = [desk.started(writer) for _ in range(count)]
    placed = keys.rows(
        "SELECT DISTINCT device_id::text FROM hub.session WHERE id = ANY(%s::uuid[])", [s for _, s in started]
    )
    assert placed == [(trio.source.id,)], placed
    desk.online(trio.serving, ROOM)
    desk.online(trio.private_only, ROOM)
    return [(str(task), str(session)) for task, session in started]


def _series(
    keys: Keys,
    groups: list[list[Any]],
    caplog: pytest.LogCaptureFixture,
    *,
    before: Callable[[list[Any]], object],
    call: Callable[[list[Any]], object],
    after: Callable[[list[Any]], object],
) -> list[tuple[float, float]]:
    """One request per group (`_hub_each`, the hub's measure of each, `ANY_LINE`): `before` prepares the group outside
    the measure, `call` makes its one request; then, outside the measure, the scheduler's worker places what the request
    left, the notification worker decides the model access of each placed session (`real_decisions`), and `after`
    checks the group."""
    current: list[list[Any]] = [[]]
    pending = iter(groups)

    def prepared() -> None:
        current[0] = next(pending)
        before(current[0])

    def checked() -> None:
        # the placements the request left for after its answer, then the access decisions they leave, as in production
        scheduler_signals.wait()
        worker.wait()
        scheduler_signals.wait()
        after(current[0])

    with real_decisions(keys.hub):
        return _hub_each(lambda: call(current[0]), caplog, len(groups), prepared, checked, line=ANY_LINE)


def _worker_statements(found: timing.Timings) -> list[timing.StatementFigures]:
    return [item for item in found.snapshot().statements if item.owner == WORKER]


def _report(
    route: str, per_request: int, found: list[tuple[float, float]], readings: int, largest: float, *, on: bool
) -> str:
    """The line of one series: the slowest request by the hub's measure, of how many, the readings of the rule and the
    largest statement of the scheduler's worker so far."""
    slowest = max(hub for hub, _client in found) * 1000
    switch = "on" if on else "off"
    return (
        f"\nE-87 {route} (switch {switch}, {per_request} session(s) per request, private organization, a private-only"
        f" device beside, placed by the worker after the answer): hub {slowest:.1f} ms (slowest of {len(found)});"
        f" readings {readings}; worker statements largest {largest * 1000:.1f} ms so far; every request hub ms"
        f" {_ms(found, 0)}, client ms {_ms(found, 1)}"
    )


def _measured(
    trio: Trio,
    *,
    judged: list[tuple[list[str], bool]],
    statements: timing.Timings,
    series: dict[int, list[list[Any]]],
    run: Callable[[list[list[Any]]], list[tuple[float, float]]],
    route: str,
    on: bool,
    placed: Callable[[int], int] = lambda per_request: per_request,
) -> dict[str, float]:
    """Each series of `series` (sessions per request: groups) run by `run`, its readings of the rule checked and its
    line printed: with the switch on at least one reading per session placed (`placed` of the sessions per request),
    each judging the serving and the private-only device and finding an organization served; with it off none (the
    statements before #2397). The slowest request of all series and the slowest call of each statement of the
    scheduler's worker, in seconds."""
    lines = []
    measured: list[tuple[float, float]] = []
    for per_request, groups in series.items():
        judged.clear()
        found = run(groups)
        if on:
            assert len(judged) >= placed(per_request) * len(groups), (route, per_request, judged)
            assert _beside_each(trio, judged, exactly=False), (route, per_request, judged)
        else:
            assert judged == [], (route, per_request, judged)
        largest = max((item.largest for item in _worker_statements(statements)), default=0.0)
        lines.append(_report(route, per_request, found, len(judged), largest, on=on))
        measured.extend(found)
    print("".join(lines))
    switch = f"switch {'on' if on else 'off'}"
    worker_statements = _worker_statements(statements)
    assert worker_statements, f"{route}, {switch}: the worker ran no statement"
    # by the digest: the shown text of a statement is cut, so several statements share one
    figures = {f"{route}, {switch}: {item.shape.digest} {item.shape.text}": item.largest for item in worker_statements}
    return {**figures, f"{route}, {switch}": max(hub for hub, _client in measured)}


def _within(figures: dict[str, float]) -> None:
    """Every figure of `_measured` stays below `BOUND`."""
    over = {name: round(seconds * 1000, 1) for name, seconds in figures.items() if seconds >= BOUND}
    assert over == {}, over


@pytest.fixture
def waiting_sessions(keys: Keys, trio: Trio) -> tuple[Trio, list[tuple[str, str]]]:
    """`_count(PLACEMENT_HEAVY)` tasks of the private organization created while no device was online, so each main
    session waits (`requested`, no device), held back by `not_before` (`HIDDEN`) until its request; then the serving and
    the private-only device online with `ROOM`, the source offline. Built in the fixture's setup."""
    desk, writer = keys.bill.meter.desk, keys.bill.scene.writer
    with statement_budget.fixture_setup("waiting_sessions"):
        for device in (trio.serving, trio.private_only, trio.source):
            desk.offline(device)
        started = [desk.started(writer) for _ in range(_count(PLACEMENT_HEAVY))]
        sessions = [session for _, session in started]
        keys.execute(
            "UPDATE hub.session SET not_before = %s WHERE id = ANY(%s::uuid[])", keys.hub.clock() + HIDDEN, sessions
        )
        [(waiting,)] = keys.rows(
            "SELECT count(*) FROM hub.session WHERE id = ANY(%s::uuid[]) AND device_id IS NULL AND state = 'requested'",
            sessions,
        )
        assert waiting == len(sessions), waiting
        desk.online(trio.serving, ROOM)
        desk.online(trio.private_only, ROOM)
    return trio, [(str(task), str(session)) for task, session in started]


def _placement_choices(
    keys: Keys,
    *,
    waiting_sessions: tuple[Trio, list[tuple[str, str]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    statements: timing.Timings,
    switches: Switches | None,
) -> dict[str, float]:
    """`PUT /v1/tasks/{task}/placement` ("Choose automatically") of a task of the private organization: the request
    stores the choice and answers; the worker re-places every waiting session of the workgroup right after it
    (`scheduler.reschedule`, `load.choose_reaching`), each judged by the one rule over the serving and the private-only
    device while the switch is on. Before each request its group's sessions are released (`not_before` cleared):
    `REALISTIC` (the task's own session) in `TRIES` requests and `PLACEMENT_HEAVY` in `HEAVY_TRIES`. None of the group
    is placed before its request; after the worker each is: with the switch on every session on the serving device,
    with it off on one of the two online devices, as before #2397."""
    on = _on(switches)
    trio, started = waiting_sessions
    judged = _judged(monkeypatch)
    writer = keys.bill.scene.writer
    realistic, heavy = _groups(started, PLACEMENT_HEAVY)

    def sessions_of(group: list[tuple[str, str]]) -> list[str]:
        return [session for _, session in group]

    def release(group: list[tuple[str, str]]) -> None:
        keys.execute("UPDATE hub.session SET not_before = NULL WHERE id = ANY(%s::uuid[])", sessions_of(group))
        [(unplaced,)] = keys.rows(
            "SELECT count(*) FROM hub.session WHERE id = ANY(%s::uuid[]) AND device_id IS NULL", sessions_of(group)
        )
        assert unplaced == len(group), unplaced

    def put(group: list[tuple[str, str]]) -> None:
        _ok(writer.browser.put(f"/v1/tasks/{group[0][0]}/placement", json={"device_id": None, "vm_id": None}))

    def placed(group: list[tuple[str, str]]) -> None:
        found = keys.rows(
            "SELECT device_id::text, count(*) FROM hub.session WHERE id = ANY(%s::uuid[]) GROUP BY device_id",
            sessions_of(group),
        )
        if on:
            assert found == [(trio.serving.id, len(group))], found
        else:
            assert {str(device) for device, _ in found} <= set(trio.beside), found
            assert sum(int(count) for _, count in found) == len(group), found

    return _measured(
        trio,
        judged=judged,
        statements=statements,
        series={REALISTIC: realistic, PLACEMENT_HEAVY: heavy},
        run=lambda groups: _series(keys, groups, caplog, before=release, call=put, after=placed),
        route="PUT /v1/tasks/{task}/placement",
        on=on,
    )


@pytest.mark.timing
@pytest.mark.timeout(900)
@SWITCHES
def test_a_placement_choice_leaving_waiting_sessions_of_the_private_organization_to_the_worker_is_measured(
    keys: Keys,
    *,
    waiting_sessions: tuple[Trio, list[tuple[str, str]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    statements: timing.Timings,
    switches: Switches | None,
) -> None:
    """`_placement_choices` at the volume of the module docstring, each figure below `BOUND`."""
    figures = _placement_choices(
        keys,
        waiting_sessions=waiting_sessions,
        caplog=caplog,
        monkeypatch=monkeypatch,
        statements=statements,
        switches=switches,
    )
    _within(figures)


@SWITCHES
@pytest.mark.usefixtures("small", "private_only_first")
def test_after_a_placement_choice_the_worker_places_the_waiting_sessions_by_the_rule(
    keys: Keys,
    *,
    waiting_sessions: tuple[Trio, list[tuple[str, str]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    statements: timing.Timings,
    switches: Switches | None,
) -> None:
    """`_placement_choices` in every test run."""
    _placement_choices(
        keys,
        waiting_sessions=waiting_sessions,
        caplog=caplog,
        monkeypatch=monkeypatch,
        statements=statements,
        switches=switches,
    )


@pytest.fixture
def failed_tasks(keys: Keys, trio: Trio) -> tuple[Trio, list[tuple[str, str]]]:
    """`_count(CREDENTIAL_HEAVY)` tasks of `_on_source` whose main session failed for want of model access before it
    delivered its prompt (`model_access_unavailable`, the prompt pending). The state is written as test data: the
    scene's owner holds released subscriptions, so the hub's own path would answer such a failure with its own attempt
    (`sessions.recovery`); an owner without any model credential - the admin organizations' subscriptions owned by
    others - reaches it in production. The tasks have no pin, as this reason says: the hub pins them by the switch, with
    it off to DFX access, which no stored credential serves. The tasks stay out of `model_retry.FAILED_SQL` (not
    `failed`) until their request. The owner's setting lets a session cross, else the API key each request stores bars
    the organizations' subscriptions (`reach.subscriptions`) and no device is judged by the rule. Built in the fixture's
    setup."""
    with statement_budget.fixture_setup("failed_tasks"):
        crossing(keys.bill.meter.desk)
        started = _on_source(keys, trio, _count(CREDENTIAL_HEAVY))
        unpinned(keys.bill.meter.desk, *(task for task, _ in started))
        keys.execute(
            "UPDATE hub.session SET state = 'failed', state_reason = %s WHERE id = ANY(%s::uuid[])",
            model_retry.REASON,
            [session for _, session in started],
        )
    return trio, started


def _model_record(keys: Keys, record: str, version: int) -> dict[str, Any]:
    """Version `version` of the owner's model credential `MODEL_KIND`, sealed under the owner's `CK` epoch 1 and signed
    by the owner's registered identity (as `credentials.support.Desk.record`)."""
    writer = keys.bill.scene.writer
    keys.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
        " ON CONFLICT DO NOTHING",
        writer.id,
        keys.hub.clock(),
    )
    fields = credential_format.new_header(
        id=record,
        owner=writer.id,
        kind=MODEL_KIND,
        version=version,
        epoch=1,
        author=writer.id,
        ts=format_time(keys.hub.clock()),
    )
    sealed: dict[str, Any] = credential_format.seal_credential(
        secrets.token_bytes(32), fields, b'{"key":"k"}', writer.identity.sig
    )
    return sealed


def _model_credentials(
    keys: Keys,
    *,
    failed_tasks: tuple[Trio, list[tuple[str, str]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    statements: timing.Timings,
    switches: Switches | None,
) -> dict[str, float]:
    """`PUT /v1/me/credentials/anthropic_api_key` of the owner: in its transaction the hub creates the attempt of at
    most `model_retry.IN_REQUEST` of the owner's tasks that failed for want of model access, each waiting
    (`model_retry.after_credential`, `retry.start` with `later`), and marks the rest; right after the answer the worker
    creates the others (`model_retry.continue_later`) and places every attempt, each judged by the one rule while the
    switch is on. Before each request its group's tasks become `failed`: `REALISTIC` in `TRIES` requests and
    `CREDENTIAL_HEAVY` in `HEAVY_TRIES`; the record is sealed outside the measure. After the worker every task of the
    group has its attempt, each placed on any of the online devices: each holds the owner's key and so opens the
    credential just stored (`scheduler.reach`), also the private-only one. With the switch on that device opens the
    session's access through the owner's own key alone: without it, it still opens none of the released records."""
    on = _on(switches)
    trio, started = failed_tasks
    judged = _judged(monkeypatch)
    writer = keys.bill.scene.writer
    realistic, heavy = _groups(started, CREDENTIAL_HEAVY)
    found_record = keys.rows(
        "SELECT id::text, version FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary",
        writer.id,
        MODEL_KIND,
    )
    record, version = (found_record[0][0], int(found_record[0][1])) if found_record else (uuid7(), 0)
    stored = [version]
    prepared: list[dict[str, Any]] = []

    def attempts(group: list[tuple[str, str]], *, placed: bool) -> int:
        [(count,)] = keys.rows(
            "SELECT count(*) FROM hub.session s JOIN hub.session_transition t ON t.session_id = s.id AND t.seq = 1"
            " WHERE s.task_id = ANY(%s::uuid[]) AND t.reason = %s AND (s.device_id IS NOT NULL) = %s",
            [task for task, _ in group],
            model_retry.REASON,
            placed,
        )
        return int(count)

    def failed(group: list[tuple[str, str]]) -> None:
        keys.hub.clock.advance(1)
        keys.execute(
            "UPDATE hub.task SET state = 'failed', state_reason = %s WHERE id = ANY(%s::uuid[])",
            model_retry.REASON,
            [task for task, _ in group],
        )
        prepared[:] = [_model_record(keys, record, stored[0] + 1)]

    def put(_group: list[tuple[str, str]]) -> None:
        body = {"record": prepared[0], "expected_version": stored[0]}
        _ok(writer.browser.put(f"/v1/me/credentials/{MODEL_KIND}", json=body))
        stored[0] += 1

    def continued(group: list[tuple[str, str]]) -> None:
        assert attempts(group, placed=True) == len(group), attempts(group, placed=False)
        assert attempts(group, placed=False) == 0
        placed = _newest_on(keys, [task for task, _ in group])
        assert sum(count for _, count in placed) == len(group), placed
        assert "None" not in dict(placed), placed

    figures = _measured(
        trio,
        judged=judged,
        statements=statements,
        series={REALISTIC: realistic, CREDENTIAL_HEAVY: heavy},
        run=lambda groups: _series(keys, groups, caplog, before=failed, call=put, after=continued),
        route="PUT /v1/me/credentials/{kind}",
        on=on,
    )
    if on:
        with keys.hub.pool.connection() as connection:
            now = keys.hub.clock()
            walk = reach.walked(connection, started[0][0], writer.id)
            found = reach.subscriptions(connection, keys.org, writer.id, walk, trio.beside, now=now, private=True)
            assert reach.lacking(connection, trio.beside, found, now) == set(), found
            released = dataclasses.replace(found, api_key=None)
            assert reach.lacking(connection, trio.beside, released, now) == {trio.private_only.id}, released
    return figures


@pytest.mark.timing
@pytest.mark.timeout(900)
@SWITCHES
def test_a_model_credential_leaving_failed_tasks_of_the_private_organization_to_the_worker_is_measured(
    keys: Keys,
    *,
    failed_tasks: tuple[Trio, list[tuple[str, str]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    statements: timing.Timings,
    switches: Switches | None,
) -> None:
    """`_model_credentials` at the volume of the module docstring, each figure below `BOUND`."""
    figures = _model_credentials(
        keys,
        failed_tasks=failed_tasks,
        caplog=caplog,
        monkeypatch=monkeypatch,
        statements=statements,
        switches=switches,
    )
    _within(figures)


@SWITCHES
@pytest.mark.usefixtures("small")
def test_after_a_model_credential_the_worker_places_an_attempt_of_every_failed_task(
    keys: Keys,
    *,
    failed_tasks: tuple[Trio, list[tuple[str, str]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    statements: timing.Timings,
    switches: Switches | None,
) -> None:
    """`_model_credentials` in every test run."""
    _model_credentials(
        keys,
        failed_tasks=failed_tasks,
        caplog=caplog,
        monkeypatch=monkeypatch,
        statements=statements,
        switches=switches,
    )


def _tag(number: int) -> str:
    return crypto.pr_link_tag(crypto.pr_link_key(WK), "example-org/example-repo", number)


@pytest.fixture
def ended_links(keys: Keys, trio: Trio) -> tuple[Trio, list[tuple[str, str]]]:
    """`_count(WATCH_HEAVY)` tasks of the private organization whose main session was placed on the private-only device
    (only it online), walked to `working` there, a device link of it registered by that device (`POST
    /v1/device/pr-links`, its own pull request), then the session `stopped` without a person's stop, so a conflict
    notice of the link starts the task's next main session; then the serving device and the source online beside it,
    every device with `ROOM`. The private-only device reports: the device routes of the watch verify the membership log
    of every organization the reporting device acts in (`device.access.device_view`), and the admin organizations of
    the scene are written as rows without a log, so a device acting in them cannot report here. Built in the fixture's
    setup. `(task, tag)` each."""
    desk, writer = keys.bill.meter.desk, keys.bill.scene.writer
    client = keys.bill.meter.outbox.fleet.client(trio.private_only)
    with statement_budget.fixture_setup("ended_links"):
        desk.offline(trio.serving)
        desk.offline(trio.source)
        desk.online(trio.private_only, ROOM)
        started = []
        for _ in range(_count(WATCH_HEAVY)):
            task, session = desk.started(writer)
            started.append((str(task), str(session)))
        sessions = [session for _, session in started]
        placed = keys.rows("SELECT DISTINCT device_id::text FROM hub.session WHERE id = ANY(%s::uuid[])", sessions)
        assert placed == [(trio.private_only.id,)], placed
        for session in sessions:
            desk.walk(session, "vm_assigning", "prompt_delivering", "working", device=trio.private_only)
        linked = []
        for number, (task, session) in enumerate(started, start=1000):
            tag = _tag(number)
            body = crypto.seal_pr_link(
                BODY_KEY,
                wg_id=str(desk.wg),
                epoch=1,
                tag=tag,
                task_id=task,
                origin=f"device:{session}",
                repo="Example-Org/Example-Repo",
                number=number,
            )
            response = client.post(
                "/v1/device/pr-links", json={"session_id": session, "epoch": 1, "tag": tag, "sealed": body}
            )
            _ok(response)
            linked.append((task, tag))
        keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = ANY(%s::uuid[])", sessions)
        desk.online(trio.serving, ROOM)
        desk.online(trio.source, ROOM)
    return trio, linked


def _starts(per_request: int) -> int:
    """The sessions a report of `per_request` startable items starts (`watch.STARTS_PER_REPORT`)."""
    return min(per_request, watch.STARTS_PER_REPORT)


def _conflict_reports(
    keys: Keys,
    *,
    ended_links: tuple[Trio, list[tuple[str, str]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    statements: timing.Timings,
    switches: Switches | None,
) -> dict[str, float]:
    """`POST /v1/device/pr-watch` by the private-only device with one conflict item and its notice per link of the
    group: the hub starts the next main session of at most `watch.STARTS_PER_REPORT` tasks, the first in the order of
    the items (`watch._wake`, `_start`), each created waiting, and keeps the notices of the others (`waits`); right
    after the answer the worker places each started session over the three devices, judged by the one rule while the
    switch is on. `REALISTIC` item in `TRIES` requests and `WATCH_HEAVY` (`watch.ITEMS_MAX`) in `HEAVY_TRIES`. After the
    worker every started session is placed; with the switch on none on the private-only device."""
    on = _on(switches)
    trio, linked = ended_links
    judged = _judged(monkeypatch)
    desk = keys.bill.meter.desk
    client = keys.bill.meter.outbox.fleet.client(trio.private_only)
    realistic, heavy = _groups(linked, WATCH_HEAVY)
    answers: list[Any] = []

    def ticked(_group: list[tuple[str, str]]) -> None:
        # the device's next tick: one second later (as `test_pr_watch.report`), every device's heartbeat fresh
        keys.hub.clock.advance(1)
        keys.execute(
            "UPDATE hub.device_presence SET last_heartbeat_at = %s WHERE device_id = ANY(%s::uuid[])",
            keys.hub.clock(),
            [trio.serving.id, trio.private_only.id, trio.source.id],
        )

    def report(group: list[tuple[str, str]]) -> None:
        items = [
            {
                "wg_id": str(desk.wg),
                "epoch": 1,
                "tag": tag,
                "state": "conflict",
                "conflict_key": KEY,
                "notice": NOTICE,
            }
            for _task, tag in group
        ]
        response = client.post("/v1/device/pr-watch", json={"items": items})
        _ok(response)
        answers[:] = [response.json()]

    def started(group: list[tuple[str, str]]) -> None:
        starts = _starts(len(group))
        wakes = [item.get("wake") for item in answers[0]["items"]]
        assert wakes == ["started"] * starts + ["waits"] * (len(group) - starts), answers[0]
        placed = _newest_on(keys, [task for task, _ in group[:starts]])
        assert sum(count for _, count in placed) == starts, placed
        assert "None" not in dict(placed), placed
        if on:
            assert trio.private_only.id not in dict(placed), placed

    return _measured(
        trio,
        judged=judged,
        statements=statements,
        series={REALISTIC: realistic, WATCH_HEAVY: heavy},
        run=lambda groups: _series(keys, groups, caplog, before=ticked, call=report, after=started),
        route="POST /v1/device/pr-watch",
        on=on,
        placed=_starts,
    )


@pytest.mark.timing
@pytest.mark.timeout(900)
@SWITCHES
def test_a_conflict_report_leaving_starts_of_the_private_organization_to_the_worker_is_measured(
    keys: Keys,
    *,
    ended_links: tuple[Trio, list[tuple[str, str]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    statements: timing.Timings,
    switches: Switches | None,
) -> None:
    """`_conflict_reports` at the volume of the module docstring, each figure below `BOUND`."""
    figures = _conflict_reports(
        keys,
        ended_links=ended_links,
        caplog=caplog,
        monkeypatch=monkeypatch,
        statements=statements,
        switches=switches,
    )
    _within(figures)


@SWITCHES
@pytest.mark.usefixtures("small", "private_only_first")
def test_after_a_conflict_report_the_worker_places_every_started_session_by_the_rule(
    keys: Keys,
    *,
    ended_links: tuple[Trio, list[tuple[str, str]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    statements: timing.Timings,
    switches: Switches | None,
) -> None:
    """`_conflict_reports` in every test run."""
    _conflict_reports(
        keys,
        ended_links=ended_links,
        caplog=caplog,
        monkeypatch=monkeypatch,
        statements=statements,
        switches=switches,
    )
