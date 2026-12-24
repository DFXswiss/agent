"""U-HUB-models (timing, rule E-87, ADR-1191 section 6), ADR-1907 section 2, #2397: the routes that place several
sessions of an admin's private organization in one request, each placement judged by the one rule of the access
decision (`agent_hub.scheduler.reach.admin_subscriptions`), driven through the hub with the scene of
`test_admin_private_access_timing.py` (`Trio`: the switch on, the volume bound of 180 candidates, a private-only device
online beside a device serving the admin organizations, the hub's measure of every single request):

- `PUT /v1/tasks/{task}/placement` re-places every waiting session of the task's workgroup after its commit, inside the
  request (`agent_hub.placement.routes._put_task`, `scheduler.reschedule`);
- `PUT /v1/me/credentials/{kind}` with a model credential creates and places the attempt of every task of the owner
  that failed for want of model access (`sessions.model_retry.after_credential`, `retry.start`, `load.decide`);
  `PUT /v1/device/credentials/{owner}/{kind}` runs the same function on the same tasks and is not driven here;
- `POST /v1/device/pr-watch` starts and places a new main session for each item of a conflict notice whose task's
  newest main session ended (`contexts.watch._wake`, `_start`, `load.decide`), up to `watch.ITEMS_MAX` items.

None of the three bounds the sessions it places in one request but the report's `ITEMS_MAX`. Each route is driven with
`REALISTIC` session per request (`TRIES` requests, each held to `BOUND`) and with a heavy number (`HEAVY_TRIES`
requests): `PLACEMENT_HEAVY` waiting sessions of one workgroup, `CREDENTIAL_HEAVY` failed tasks of one owner, and the
report's own bound `WATCH_HEAVY` (`ITEMS_MAX`). The heavy series are printed with the slowest request and the cost per
session placed, and not asserted: the routes place them inside the request already without the switch, each session
costs about 25 ms there, so a request of about four sessions or more crosses the bound, and that overrun is recorded as
the open violation V-PR2397 of `docs/platform/hub-call-inventory` for the owner's decision (bound the sessions per
request, or hand them to the job that places waiting sessions), as `test_admin_private_access_timing.RELEASED` leaves
the volume of 5 x 200 candidates to V6, V7 and V33. The access decisions a request leaves for after its answer run on
the real notification worker (`real_decisions`), drained after each request outside the measure, as production runs
them. The volume is an estimate, not a reading of production."""

from __future__ import annotations

import secrets
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.contexts import watch
from agent_hub.crypto import context as crypto
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.notifications import signals as worker
from agent_hub.scheduler import settings
from agent_hub.sessions import model_retry
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase, real_decisions
from tests.platform.hub.contexts.support import WK
from tests.platform.hub.contexts.test_pr_links import BODY_KEY
from tests.platform.hub.contexts.test_pr_watch import KEY, NOTICE
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.models.support import Keys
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
from tests.platform.hub.quiet import quiet

REALISTIC = 1
"""The sessions one request places in the common case: the task whose placement a person changes waits alone, an
owner who stores a model credential has one task that failed for want of it, a report names one conflict of a task
whose session ended."""
HEAVY_TRIES = 3
"""The requests of a heavy series: each places a whole batch, so three show its figure without hundreds more tasks."""
PLACEMENT_HEAVY = 20
"""Waiting sessions of one workgroup re-placed by one `PUT /v1/tasks/{task}/placement`: `scheduler.reschedule` takes
every waiting session of the workgroup, no bound; 20 is a backlog of a workgroup whose devices were away, chosen, not
read from production."""
CREDENTIAL_HEAVY = 20
"""Failed tasks of one owner continued by one credential write: `model_retry._FAILED` takes every one, no bound; 20 is
an owner whose model access lapsed while 20 tasks started, chosen, not read from production."""
WATCH_HEAVY = watch.ITEMS_MAX
"""Items of one `POST /v1/device/pr-watch`, each a conflict notice of a task whose session ended: the report's own bound
(`watch.ITEMS_MAX`), the only bound of the three routes."""
ROOM = {**CAPACITY, "vm_memory_budget_mib": 1 << 20, "vm_slots_total": 1000, "vm_slots_free": 1000, "pool_ready": 100}
"""The capacity of every device of these scenes: room for every session they place, so no placement waits for room
and each request places exactly its batch."""
HIDDEN = timedelta(days=3650)
"""How far `not_before` holds a waiting session back until its request (`scheduler.reschedule` skips it until then)."""
MODEL_KIND = "anthropic_api_key"
"""The model credential the owner stores (`model_retry.MODEL_KINDS`); the scene's owner holds no primary one."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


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
    _warmed(keys)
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
    the measure, `call` makes its one request, `after` checks it outside the measure."""
    current: list[list[Any]] = [[]]
    pending = iter(groups)

    def prepared() -> None:
        current[0] = next(pending)
        before(current[0])

    def checked() -> None:
        # the access decisions the request left for after its answer, on the notification worker as in production
        # (`real_decisions`), finished before the check and the next request
        worker.wait()
        after(current[0])

    with real_decisions(keys.hub):
        return _hub_each(lambda: call(current[0]), caplog, len(groups), prepared, checked, line=ANY_LINE)


