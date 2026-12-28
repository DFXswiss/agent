"""U-HUB-centralbuilds (ADR-538 section 4c; 03-api.md section 6.1): the routes of the executor's steps and the
device's reports, the job of the loop and the fields of the desired state, through the hub's application."""

from __future__ import annotations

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

from .test_store import CHANNEL, HEAD, RULE_ID, SESSION_ID, _fixed_task, item

STEPS, REPORTS = "/v1/device/central-builds/steps", "/v1/device/central-builds/reports"
STATE = "/v1/device/state"
builds_off = pytest.mark.parametrize("switches", [feature_switches.without(CENTRAL_BUILDS)], ids=["central-builds-off"])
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
        {"build_id": build, "outcome": "failed"},  # without its reason
        {"build_id": build, "outcome": "started", "reason": "exit"},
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


def test_an_upload_whose_archives_are_gone_ends_the_build(desk: Desk, executor: Actor) -> None:
    """A build that was ordered nowhere for a while (the switch `central_builds` off and on again) lost its archives:
    the executor's `image_missing` ends its `upload`, so the rule's next head is built."""
    runner: Actor = desk.fleet.platform_device()[0]
    build = _waiting(desk, executor, state=loop.UPLOAD, device=runner.id)
    body = {"build_id": build, "step": "publish", "outcome": "error", "reason": "image_missing"}
    assert desk.client(executor).post(STEPS, json=body).json() == {"state": "error"}
    with desk.hub.pool.connection() as connection:
        ended = store.newest(connection, [RULE_ID])[RULE_ID]
    assert (ended.running, ended.reason) == (False, "image_missing")


def _unread(*_args: Any, **_options: Any) -> Any:
    raise AssertionError("no build is read while the switch is off")


@builds_off
def test_a_hub_with_the_switch_off_orders_no_build(
    desk: Desk, executor: Actor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off: a build of before is ordered nowhere and no build is read for a desired state; the executor still reads
    the rules, both report routes do not exist, and the build's row stays as it was."""
    runner: Actor = desk.fleet.platform_device()[0]
    features(desk, runner, store.DEVICE_FEATURE)
    with desk.hub.pool.connection() as connection, connection.transaction():
        _fixed_task(connection)
    build = _waiting(desk, executor, state=loop.BUILDING, device=runner.id)
    with monkeypatch.context() as patched:
        patched.setattr(store, "newest", _unread)
        section = central_state(desk, executor)
        assert (section["builds"], section["build_rules"]) == ([], [item()])
        patched.setattr(store, "views", _unread)  # the device's part reads no rule either
        assert desk.client(runner).get(STATE).json()["central_builds"] == []
        assert "central_builds" not in desk.client(desk.fleet.platform_device()[0]).get(STATE).json()
    step = {"build_id": build, "step": "judge", "outcome": "build"}
    unknown = {"contract": False}
    assert desk.client(executor).post(STEPS, json=step, extensions=unknown).status_code == 404
    started = {"build_id": build, "outcome": "started"}
    assert desk.client(runner).post(REPORTS, json=started, extensions=unknown).status_code == 404
    with desk.hub.pool.connection() as connection:
        kept = store.newest(connection, [RULE_ID])[RULE_ID]
    assert (kept.id, kept.state, kept.device) == (build, loop.BUILDING, runner.id)


@builds_off
def test_the_job_does_nothing_while_the_switch_is_off(
    desk: Desk, executor: Actor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off: a pass reads no rule and no head, writes no row and tells nobody, also with a build it would end on."""
    app = App()
    told: list[UUID] = []
    monkeypatch.setitem(jobs._state, "heads", jobs.Heads(app))  # type: ignore[arg-type]
    monkeypatch.setattr(jobs, "hint", lambda device, kind: told.append(device))
    monkeypatch.setattr(store, "to_read", _unread)
    monkeypatch.setattr(store, "decide", _unread)
    build = _waiting(desk, executor, state=loop.PLACING)

    class Context:
        pool = desk.hub.pool
        config = desk.hub.config
        clock = staticmethod(desk.hub.clock)

    assert jobs.run(Context()) == 0
    assert (app.paths, told) == ([], [])
    with desk.hub.pool.connection() as connection:
        kept = store.newest(connection, [RULE_ID])[RULE_ID]
    assert (kept.id, kept.state) == (build, loop.PLACING)


@pytest.mark.parametrize(
    ("switches", "units"), [(None, 1), (feature_switches.without(CENTRAL_BUILDS), 0)], ids=["on", "off"]
)
def test_a_build_counts_on_its_device_only_while_the_hub_orders_builds(desk: Desk, executor: Actor, units: int) -> None:
    """The occupancy of the placements (`occupancy.bind`, bound by the app): on, the build is a work unit of its
    device; off it runs nowhere, so it takes no room."""
    runner: Actor = desk.fleet.platform_device()[0]
    _waiting(desk, executor, state=loop.BUILDING, device=runner.id)
    with desk.hub.pool.connection() as connection:
        assert occupancy.counts(connection, [runner.id], locked=False) == {runner.id: units}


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
    monkeypatch.setattr(store, "decide", lambda connection, root, heads, now, seconds: changed)
    assert jobs.run(Context()) == 2
    assert told == [UUID(executor.id)]
    monkeypatch.setattr(store, "decide", lambda connection, root, heads, now, seconds: store.Changes())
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
