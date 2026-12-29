"""U-HUB-centralbuilds (ADR-538 section 4c; 03-api.md section 6.1): the routes of the executor's steps and the
device's reports, the job of the loop and the fields of the desired state, through the hub's application."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.centralbuilds import jobs, loop, seams, store
from agent_hub.features import CENTRAL_BUILDS
from agent_hub.pulls.github_app import GitHubAppError, RateGuard, RestAnswer
from agent_hub.scheduler import occupancy
from tests.platform import feature_switches
from tests.platform.hub.central.test_central import central_state, certificate, features, post
from tests.platform.hub.central.test_renewals import online
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor

from .test_store import CHANNEL, EXTERNAL_RULE, HEAD, NEWER, RULE_ID, SESSION_ID, _builder, _fixed_task, _room, item

STEPS, REPORTS = "/v1/device/central-builds/steps", "/v1/device/central-builds/reports"
OFF = feature_switches.without(CENTRAL_BUILDS)
builds_off = pytest.mark.parametrize("switches", [OFF], ids=["central-builds-off"])
"""A test hub with every feature on but `central_builds`."""


def _waiting(desk: Desk, executor: Actor, *, state: str = loop.JUDGE, device: str | None = None) -> str:
    """One build of the rule in `state` for the executor (written directly, as the loop leaves it)."""
    build = loop.Build(
        "01a27e33-0000-7000-8000-0000000000b9",
        RULE_ID,
        1,
        "api-beta",
        "example-org/api",
        HEAD,
        state,
        executor=executor.id,
        device=device,
        placements=0 if device is None else 1,
    )
    with desk.hub.pool.connection() as connection, connection.transaction():
        store.append(connection, build, desk.hub.clock())
    return build.id


@pytest.fixture
def executor(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> Actor:
    found: Actor = desk.fleet.platform_device()[0]
    post(desk, certificate(desk, found))
    features(desk, found, store.FEATURE)
    online(desk, found)
    monkeypatch.setattr(seams, "rules", lambda connection: [item()])
    monkeypatch.setattr(seams, "channel", lambda connection, device: CHANNEL)
    return found


def test_the_executor_reports_its_steps(desk: Desk, executor: Actor) -> None:
    build = _waiting(desk, executor)
    client = desk.client(executor)
    answer = client.post(STEPS, json={"build_id": build, "step": "judge", "outcome": "build"})
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"state": "fetch"}
    assert client.post(STEPS, json={"build_id": build, "step": "judge", "outcome": "build"}).json() == {
        "state": "fetch"
    }
    other: Actor = desk.fleet.platform_device()[0]
    refused = desk.client(other).post(STEPS, json={"build_id": build, "step": "fetch", "outcome": "fetched"})
    assert refused.status_code == 404
    [order] = central_state(desk, executor)["builds"]
    assert (order["build_id"], order["step"]) == (build, "fetch")


def test_the_device_reports_its_build(desk: Desk, executor: Actor) -> None:
    runner: Actor = desk.fleet.platform_device()[0]
    features(desk, runner, store.DEVICE_FEATURE)
    with desk.hub.pool.connection() as connection, connection.transaction():
        _fixed_task(connection)  # the loop places a build only while its fixed task has owners (`store._advance`)
    build = _waiting(desk, executor, state=loop.BUILDING, device=runner.id)
    client = desk.client(runner)
    state = client.get("/v1/device/state").json()
    assert [(order["build_id"], order["session_id"]) for order in state["central_builds"]] == [(build, SESSION_ID)]
    assert "central_builds" not in desk.client(executor).get("/v1/device/state").json()
    for body in (
        {"build_id": build, "outcome": "built", "size": 3},  # without its SHA-256
        {"build_id": build, "outcome": "built", "sha256": "c" * 64},  # without its size
        {"build_id": build, "outcome": "failed"},  # without its reason
        {"build_id": build, "outcome": "started", "reason": "exit"},
        # the archive's size and SHA-256 come with `built` alone, one of them as little as both
        {"build_id": build, "outcome": "started", "size": 3},
        {"build_id": build, "outcome": "started", "sha256": "c" * 64},
        {"build_id": build, "outcome": "started", "size": 3, "sha256": "c" * 64},
        {"build_id": build, "outcome": "failed", "reason": "exit", "size": 3},
        {"build_id": build, "outcome": "failed", "reason": "exit", "sha256": "c" * 64},
    ):
        assert client.post(REPORTS, json=body).status_code == 400, body
    assert client.post(REPORTS, json={"build_id": build, "outcome": "started"}).json() == {"state": "building"}
    done = client.post(REPORTS, json={"build_id": build, "outcome": "built", "size": 3, "sha256": "c" * 64})
    assert done.json() == {"state": "upload"}
    assert desk.client(executor).post(REPORTS, json={"build_id": build, "outcome": "started"}).status_code == 404


def test_the_device_reports_a_refused_vm_with_its_placement(desk: Desk, executor: Actor) -> None:
    """ADR-1774 section 1.4 through the route: `refused` only with the placement and the placement only with `refused`;
    the order offers it (`replace_refused`), a refusal of another placement or a duplicate changes nothing."""
    runner: Actor = desk.fleet.platform_device()[0]
    features(desk, runner, store.DEVICE_FEATURE)
    with desk.hub.pool.connection() as connection, connection.transaction():
        _fixed_task(connection)
    build = _waiting(desk, executor, state=loop.BUILDING, device=runner.id)
    client = desk.client(runner)
    [order] = client.get("/v1/device/state").json()["central_builds"]
    assert (order["placement"], order[store.REPLACES]) == (1, True)
    for body in (
        {"build_id": build, "outcome": "failed", "reason": "refused"},  # without its placement
        {"build_id": build, "outcome": "failed", "reason": "error", "placement": 1},  # a placement without refused
        {"build_id": build, "outcome": "started", "placement": 1},
    ):  # a placement outside 1 to 4 is refused by the contract itself (`invalid/placement-out-of-range.json`)
        assert client.post(REPORTS, json=body).status_code == 400, body
    stale = {"build_id": build, "outcome": "failed", "reason": "refused", "placement": 2}
    assert client.post(REPORTS, json=stale).json() == {"state": "building"}  # another placement: nothing
    refused = {**stale, "placement": 1}
    assert client.post(REPORTS, json=refused).json() == {"state": "placing"}
    assert client.post(REPORTS, json=refused).json() == {"state": "placing"}  # sent again after a lost answer
    # the refusing device is ordered nothing any more: it forgets the placement (`central_build._forget`)
    assert client.get("/v1/device/state").json().get("central_builds", []) == []
    with desk.hub.pool.connection() as connection:
        rows = connection.execute(
            "SELECT state, reason, device_id::text FROM hub.central_build WHERE id = %s ORDER BY seq", (build,)
        ).fetchall()
    assert [tuple(row) for row in rows] == [("building", None, runner.id), ("placing", "refused", runner.id)]


class App:
    """The read-only App of the job: the head of a branch, or GitHub's refusal."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.paths: list[str] = []
        self.guard = RateGuard()
        self.guard.observe(4999, 1797440400.0, now=1797440000.0, limit=5000)

    def guard_on(self, _repo: str) -> RateGuard:
        return self.guard

    async def rest(self, path: str) -> RestAnswer:
        self.paths.append(path)
        found = self.answers.pop(0)
        if isinstance(found, GitHubAppError):
            raise found
        return RestAnswer(data=found)