def _report(route: str, per_request: int, found: list[tuple[float, float]], readings: int) -> str:
    """The line of one series: the slowest request by the hub's measure, of how many, the cost per session placed."""
    slowest = max(hub for hub, _client in found) * 1000
    return (
        f"\nE-87 {route} ({per_request} session(s) per request, private organization, a private-only device beside):"
        f" hub {slowest:.1f} ms (slowest of {len(found)}), {slowest / per_request:.1f} ms per session; readings"
        f" {readings}; every request hub ms {_ms(found, 0)}, client ms {_ms(found, 1)}"
    )


def _measured(
    trio: Trio,
    judged: list[tuple[list[str], bool]],
    series: dict[int, list[list[Any]]],
    run: Callable[[list[list[Any]]], list[tuple[float, float]]],
    route: str,
) -> dict[int, list[tuple[float, float]]]:
    """Each series of `series` (sessions per request: groups) run by `run`, its readings of the rule checked (at least
    one per session placed, each judging the serving and the private-only device and finding an organization served)
    and its line printed."""
    found: dict[int, list[tuple[float, float]]] = {}
    lines = []
    for per_request, groups in series.items():
        judged.clear()
        found[per_request] = run(groups)
        assert len(judged) >= per_request * len(groups), (route, per_request, judged)
        assert _beside_each(trio, judged, exactly=False), (route, per_request, judged)
        lines.append(_report(route, per_request, found[per_request], len(judged)))
    print("".join(lines))
    return found


def _within(found: dict[int, list[tuple[float, float]]], route: str) -> None:
    """Every request of the realistic series below `BOUND` by the hub's measure (module docstring: the heavy series
    are recorded, not asserted)."""
    realistic = [hub for hub, _client in found[REALISTIC]]
    assert all(hub < BOUND for hub in realistic), f"{route}: {_ms(found[REALISTIC], 0)} (hub)"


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


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_placement_choice_re_placing_waiting_sessions_of_the_private_organization_is_measured(
    keys: Keys,
    waiting_sessions: tuple[Trio, list[tuple[str, str]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`PUT /v1/tasks/{task}/placement` ("Choose automatically") of a task of the private organization: after its commit
    the request re-places every waiting session of the workgroup (`scheduler.reschedule`, `load.choose_reaching`), each
    judged by the one rule over the serving and the private-only device. Before each request its group's sessions are
    released (`not_before` cleared): `REALISTIC` (the task's own session) in `TRIES` requests and `PLACEMENT_HEAVY` in
    `HEAVY_TRIES`. Each request placed its whole group, every session on the serving device."""
    trio, started = waiting_sessions
    judged = _judged(monkeypatch)
    writer = keys.bill.scene.writer
    realistic, heavy = _groups(started, PLACEMENT_HEAVY)

    def release(group: list[tuple[str, str]]) -> None:
        keys.execute(
            "UPDATE hub.session SET not_before = NULL WHERE id = ANY(%s::uuid[])", [session for _, session in group]
        )

    def put(group: list[tuple[str, str]]) -> None:
        _ok(writer.browser.put(f"/v1/tasks/{group[0][0]}/placement", json={"device_id": None, "vm_id": None}))

    def placed(group: list[tuple[str, str]]) -> None:
        found = keys.rows(
            "SELECT device_id::text, count(*) FROM hub.session WHERE id = ANY(%s::uuid[]) GROUP BY device_id",
            [session for _, session in group],
        )
        assert found == [(trio.serving.id, len(group))], found

    found = _measured(
        trio,
        judged,
        {REALISTIC: realistic, PLACEMENT_HEAVY: heavy},
        lambda groups: _series(keys, groups, caplog, before=release, call=put, after=placed),
        "PUT /v1/tasks/{task}/placement",
    )
    _within(found, "PUT /v1/tasks/{task}/placement")


@pytest.fixture
def failed_tasks(keys: Keys, trio: Trio) -> tuple[Trio, list[tuple[str, str]]]:
    """`_count(CREDENTIAL_HEAVY)` tasks of `_on_source` whose main session failed for want of model access before it
    delivered its prompt (`model_access_unavailable`, the prompt pending). The state is written as test data: the
    scene's owner holds released subscriptions, so the hub's own path would answer such a failure with its own attempt
    (`sessions.recovery`); an owner without any model credential - the admin organizations' subscriptions owned by
    others - reaches it in production. The tasks stay out of `model_retry._FAILED` (not `failed`) until their request.
    Built in the fixture's setup."""
    with statement_budget.fixture_setup("failed_tasks"):
        started = _on_source(keys, trio, _count(CREDENTIAL_HEAVY))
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


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_model_credential_continuing_failed_tasks_of_the_private_organization_is_measured(
    keys: Keys,
    failed_tasks: tuple[Trio, list[tuple[str, str]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`PUT /v1/me/credentials/anthropic_api_key` of the owner: in its transaction the hub creates and places the
    attempt of every task of the owner that failed for want of model access (`model_retry.after_credential`,
    `retry.start`, `load.decide`), each judged by the one rule. Before each request its group's tasks become `failed`:
    `REALISTIC` in `TRIES` requests and `CREDENTIAL_HEAVY` in `HEAVY_TRIES`; the record is sealed outside the measure.
    Each request continued its whole group, no attempt on the private-only device."""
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

    def failed(group: list[tuple[str, str]]) -> None:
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
        placed = _newest_on(keys, [task for task, _ in group])
        assert sum(count for _, count in placed) == len(group), placed
        assert trio.private_only.id not in dict(placed), placed
        assert "None" not in dict(placed), placed
        [(attempts,)] = keys.rows(
            "SELECT count(*) FROM hub.session s JOIN hub.session_transition t ON t.session_id = s.id AND t.seq = 1"
            " WHERE s.task_id = ANY(%s::uuid[]) AND t.reason = %s",
            [task for task, _ in group],
            model_retry.REASON,
        )
        assert attempts == len(group), attempts

    found = _measured(
        trio,
        judged,
        {REALISTIC: realistic, CREDENTIAL_HEAVY: heavy},
        lambda groups: _series(keys, groups, caplog, before=failed, call=put, after=continued),
        "PUT /v1/me/credentials/{kind}",
    )
    _within(found, "PUT /v1/me/credentials/{kind}")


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


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_conflict_report_starting_sessions_of_the_private_organization_is_measured(
    keys: Keys,
    ended_links: tuple[Trio, list[tuple[str, str]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`POST /v1/device/pr-watch` by the private-only device with one conflict item and its notice per link of the
    group: for each the hub starts the task's next main session (`watch._wake`, `_start`, `load.decide`) over the three
    devices, judged by the one rule. `REALISTIC` item in `TRIES` requests and `WATCH_HEAVY` (`watch.ITEMS_MAX`) in
    `HEAVY_TRIES`. Every item answered `started`, and no new main session landed on the private-only device."""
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
        assert [item.get("wake") for item in answers[0]["items"]] == ["started"] * len(group), answers[0]
        placed = _newest_on(keys, [task for task, _ in group])
        assert sum(count for _, count in placed) == len(group), placed
        assert trio.private_only.id not in dict(placed), placed

    found = _measured(
        trio,
        judged,
        {REALISTIC: realistic, WATCH_HEAVY: heavy},
        lambda groups: _series(keys, groups, caplog, before=ticked, call=report, after=started),
        "POST /v1/device/pr-watch",
    )
    _within(found, "POST /v1/device/pr-watch")