def test_the_job_reads_the_heads_and_decides(desk: Desk, executor: Actor, monkeypatch: pytest.MonkeyPatch) -> None:
    limited = GitHubAppError("rate_limited", 403, reset_at=1797441000.0, message="API rate limit exceeded")
    app = App(
        {"commit": {"sha": HEAD}},
        GitHubAppError("not_found", 404, message="Branch not found"),
        limited,
        {"commit": {}},
    )
    heads = jobs.Heads(app)  # type: ignore[arg-type]
    monkeypatch.setitem(jobs._state, "heads", heads)
    rules = [store.RuleView(item())]
    assert heads.read(rules) == {RULE_ID: store.Read(HEAD)}
    assert app.paths == ["/repos/example-org/api/branches/develop"]
    assert heads.read(rules) == {
        RULE_ID: store.Read(None, "not_found", "Branch not found", 404, 4999, 5000, 1797440400.0)
    }
    assert heads.read(rules) == {  # the hold GitHub named is the reset
        RULE_ID: store.Read(None, "rate_limited", "API rate limit exceeded", 403, 4999, 5000, 1797441000.0)
    }
    assert heads.read(rules) == {RULE_ID: store.Read(None, "invalid_answer")}
    assert jobs.Heads(None).read(rules) == {RULE_ID: store.Read(None, jobs.NOT_CONFIGURED)}


def test_the_job_runs_one_pass(desk: Desk, executor: Actor, monkeypatch: pytest.MonkeyPatch) -> None:
    told: list[UUID] = []
    monkeypatch.setattr(jobs, "hint", lambda device, kind: told.append(device))
    answers = App(*[{"commit": {"sha": HEAD}}] * 3)
    monkeypatch.setitem(jobs._state, "heads", jobs.Heads(answers))  # type: ignore[arg-type]

    class Context:
        pool = desk.hub.pool
        config = desk.hub.config
        clock = staticmethod(desk.hub.clock)

    # without the records (#1397's kinds) no executor takes it: the build waits, one row
    assert jobs.run(Context()) == 1
    with desk.hub.pool.connection() as connection:
        assert store.newest(connection, [RULE_ID])[RULE_ID].state == loop.WAITING
    assert told == []  # nobody's orders changed
    # a pass that changed an executor's orders tells it to read its desired state
    changed = store.Changes(rows=2, told={executor.id})
    monkeypatch.setattr(store, "decide", lambda connection, root, heads, now, seconds, *, ordering: changed)
    assert jobs.run(Context()) == 2
    assert told == [UUID(executor.id)]
    monkeypatch.setattr(store, "decide", lambda connection, root, heads, now, seconds, *, ordering: store.Changes())
    assert jobs.run(Context()) == 0  # nothing written, nobody told
    assert told == [UUID(executor.id)]
    monkeypatch.setattr(seams, "rules", lambda connection: [])
    assert jobs.run(Context()) == 0


def test_the_jobs_pass_ends_a_build_without_an_owner_instead_of_placing_it(
    desk: Desk, executor: Actor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole pass (`jobs.run`): a fetched build whose fixed task has no main session is not placed on a device that
    would never see its order, it ends `error` with `no_owner`."""
    monkeypatch.setattr(jobs, "hint", lambda device, kind: None)
    monkeypatch.setitem(jobs._state, "heads", jobs.Heads(App({"commit": {"sha": HEAD}})))  # type: ignore[arg-type]
    build = _waiting(desk, executor, state=loop.PLACING)

    class Context:
        pool = desk.hub.pool
        config = desk.hub.config
        clock = staticmethod(desk.hub.clock)

    assert jobs.run(Context()) == 1
    with desk.hub.pool.connection() as connection:
        ended = store.newest(connection, [RULE_ID])[RULE_ID]
    assert (ended.id, ended.state, ended.reason, ended.device) == (build, loop.ERROR, store.NO_OWNER, None)


def test_no_root_key_runs_nothing(desk: Desk) -> None:
    class Context:
        config = type("Config", (), {"platform_root_key": None})()

    assert jobs.run(Context()) == 0


def test_the_heads_of_one_process_are_made_once(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(jobs._state, "heads", None)

    class Context:
        config = type("Config", (), {"github_app": None})()

    first = jobs.heads_of(Context())
    assert first.app is None
    assert jobs.heads_of(Context()) is first


# -- the switch `central_builds` (ADR-538 section 4c point 12): off, nothing new is ordered, a running build is finished


def _passes(desk: Desk, monkeypatch: pytest.MonkeyPatch, app: App) -> tuple[Any, list[UUID]]:
    """The context of the job's passes on the test hub, whose heads `app` answers, and the devices the passes told."""
    told: list[UUID] = []
    monkeypatch.setattr(jobs, "hint", lambda device, kind: told.append(device))
    monkeypatch.setitem(jobs._state, "heads", jobs.Heads(app))  # type: ignore[arg-type]
    return SimpleNamespace(pool=desk.hub.pool, config=desk.hub.config, clock=desk.hub.clock), told


def _kept(desk: Desk) -> loop.Build:
    with desk.hub.pool.connection() as connection:
        return store.newest(connection, [RULE_ID])[RULE_ID]


def _offline(desk: Desk, device: Actor) -> None:
    desk.fleet.execute("UPDATE hub.device_presence SET disconnected_at = now() WHERE device_id = %s", device.id)


def _unread(*_args: Any, **_options: Any) -> Any:
    raise AssertionError("read or decided although no build runs")


@builds_off
@pytest.mark.parametrize("external", [False, True], ids=["branch", "external"])
def test_a_running_build_is_finished_while_the_switch_is_off(
    desk: Desk, executor: Actor, monkeypatch: pytest.MonkeyPatch, external: bool
) -> None:
    """Off, from every running state to the next: the orders stand in both desired states, both routes take the
    reports, the job places the build, the image's digest is listed - and no branch head is read."""
    if external:
        monkeypatch.setattr(seams, "rules", lambda connection: [{**item(), "rule": EXTERNAL_RULE}])
    runner = _builder(desk)
    _room(monkeypatch, runner)
    with desk.hub.pool.connection() as connection, connection.transaction():
        _fixed_task(connection)
    app = App()
    context, told = _passes(desk, monkeypatch, app)
    build = _waiting(desk, executor)
    steps, device = desk.client(executor), desk.client(runner)

    def orders_of() -> list[dict[str, Any]]:
        """The executor's `central.builds`; the contract of the desired state names the fields of a branch rule only,
        so the state of an external rule is read without that check."""
        state = steps.get("/v1/device/state", extensions={"contract": not external})
        assert state.status_code == 200, state.text
        return list(state.json()["central"]["builds"])

    def ordered() -> tuple[str, str | None]:
        """The executor's one order, after a pass that has nothing to decide of it."""
        assert jobs.run(context) == 0
        [order] = orders_of()
        assert order["build_id"] == build
        return order["state"], order["step"]

    def on_device() -> list[tuple[str, str]]:
        orders = device.get("/v1/device/state").json()["central_builds"]
        return [(order["build_id"], order["state"]) for order in orders]

    def step(name: str, outcome: str, **more: str) -> dict[str, str]:
        answer = steps.post(STEPS, json={"build_id": build, "step": name, "outcome": outcome, **more})
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    assert ordered() == ("judge", "judge")
    assert step("judge", "build") == {"state": "fetch"}
    assert ordered() == ("fetch", "fetch")
    assert step("fetch", "fetched") == {"state": "placing"}
    assert jobs.run(context) == 1  # placed
    assert set(told) == {UUID(executor.id), UUID(runner.id)}
    assert ordered() == ("building", None)
    assert on_device() == [(build, "building")]
    assert device.post(REPORTS, json={"build_id": build, "outcome": "started"}).json() == {"state": "building"}
    built = {"build_id": build, "outcome": "built", "size": 3, "sha256": "c" * 64}
    assert device.post(REPORTS, json=built).json() == {"state": "upload"}
    assert ordered() == ("upload", "publish")
    assert on_device() == [(build, "upload")]  # the device keeps its archive until the executor has it
    assert step("publish", "received") == {"state": "publish"}
    assert ordered() == ("publish", "publish")
    assert on_device() == []
    image = {"digest": "sha256:" + "d" * 64, "tag": "0.28.3-a2732768-r1"} if external else {}
    assert step("publish", "published", **image) == {"state": "published"}
    with desk.hub.pool.connection() as connection:
        listed = store.published(connection)["published"]
    assert [(found["digest"], found["tag"]) for found in listed] == ([tuple(image.values())] if external else [])
    assert jobs.run(context) == 0
    assert orders_of() == []
    assert app.paths == []


@builds_off
@pytest.mark.parametrize("state", sorted(loop.RUNNING))
def test_a_lost_executor_ends_a_running_build_while_the_switch_is_off(
    desk: Desk, executor: Actor, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    runner = _builder(desk)
    context, _told = _passes(desk, monkeypatch, App())
    _waiting(desk, executor, state=state, device=runner.id if state in loop.ON_DEVICE else None)
    _offline(desk, executor)
    assert jobs.run(context) == 1
    assert (_kept(desk).state, _kept(desk).reason) == (loop.ERROR, loop.EXECUTOR_LOST)
    assert jobs.run(context) == 0


@builds_off
@pytest.mark.parametrize("state", sorted(loop.ON_DEVICE))
def test_a_build_of_a_lost_device_is_placed_again_while_the_switch_is_off(
    desk: Desk, executor: Actor, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    lost, second = _builder(desk), _builder(desk)
    _room(monkeypatch, second)
    with desk.hub.pool.connection() as connection, connection.transaction():
        _fixed_task(connection)
    context, _told = _passes(desk, monkeypatch, App())
    build = _waiting(desk, executor, state=state, device=lost.id)
    _offline(desk, lost)
    assert jobs.run(context) == 2  # `placing` with the reason `lost`, then placed
    kept = _kept(desk)
    assert (kept.id, kept.state, kept.device, kept.placements) == (build, loop.BUILDING, second.id, 2)


@builds_off
def test_an_unanswered_step_is_ordered_again_while_the_switch_is_off(
    desk: Desk, executor: Actor, monkeypatch: pytest.MonkeyPatch
) -> None:
    context, _told = _passes(desk, monkeypatch, App())
    build = _waiting(desk, executor)
    body = {"build_id": build, "step": "judge", "outcome": "unreachable"}
    assert desk.client(executor).post(STEPS, json=body).json() == {"state": "judge"}
    assert jobs.run(context) == 1
    [order] = central_state(desk, executor)["builds"]
    assert (order["step"], order["attempt"]) == ("judge", 1)


@builds_off
@pytest.mark.parametrize("removed", [False, True])
def test_a_waiting_build_stays_waiting_while_the_switch_is_off(
    desk: Desk, executor: Actor, monkeypatch: pytest.MonkeyPatch, removed: bool
) -> None:
    """Nothing runs: a pass asks only that, reads no head, decides nothing and writes no row."""
    app = App()
    context, told = _passes(desk, monkeypatch, app)
    build = _waiting(desk, executor, state=loop.WAITING)
    if removed:
        monkeypatch.setattr(seams, "rules", lambda connection: [item(2, removed=True)])
    monkeypatch.setattr(store, "to_read", _unread)
    monkeypatch.setattr(store, "decide", _unread)
    assert jobs.run(context) == 0
    assert (_kept(desk).id, _kept(desk).state) == (build, loop.WAITING)
    assert (app.paths, told, central_state(desk, executor)["builds"]) == ([], [], [])


def test_switched_on_again_the_current_head_is_judged_and_a_waiting_build_starts(
    desk: Desk, executor: Actor, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(seams, "rules", lambda connection: [{**item(), "rule": EXTERNAL_RULE}])
    app = App(*[{"commit": {"sha": sha}} for sha in (HEAD, HEAD, NEWER)])
    context, told = _passes(desk, monkeypatch, app)
    on = context.config
    assert jobs.run(context) == 2  # no executor serves it: the build waits and shows why
    waiting = _kept(desk)
    assert (waiting.head, waiting.state, waiting.reason) == (HEAD, loop.WAITING, store.NO_SOCKET_EXECUTOR)
    features(desk, executor, store.FEATURE, store.SOCKET_FEATURE)
    context.config = replace(on, features=OFF)
    assert jobs.run(context) == 0  # an executor would serve it now, but nothing new is ordered
    assert (_kept(desk), len(app.paths), told) == (waiting, 1, [])
    context.config = on
    assert jobs.run(context) == 1  # the same head: the waiting build starts
    started = _kept(desk)
    assert (started.id, started.state, started.executor) == (waiting.id, loop.JUDGE, executor.id)
    body = {"build_id": started.id, "step": "judge", "outcome": "head_moved"}
    assert desk.client(executor).post(STEPS, json=body).json() == {"state": "superseded"}
    context.config = replace(on, features=OFF)
    assert jobs.run(context) == 0  # the head that replaced it is built only once the switch is on
    context.config = on
    assert jobs.run(context) == 2
    assert (_kept(desk).head, _kept(desk).state) == (NEWER, loop.JUDGE)


@pytest.mark.parametrize(
    ("state", "lost", "ended"),
    [
        (loop.JUDGE, True, (loop.ERROR, loop.EXECUTOR_LOST)),
        (loop.JUDGE, False, (loop.JUDGE, None)),
        (loop.PLACING, False, (loop.SUPERSEDED, store.RULE_REMOVED)),
        (loop.WAITING, False, (loop.SUPERSEDED, store.RULE_REMOVED)),
    ],
)
def test_without_a_rule_in_force_the_kept_builds_are_still_decided(  # noqa: PLR0917 - fixtures and the case
    desk: Desk,
    executor: Actor,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    lost: bool,
    ended: tuple[str, str | None],
) -> None:
    """The one rule was removed while its build was kept: no head is read, and the pass decides the build as ever."""
    app = App()
    context, _told = _passes(desk, monkeypatch, app)
    _waiting(desk, executor, state=state)
    monkeypatch.setattr(seams, "rules", lambda connection: [item(2, removed=True)])
    if lost:
        _offline(desk, executor)
    assert jobs.run(context) == (0 if ended[0] == state else 1)
    assert (_kept(desk).state, _kept(desk).reason) == ended
    assert app.paths == []


@pytest.mark.parametrize("switches", [None, OFF], ids=["on", "off"])
def test_a_build_counts_on_its_device_in_both_positions_of_the_switch(desk: Desk, executor: Actor) -> None:
    runner: Actor = desk.fleet.platform_device()[0]
    _waiting(desk, executor, state=loop.BUILDING, device=runner.id)
    with desk.hub.pool.connection() as connection:
        assert occupancy.counts(connection, [runner.id], locked=False) == {runner.id: 1}
